"""RSS 2.0 and Atom 1.0 feed renderers for ``karu-content`` collections."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import format_datetime
from xml.etree import ElementTree as ET

from karu.i18n import gettext as _

from karu_content.collections import Collection
from karu_content.markdown import strip_markdown
from karu_content.models import ContentEntry

_NOT_XML_RE = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
"""Characters that XML 1.0 can't have, not even escaped."""


def _document(root: ET.Element) -> str:
    xml = _NOT_XML_RE.sub("", ET.tostring(root, encoding="unicode"))
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{xml}'


def _utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def _entry_summary(entry: ContentEntry) -> str:
    if entry.summary.strip():
        return entry.summary.strip()
    if entry.body_markdown.strip():
        plain = strip_markdown(entry.body_markdown[:4000])  # 280 characters are used
        return plain[:280] + ("…" if len(plain) > 280 else "")
    return entry.title


def render_rss(
    *,
    site_name: str,
    collection: Collection,
    site_url: str,
    feed_url: str,
    entries: Sequence[tuple[ContentEntry, str]],
) -> str:
    """Render an RSS 2.0 XML document for ``entries`` (each paired with its absolute URL)."""
    rss = ET.Element("rss", {"version": "2.0", "xmlns:atom": "http://www.w3.org/2005/Atom"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = f"{site_name} — {_(collection.label)}"
    ET.SubElement(channel, "link").text = site_url
    ET.SubElement(channel, "description").text = (
        _(collection.description)
        if collection.description
        else _("Latest {label} from {site}").format(label=_(collection.label), site=site_name)
    )
    ET.SubElement(
        channel,
        "atom:link",
        {"href": feed_url, "rel": "self", "type": "application/rss+xml"},
    )

    for entry, url in entries:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = entry.title
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "guid", {"isPermaLink": "true"}).text = url
        ET.SubElement(item, "description").text = _entry_summary(entry)
        pub = _utc(entry.published_at or entry.created_at)
        if pub is not None:
            ET.SubElement(item, "pubDate").text = format_datetime(pub, usegmt=True)

    return _document(rss)


def render_atom(
    *,
    site_name: str,
    collection: Collection,
    site_url: str,
    feed_url: str,
    entries: Sequence[tuple[ContentEntry, str]],
    now: datetime,
) -> str:
    """Render an Atom 1.0 XML document for ``entries`` (each paired with its absolute URL)."""
    feed = ET.Element("feed", {"xmlns": "http://www.w3.org/2005/Atom"})
    ET.SubElement(feed, "title").text = f"{site_name} — {_(collection.label)}"
    ET.SubElement(feed, "id").text = feed_url
    ET.SubElement(feed, "link", {"href": site_url, "rel": "alternate"})
    ET.SubElement(feed, "link", {"href": feed_url, "rel": "self", "type": "application/atom+xml"})
    moments = [dt for e, _ in entries if (dt := _utc(e.updated_at or e.published_at)) is not None]
    latest = max(moments) if moments else _utc(now)
    if latest is not None:
        ET.SubElement(feed, "updated").text = latest.isoformat().replace("+00:00", "Z")

    for entry, url in entries:
        el = ET.SubElement(feed, "entry")
        ET.SubElement(el, "title").text = entry.title
        ET.SubElement(el, "id").text = url
        ET.SubElement(el, "link", {"href": url, "rel": "alternate"})
        ET.SubElement(el, "summary").text = _entry_summary(entry)
        if collection.show_author and entry.author_name:
            author = ET.SubElement(el, "author")
            ET.SubElement(author, "name").text = entry.author_name
        updated = _utc(entry.updated_at or entry.published_at or entry.created_at)
        if updated is not None:
            ET.SubElement(el, "updated").text = updated.isoformat().replace("+00:00", "Z")
        published = _utc(entry.published_at)
        if published is not None:
            ET.SubElement(el, "published").text = published.isoformat().replace("+00:00", "Z")

    return _document(feed)
