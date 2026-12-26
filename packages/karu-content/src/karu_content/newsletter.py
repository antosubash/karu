"""Self-hosted newsletter engine: double opt-in, one-click unsubscribe, and queued delivery."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from karu import dates, db, require_app, services_of
from karu.db import UniqueViolationError
from karu.i18n import gettext as _
from karu.mail import Address, Email
from karu.queue import job
from karu_pages.forms import comes_from_this_site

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

__all__ = [
    "CONFIRM_MAILS_PER_DAY",
    "CONFIRM_TTL",
    "clean_address",
    "comes_from_this_site",
    "confirm_subscriber",
    "confirmation_url",
    "create_issue_from_entry",
    "dispatch_issue",
    "hash_token",
    "normalize_email",
    "send_newsletter_issue",
    "subscribe",
    "unsubscribe_subscriber",
    "unsubscribe_token",
    "unsubscribe_url",
]

CONFIRM_TTL = timedelta(hours=48)
CONFIRM_MAILS_PER_DAY = 3
"""How many confirmation mails one address gets in a day, however often it is signed up."""
_MAX_ADDRESS_LEN = 254


def normalize_email(raw: str) -> str:
    """Normalize an email address for lookup and storage."""
    return raw.strip().lower()


def clean_address(raw: str) -> str:
    """Return ``raw`` as it is stored, without comments, or raise ``ValueError``."""
    cleaned = normalize_email(Address(raw).email)
    if len(cleaned) > _MAX_ADDRESS_LEN:
        raise ValueError("Email address is too long.")
    return cleaned


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest stored in ``Subscriber.token_hash``."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _hmac_unsubscribe_token(secret: str, subscriber_id: int, email: str) -> str:
    msg = f"karu-content:unsubscribe:{subscriber_id}:{normalize_email(email)}".encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def unsubscribe_token(subscriber_id: int, email: str) -> str:
    """Derive a stable per-subscriber unsubscribe token via HMAC-SHA256.

    Because the token is derived from the app key and subscriber identity rather than rotated
    on every issue send, unsubscribe links in earlier issues remain valid after newer issues
    are delivered, and concurrent issue sends cannot clobber each other.
    """
    app = require_app("karu_content")
    return _hmac_unsubscribe_token(app.config.app.key.get_secret_value(), subscriber_id, email)


def _matches_unsubscribe_token(subscriber_id: int, email: str, raw_token: str) -> bool:
    """Verify ``raw_token`` against ``APP_KEY`` and every key in ``APP_PREVIOUS_KEYS``."""
    app = require_app("karu_content")
    keys = (app.config.app.key, *app.config.app.previous_keys)
    return any(
        secrets.compare_digest(
            _hmac_unsubscribe_token(key.get_secret_value(), subscriber_id, email),
            raw_token,
        )
        for key in keys
    )


def confirmation_url(subscriber_id: int, raw_token: str) -> str:
    """Build a 48-hour signed confirmation URL for ``subscriber_id``."""
    app = require_app("karu_content")
    return app.urls.temporary_signed_route(
        "content.public.newsletter.confirm",
        CONFIRM_TTL,
        subscriber_id,
        token=raw_token,
    )


def unsubscribe_url(subscriber_id: int, email: str) -> str:
    """Build a signed unsubscribe URL for ``subscriber_id``."""
    app = require_app("karu_content")
    return app.urls.signed_route(
        "content.public.newsletter.unsubscribe",
        subscriber_id,
        token=unsubscribe_token(subscriber_id, email),
    )


def _apply_sender(email: Email, settings: Settings) -> Email:
    if settings.from_email:
        email.from_(Address(settings.from_email, settings.from_name))
    return email


async def subscribe(email: str, name: str = "") -> Subscriber:
    """Subscribe ``email`` with double opt-in (or immediate confirmation if disabled).

    Existing confirmed subscribers are left untouched and receive no duplicate email,
    preventing email-enumeration leaks while remaining idempotent. An address gets at most
    ``CONFIRM_MAILS_PER_DAY`` mails a day; after that, the link of the last one stays valid until
    the subscriber uses it or unsubscribes.
    Raises ``ValueError`` for an invalid address.
    """
    settings = services_of(Settings)
    clean_email = clean_address(email)
    clean_name = name.replace("\x00", "").strip()[:160]
    sub = await _find_or_add_subscriber(clean_email, clean_name)
    if sub.is_confirmed:
        return sub
    if settings.require_double_opt_in and not await _may_mail_confirmation(clean_email):
        return sub

    raw_token = secrets.token_urlsafe(32)
    async with db.session() as session:
        current = await session.get(Subscriber, sub.id, with_for_update=True)
        if current is None or current.is_confirmed:
            return current or sub
        current.name = clean_name or current.name
        current.token_hash = hash_token(raw_token)
        current.unsubscribed_at = None
        if settings.require_double_opt_in:
            current.status = "pending"
        else:
            current.status = "confirmed"
            current.confirmed_at = dates.now()
        await session.flush()

    if settings.require_double_opt_in:
        await _queue_confirmation_email(current.id, clean_email, raw_token)
    else:
        await emit(SubscriberConfirmed(subscriber_id=current.id, email=clean_email))
    return current


async def _find_or_add_subscriber(email: str, name: str) -> Subscriber:
    by_email = sa.select(Subscriber).where(Subscriber.email == email)
    try:
        async with db.session() as session:
            sub = (await session.scalars(by_email)).first()
            if sub is None:
                sub = Subscriber(email=email, name=name)
                session.add(sub)
                await session.flush()
            return sub
    except UniqueViolationError:  # added by another signup meanwhile
        async with db.session() as session:
            return (await session.scalars(by_email)).one()


async def _may_mail_confirmation(email: str) -> bool:
    app = require_app("karu_content")
    key = f"karu-content-confirm:{hash_token(email)}"
    return (await app.rate_limiter.attempt(key, CONFIRM_MAILS_PER_DAY, 86_400)).allowed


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
        sub = await session.get(Subscriber, subscriber_id, with_for_update=True)
        if sub is None or not sub.token_hash or sub.status == "unsubscribed":
            return None
        if not secrets.compare_digest(sub.token_hash, candidate):
            return None
        if sub.status == "pending":
            sub.status = "confirmed"
            sub.confirmed_at = now
            sub.unsubscribed_at = None
            await session.flush()
            emitted = SubscriberConfirmed(subscriber_id=sub.id, email=sub.email)

    if emitted is not None:
        await emit(emitted)
    return sub


async def unsubscribe_subscriber(subscriber_id: int, raw_token: str) -> Subscriber | None:
    """Unsubscribe a subscriber if ``raw_token`` matches its derived unsubscribe token."""
    if not raw_token:
        return None
    now = dates.now()
    emitted: SubscriberUnsubscribed | None = None

    async with db.session() as session:
        sub = await session.get(Subscriber, subscriber_id, with_for_update=True)
        if sub is None:
            return None
        if not _matches_unsubscribe_token(sub.id, sub.email, raw_token):
            return None
        if sub.status != "unsubscribed":
            sub.status = "unsubscribed"
            sub.unsubscribed_at = now
            sub.token_hash = ""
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

    Atomically transitions ``status`` from ``draft`` to ``sending`` so concurrent dispatches
    cannot create duplicate deliveries or double-send. Returns queued recipient count.
    """
    async with db.session() as session:
        claimed = await session.execute(
            sa.update(NewsletterIssue)
            .where(NewsletterIssue.id == issue_id, NewsletterIssue.status == "draft")
            .values(status="sending")
        )
        if (getattr(claimed, "rowcount", 0) or 0) == 0:
            existing = await session.get(NewsletterIssue, issue_id)
            if existing is None:
                raise LookupError(f"Newsletter issue {issue_id} not found.")
            raise ValueError(f"Newsletter issue {issue_id} is already {existing.status}.")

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
            session.add(
                NewsletterDelivery(
                    issue_id=issue_id,
                    subscriber_id=sub.id,
                    email=sub.email,
                    status="queued",
                )
            )
        count = len(subscribers)
        update_values: dict[str, Any] = {"recipient_count": count}
        if count == 0:
            update_values["status"] = "sent"
            update_values["sent_at"] = dates.now()
        await session.execute(
            sa.update(NewsletterIssue).where(NewsletterIssue.id == issue_id).values(**update_values)
        )
        await session.flush()

    if count > 0:
        try:
            await require_app("karu_content").queue.dispatch(
                send_newsletter_issue(issue_id=issue_id)
            )
        except BaseException:
            async with db.session() as session:
                non_queued = int(
                    (
                        await session.scalar(
                            sa.select(sa.func.count(NewsletterDelivery.id)).where(
                                NewsletterDelivery.issue_id == issue_id,
                                NewsletterDelivery.status != "queued",
                            )
                        )
                    )
                    or 0
                )
                if non_queued == 0:
                    await session.execute(
                        sa.delete(NewsletterDelivery).where(
                            NewsletterDelivery.issue_id == issue_id,
                            NewsletterDelivery.status == "queued",
                        )
                    )
                    await session.execute(
                        sa.update(NewsletterIssue)
                        .where(
                            NewsletterIssue.id == issue_id,
                            NewsletterIssue.status == "sending",
                        )
                        .values(status="draft", recipient_count=0)
                    )
                    await session.flush()
            raise
    return count


@job(name="content.send_newsletter_issue")
async def send_newsletter_issue(issue_id: int) -> None:
    """Deliver all queued recipients of ``issue_id`` idempotently across concurrent workers."""
    app = require_app("karu_content")
    settings = services_of(Settings)
    site_name = settings.brand.name if settings.brand is not None else app.config.app.name

    async with db.session(read_only=True) as session:
        issue = await session.get(NewsletterIssue, issue_id)
        if issue is None:
            return
        issue_status = issue.status
        subject = " ".join(issue.subject.split())  # a header holds one line
        preview_text = issue.preview_text
        body_html = render_markdown(issue.body_markdown)
        body_plain = strip_markdown(issue.body_markdown)
        queued_ids = list(
            (
                await session.scalars(
                    sa.select(NewsletterDelivery.id)
                    .where(
                        NewsletterDelivery.issue_id == issue_id,
                        NewsletterDelivery.status == "queued",
                    )
                    .order_by(NewsletterDelivery.id)
                )
            ).all()
        )

    processed_any = False
    for delivery_id in queued_ids:
        # Atomically claim this delivery row so concurrent workers never send duplicates.
        async with db.session() as session:
            claim = await session.execute(
                sa.update(NewsletterDelivery)
                .where(
                    NewsletterDelivery.id == delivery_id,
                    NewsletterDelivery.status == "queued",
                )
                .values(status="sending")
            )
            if (getattr(claim, "rowcount", 0) or 0) == 0:
                continue
            delivery = await session.get(NewsletterDelivery, delivery_id)
            if delivery is None:
                continue
            sub = await session.get(Subscriber, delivery.subscriber_id)
            if sub is None or sub.status != "confirmed":
                delivery.status = "failed"
                delivery.error = "Subscriber is no longer confirmed."
                await session.flush()
                processed_any = True
                continue
            recipient_email = delivery.email
            sub_id = sub.id
            sub_email = sub.email
            await session.flush()

        processed_any = True
        unsub_link = unsubscribe_url(sub_id, sub_email)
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
            await app.mail.to(recipient_email).send(mail)
        except asyncio.CancelledError:
            async with db.session() as session:
                row = await session.get(NewsletterDelivery, delivery_id)
                if row is not None and row.status == "sending":
                    row.status = "failed"
                    row.error = "Cancelled during delivery."
                    await session.flush()
            raise
        except Exception as exc:
            async with db.session() as session:
                row = await session.get(NewsletterDelivery, delivery_id)
                if row is not None:
                    row.status = "failed"
                    row.error = str(exc)[:500]
                    await session.flush()
        else:
            async with db.session() as session:
                row = await session.get(NewsletterDelivery, delivery_id)
                if row is not None:
                    row.status = "sent"
                    row.sent_at = dates.now()
                    await session.flush()

    if not processed_any and issue_status != "sending":
        return

    finalized = False
    async with db.session() as session:
        total_sent = int(
            (
                await session.scalar(
                    sa.select(sa.func.count(NewsletterDelivery.id)).where(
                        NewsletterDelivery.issue_id == issue_id,
                        NewsletterDelivery.status == "sent",
                    )
                )
            )
            or 0
        )
        total_failed = int(
            (
                await session.scalar(
                    sa.select(sa.func.count(NewsletterDelivery.id)).where(
                        NewsletterDelivery.issue_id == issue_id,
                        NewsletterDelivery.status == "failed",
                    )
                )
            )
            or 0
        )
        remaining = int(
            (
                await session.scalar(
                    sa.select(sa.func.count(NewsletterDelivery.id)).where(
                        NewsletterDelivery.issue_id == issue_id,
                        NewsletterDelivery.status.in_(("queued", "sending")),
                    )
                )
            )
            or 0
        )
        if remaining == 0:
            done = await session.execute(
                sa.update(NewsletterIssue)
                .where(NewsletterIssue.id == issue_id, NewsletterIssue.status != "sent")
                .values(
                    status="sent",
                    sent_at=dates.now(),
                    sent_count=total_sent,
                    failed_count=total_failed,
                )
            )
            finalized = (getattr(done, "rowcount", 0) or 0) == 1
        else:
            await session.execute(
                sa.update(NewsletterIssue)
                .where(NewsletterIssue.id == issue_id)
                .values(sent_count=total_sent, failed_count=total_failed)
            )
        await session.flush()

    if finalized:
        await emit(
            NewsletterSent(
                issue_id=issue_id,
                subject=subject,
                sent_count=total_sent,
                failed_count=total_failed,
            )
        )
