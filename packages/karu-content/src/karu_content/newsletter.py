"""Self-hosted newsletter engine: double opt-in, one-click unsubscribe, and queued delivery."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import sqlalchemy as sa
from karu import dates, db, require_app, services_of
from karu.i18n import gettext as _
from karu.mail import Address, Email
from karu.queue import job
from karu.web import Request

from karu_content.events import (
    NewsletterSent,
    SubscriberConfirmed,
    SubscriberUnsubscribed,
    emit,
)
from karu_content.markdown import render_markdown, strip_markdown
from karu_content.models import (
    ContentEntry,
    NewsletterDelivery,
    NewsletterIssue,
    Subscriber,
)
from karu_content.settings import Settings
from karu_content.urls import entry_absolute_url

CONFIRM_TTL = timedelta(hours=48)


def normalize_email(raw: str) -> str:
    """Normalize an email address for lookup and storage."""
    return raw.strip().lower()


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest stored in ``Subscriber.token_hash``."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def comes_from_this_site(request: Request) -> bool:
    """Verify same-origin via ``Sec-Fetch-Site`` or ``Origin`` for cookie-less public forms."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return True
    try:
        netloc = urlsplit(origin).netloc.lower()
        app_netloc = urlsplit(require_app("karu_content").config.app.url).netloc.lower()
    except ValueError:
        return False
    return bool(netloc) and netloc in (request.host.lower(), app_netloc)


def confirmation_url(subscriber_id: int, raw_token: str) -> str:
    """Build a 48-hour signed confirmation URL for ``subscriber_id``."""
    app = require_app("karu_content")
    return app.urls.temporary_signed_route(
        "content.public.newsletter.confirm",
        CONFIRM_TTL,
        subscriber_id,
        token=raw_token,
    )


def unsubscribe_url(subscriber_id: int, raw_token: str) -> str:
    """Build a signed unsubscribe URL for ``subscriber_id``."""
    app = require_app("karu_content")
    return app.urls.signed_route(
        "content.public.newsletter.unsubscribe",
        subscriber_id,
        token=raw_token,
    )


def _apply_sender(email: Email, settings: Settings) -> Email:
    if settings.from_email:
        email.from_(Address(settings.from_email, settings.from_name))
    return email


async def subscribe(email: str, name: str = "") -> Subscriber:
    """Subscribe ``email`` with double opt-in (or immediate confirmation if disabled).

    Existing confirmed subscribers are left untouched and receive no duplicate email,
    preventing email-enumeration leaks while remaining idempotent.
    """
    settings = services_of(Settings)
    clean_email = normalize_email(email)
    clean_name = name.strip()[:160]
    now = dates.now()
    raw_token = secrets.token_urlsafe(32)
    digest = hash_token(raw_token)
    should_send_confirm = False
    confirmed_now = False

    async with db.session() as session:
        sub = (
            await session.scalars(sa.select(Subscriber).where(Subscriber.email == clean_email))
        ).first()
        if sub is not None and sub.status == "confirmed":
            return sub
        if sub is None:
            sub = Subscriber(
                email=clean_email,
                name=clean_name,
                status="confirmed" if not settings.require_double_opt_in else "pending",
                token_hash=digest,
                confirmed_at=now if not settings.require_double_opt_in else None,
            )
            session.add(sub)
            await session.flush()
            should_send_confirm = settings.require_double_opt_in
            confirmed_now = not settings.require_double_opt_in
        else:
            sub.name = clean_name or sub.name
            sub.token_hash = digest
            sub.unsubscribed_at = None
            if settings.require_double_opt_in:
                sub.status = "pending"
                should_send_confirm = True
            else:
                sub.status = "confirmed"
                sub.confirmed_at = now
                confirmed_now = True
        await session.flush()
        sub_id = sub.id

    if confirmed_now:
        await emit(SubscriberConfirmed(subscriber_id=sub_id, email=clean_email))
    elif should_send_confirm:
        await _queue_confirmation_email(sub_id, clean_email, raw_token)
    return sub


async def _queue_confirmation_email(subscriber_id: int, email_addr: str, raw_token: str) -> None:
    app = require_app("karu_content")
    settings = services_of(Settings)
    link = confirmation_url(subscriber_id, raw_token)
    site_name = settings.brand.name if settings.brand is not None else app.config.app.name
    subject = _("Confirm your subscription to {site}").format(site=site_name)
    text_body = _(
        "Thanks for signing up to {site}.\n\nConfirm your subscription here:\n{link}\n\n"
        "If you did not request this, you can safely ignore this email."
    ).format(site=site_name, link=link)
    mail = (
        Email()
        .subject(subject)
        .text(text_body)
        .view(
            "content::mail/confirm",
            {"site_name": site_name, "confirm_url": link},
        )
    )
    _apply_sender(mail, settings)
    await app.mail.to(email_addr).queue(mail)


async def confirm_subscriber(subscriber_id: int, raw_token: str) -> Subscriber | None:
    """Confirm a pending subscriber if ``raw_token`` matches its stored hash."""
    if not raw_token:
        return None
    candidate = hash_token(raw_token)
    now = dates.now()
    emitted: SubscriberConfirmed | None = None

    async with db.session() as session:
        sub = await session.get(Subscriber, subscriber_id)
        if sub is None or not sub.token_hash:
            return None
        if not secrets.compare_digest(sub.token_hash, candidate):
            return None
        if sub.status != "confirmed":
            sub.status = "confirmed"
            sub.confirmed_at = now
            sub.unsubscribed_at = None
            await session.flush()
            emitted = SubscriberConfirmed(subscriber_id=sub.id, email=sub.email)

    if emitted is not None:
        await emit(emitted)
    return sub


async def unsubscribe_subscriber(subscriber_id: int, raw_token: str) -> Subscriber | None:
    """Unsubscribe a subscriber if ``raw_token`` matches its stored hash."""
    if not raw_token:
        return None
    candidate = hash_token(raw_token)
    now = dates.now()
    emitted: SubscriberUnsubscribed | None = None

    async with db.session() as session:
        sub = await session.get(Subscriber, subscriber_id)
        if sub is None or not sub.token_hash:
            return None
        if not secrets.compare_digest(sub.token_hash, candidate):
            return None
        if sub.status != "unsubscribed":
            sub.status = "unsubscribed"
            sub.unsubscribed_at = now
            await session.flush()
            emitted = SubscriberUnsubscribed(subscriber_id=sub.id, email=sub.email)

    if emitted is not None:
        await emit(emitted)
    return sub


async def create_issue_from_entry(
    entry: ContentEntry,
    *,
    author_id: str | None = None,
) -> NewsletterIssue:
    """Create a draft ``NewsletterIssue`` pre-filled from ``entry``."""
    public_url = entry_absolute_url(entry)
    parts: list[str] = []
    if entry.summary.strip():
        parts.append(entry.summary.strip())
    if entry.body_format == "markdown" and entry.body_markdown.strip():
        parts.append(entry.body_markdown.strip())
    elif entry.is_visual and entry.blocks:
        extracted = _extract_blocks_text(entry.blocks)
        if extracted:
            parts.append(extracted)
    if public_url:
        parts.append(f"[{_('Read online')}]({public_url})")
    body = "\n\n".join(parts)

    async with db.session() as session:
        issue = NewsletterIssue(
            subject=entry.title,
            entry_id=entry.id,
            preview_text=entry.summary[:300],
            body_markdown=body,
            status="draft",
            author_id=author_id,
        )
        session.add(issue)
        await session.flush()
        await session.refresh(issue)
        return issue


def _extract_blocks_text(blocks: list[dict[str, Any]]) -> str:
    """Extract readable Markdown snippets from Page Builder blocks for newsletter drafts."""
    lines: list[str] = []
    for block in blocks:
        raw_props = block.get("props")
        props: dict[str, Any] = raw_props if isinstance(raw_props, dict) else {}
        for key in ("heading", "title", "text", "body", "subtitle", "quote"):
            val = props.get(key)
            if isinstance(val, str) and val.strip():
                lines.append(val.strip())
        raw_slots = block.get("slots")
        slots: dict[str, Any] = raw_slots if isinstance(raw_slots, dict) else {}
        for slot_blocks in slots.values():
            if isinstance(slot_blocks, list):
                nested = _extract_blocks_text(slot_blocks)
                if nested:
                    lines.append(nested)
    return "\n\n".join(lines)


async def dispatch_issue(issue_id: int) -> int:
    """Queue a draft newsletter issue for delivery to all confirmed subscribers.

    Creates idempotent ``NewsletterDelivery`` rows (unique on ``issue_id, subscriber_id``)
    and dispatches ``send_newsletter_issue`` on ``karu.queue``. Returns queued recipient count.
    """
    async with db.session() as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is None:
            raise LookupError(f"Newsletter issue {issue_id} not found.")
        if issue.status != "draft":
            raise ValueError(f"Newsletter issue {issue_id} is already {issue.status}.")

        subscribers = list(
            (
                await session.scalars(
                    sa.select(Subscriber)
                    .where(Subscriber.status == "confirmed")
                    .order_by(Subscriber.id)
                )
            ).all()
        )
        for sub in subscribers:
            existing = (
                await session.scalars(
                    sa.select(NewsletterDelivery).where(
                        NewsletterDelivery.issue_id == issue.id,
                        NewsletterDelivery.subscriber_id == sub.id,
                    )
                )
            ).first()
            if existing is None:
                session.add(
                    NewsletterDelivery(
                        issue_id=issue.id,
                        subscriber_id=sub.id,
                        email=sub.email,
                        status="queued",
                    )
                )
        issue.recipient_count = len(subscribers)
        issue.status = "sending" if subscribers else "sent"
        if not subscribers:
            issue.sent_at = dates.now()
        await session.flush()
        count = len(subscribers)

    if count > 0:
        await require_app("karu_content").queue.dispatch(send_newsletter_issue(issue_id=issue_id))
    return count


@job(name="content.send_newsletter_issue")
async def send_newsletter_issue(issue_id: int) -> None:
    """Deliver all queued recipients of ``issue_id`` idempotently."""
    app = require_app("karu_content")
    settings = services_of(Settings)
    site_name = settings.brand.name if settings.brand is not None else app.config.app.name

    async with db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is None:
            return
        subject = issue.subject
        preview_text = issue.preview_text
        body_html = render_markdown(issue.body_markdown)
        body_plain = strip_markdown(issue.body_markdown)
        queued = list(
            (
                await session.scalars(
                    sa.select(NewsletterDelivery)
                    .where(
                        NewsletterDelivery.issue_id == issue_id,
                        NewsletterDelivery.status == "queued",
                    )
                    .order_by(NewsletterDelivery.id)
                )
            ).all()
        )

    sent_delta = 0
    failed_delta = 0

    for delivery in queued:
        raw_unsub_token = secrets.token_urlsafe(32)
        unsub_digest = hash_token(raw_unsub_token)
        async with db.session() as session:
            sub = await session.get(Subscriber, delivery.subscriber_id)
            if sub is None or sub.status != "confirmed":
                row = await session.get(NewsletterDelivery, delivery.id)
                if row is not None:
                    row.status = "failed"
                    row.error = "Subscriber is no longer confirmed."
                    await session.flush()
                failed_delta += 1
                continue
            sub.token_hash = unsub_digest
            await session.flush()

        unsub_link = unsubscribe_url(delivery.subscriber_id, raw_unsub_token)
        plain_full = f"{body_plain}\n\n---\n{_('Unsubscribe')}: {unsub_link}\n"
        mail = (
            Email()
            .subject(subject)
            .text(plain_full)
            .view(
                "content::mail/issue",
                {
                    "site_name": site_name,
                    "subject": subject,
                    "preview_text": preview_text,
                    "body_html": body_html,
                    "unsubscribe_url": unsub_link,
                },
            )
            .header("List-Unsubscribe", f"<{unsub_link}>")
            .header("List-Unsubscribe-Post", "List-Unsubscribe=One-Click")
        )
        _apply_sender(mail, settings)

        try:
            await app.mail.to(delivery.email).send(mail)
        except Exception as exc:
            async with db.session() as session:
                row = await session.get(NewsletterDelivery, delivery.id)
                if row is not None:
                    row.status = "failed"
                    row.error = str(exc)[:500]
                    await session.flush()
            failed_delta += 1
        else:
            async with db.session() as session:
                row = await session.get(NewsletterDelivery, delivery.id)
                if row is not None:
                    row.status = "sent"
                    row.sent_at = dates.now()
                    await session.flush()
            sent_delta += 1

    async with db.session() as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is not None:
            issue.sent_count = (issue.sent_count or 0) + sent_delta
            issue.failed_count = (issue.failed_count or 0) + failed_delta
            issue.status = "sent"
            issue.sent_at = dates.now()
            total_sent = issue.sent_count
            total_failed = issue.failed_count
            await session.flush()
        else:
            total_sent, total_failed = sent_delta, failed_delta

    await emit(
        NewsletterSent(
            issue_id=issue_id,
            subject=subject,
            sent_count=total_sent,
            failed_count=total_failed,
        )
    )
