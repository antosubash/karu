"""Schema.org JSON-LD dictionary builders for Karu head rendering."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "article",
    "breadcrumb_list",
    "event",
    "faq_page",
    "organization",
    "product",
    "website",
]

_CONTEXT = "https://schema.org"


def _set_if(target: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        target[key] = value


def organization(
    name: str,
    *,
    url: str | None = None,
    logo: str | None = None,
    same_as: Sequence[str] = (),
    description: str | None = None,
) -> dict[str, Any]:
    """Build a Schema.org Organization JSON-LD object."""
    data: dict[str, Any] = {"@context": _CONTEXT, "@type": "Organization", "name": name}
    _set_if(data, "url", url)
    _set_if(data, "logo", logo)
    _set_if(data, "description", description)
    if same_as:
        data["sameAs"] = list(same_as)
    return data


def website(
    name: str,
    url: str,
    *,
    description: str | None = None,
    search_url_template: str | None = None,
) -> dict[str, Any]:
    """Build a Schema.org WebSite JSON-LD object with optional SearchAction."""
    data: dict[str, Any] = {
        "@context": _CONTEXT,
        "@type": "WebSite",
        "name": name,
        "url": url,
    }
    _set_if(data, "description", description)
    if search_url_template is not None:
        data["potentialAction"] = {
            "@type": "SearchAction",
            "target": {
                "@type": "EntryPoint",
                "urlTemplate": search_url_template,
            },
            "query-input": "required name=search_term_string",
        }
    return data


def article(
    headline: str,
    *,
    url: str | None = None,
    description: str | None = None,
    image: str | Sequence[str] | None = None,
    date_published: str | None = None,
    date_modified: str | None = None,
    author: str | Mapping[str, Any] | None = None,
    publisher: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Schema.org Article JSON-LD object."""
    data: dict[str, Any] = {
        "@context": _CONTEXT,
        "@type": "Article",
        "headline": headline,
    }
    _set_if(data, "url", url)
    _set_if(data, "description", description)
    if isinstance(image, str):
        data["image"] = image
    elif image is not None:
        data["image"] = list(image)
    _set_if(data, "datePublished", date_published)
    _set_if(data, "dateModified", date_modified)
    if isinstance(author, str):
        data["author"] = {"@type": "Person", "name": author}
    elif author is not None:
        data["author"] = dict(author)
    if publisher is not None:
        data["publisher"] = dict(publisher)
    return data


def breadcrumb_list(items: Sequence[tuple[str, str] | Mapping[str, Any]]) -> dict[str, Any]:
    """Build a Schema.org BreadcrumbList JSON-LD object from (name, url) pairs or dicts."""
    elements: list[dict[str, Any]] = []
    for position, entry in enumerate(items, start=1):
        if isinstance(entry, Mapping):
            item_name = str(entry["name"])
            item_url = str(entry["item"]) if "item" in entry else str(entry["url"])
        else:
            item_name, item_url = entry
        elements.append(
            {
                "@type": "ListItem",
                "position": position,
                "name": item_name,
                "item": item_url,
            }
        )
    return {
        "@context": _CONTEXT,
        "@type": "BreadcrumbList",
        "itemListElement": elements,
    }


def product(
    name: str,
    *,
    description: str | None = None,
    image: str | Sequence[str] | None = None,
    sku: str | None = None,
    brand: str | None = None,
    price: str | float | int | None = None,
    currency: str | None = None,
    availability: str | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Build a Schema.org Product JSON-LD object with optional Offer details."""
    data: dict[str, Any] = {"@context": _CONTEXT, "@type": "Product", "name": name}
    _set_if(data, "description", description)
    if isinstance(image, str):
        data["image"] = image
    elif image is not None:
        data["image"] = list(image)
    _set_if(data, "sku", sku)
    if brand is not None:
        data["brand"] = {"@type": "Brand", "name": brand}
    if price is not None or currency is not None or availability is not None or url is not None:
        offer: dict[str, Any] = {"@type": "Offer"}
        _set_if(offer, "price", price)
        _set_if(offer, "priceCurrency", currency)
        _set_if(offer, "availability", availability)
        _set_if(offer, "url", url)
        data["offers"] = offer
    return data


def faq_page(questions: Sequence[tuple[str, str] | Mapping[str, str]]) -> dict[str, Any]:
    """Build a Schema.org FAQPage JSON-LD object from (question, answer) pairs or dicts."""
    entities: list[dict[str, Any]] = []
    for entry in questions:
        if isinstance(entry, Mapping):
            q = entry["question"]
            a = entry["answer"]
        else:
            q, a = entry
        entities.append(
            {
                "@type": "Question",
                "name": q,
                "acceptedAnswer": {"@type": "Answer", "text": a},
            }
        )
    return {
        "@context": _CONTEXT,
        "@type": "FAQPage",
        "mainEntity": entities,
    }


def event(
    name: str,
    start_date: str,
    *,
    end_date: str | None = None,
    location: str | Mapping[str, Any] | None = None,
    description: str | None = None,
    url: str | None = None,
    image: str | Sequence[str] | None = None,
    organizer: str | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Schema.org Event JSON-LD object."""
    data: dict[str, Any] = {
        "@context": _CONTEXT,
        "@type": "Event",
        "name": name,
        "startDate": start_date,
    }
    _set_if(data, "endDate", end_date)
    _set_if(data, "description", description)
    _set_if(data, "url", url)
    if isinstance(image, str):
        data["image"] = image
    elif image is not None:
        data["image"] = list(image)
    if isinstance(location, str):
        data["location"] = {"@type": "Place", "name": location}
    elif location is not None:
        data["location"] = dict(location)
    if isinstance(organizer, str):
        data["organizer"] = {"@type": "Organization", "name": organizer}
    elif organizer is not None:
        data["organizer"] = dict(organizer)
    return data
