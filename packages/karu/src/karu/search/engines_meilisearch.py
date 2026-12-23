"""Meilisearch HTTP search engine built on karu.httpclient."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from karu._internal.json import SecretStr
from karu._internal.outbound import unwrap_secret, validate_https_url
from karu.httpclient.client import Client
from karu.search._http_common import (
    _format_meili_filter,
    _http_json,
    _validate_filter_field,
    _validate_http_index,
)
from karu.search.types import SearchError, SearchHit, SearchQuery, SearchResult, extract_document

__all__ = ["MeilisearchEngine"]


@dataclass(slots=True)
class MeilisearchEngine:
    """Meilisearch HTTP search engine built on ``karu.httpclient``."""

    host: str
    api_key: str | SecretStr | None = field(default=None, repr=False)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _base_url: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._base_url = validate_https_url(
            self.host,
            label="MeilisearchEngine",
            allow_http=self.allow_http_for_testing,
        ).rstrip("/")

    @property
    def base_url(self) -> str:
        return self._base_url

    def _configure_client(self, base: Client) -> Client:
        client = base.accept_json()
        token = unwrap_secret(self.api_key).strip()
        if token:
            client = client.with_token(token)
        return client

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        if not documents:
            return
        docs = [extract_document(doc)[1] for doc in documents]
        url = f"{self._base_url}/indexes/{_validate_http_index(index)}/documents"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Meilisearch",
            action="upsert",
            send=lambda c: c.post(url, json=docs),
        )

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        url = f"{self._base_url}/indexes/{_validate_http_index(index)}/documents/delete-batch"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Meilisearch",
            action="delete",
            send=lambda c: c.post(url, json=id_list),
        )

    async def flush(self, index: str) -> None:
        url = f"{self._base_url}/indexes/{_validate_http_index(index)}/documents"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Meilisearch",
            action="flush",
            send=lambda c: c.delete(url),
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        url = f"{self._base_url}/indexes/{_validate_http_index(query.index)}/search"
        payload: dict[str, Any] = {
            "q": query.query,
            "limit": query.limit,
            "offset": (query.page - 1) * query.limit,
        }
        if query.filters:
            payload["filter"] = _format_meili_filter(query.filters)
        if query.order_by:
            payload["sort"] = [
                f"{_validate_filter_field(col)}:{direction}" for col, direction in query.order_by
            ]
        if query.facets:
            payload["facets"] = [_validate_filter_field(f) for f in query.facets]
        if query.vector is not None:
            payload["vector"] = list(query.vector)

        data = await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Meilisearch",
            action="search",
            send=lambda c: c.post(url, json=payload),
        )
        if not isinstance(data, dict):
            raise SearchError("Meilisearch returned an unexpected search payload.")
        raw_hits = data.get("hits") or []
        hits = tuple(
            SearchHit(
                id=str(item.get("id", "")),
                document=dict(item),
                score=float(item["_rankingScore"]) if "_rankingScore" in item else None,
            )
            for item in raw_hits
            if isinstance(item, Mapping)
        )
        total = int(data.get("estimatedTotalHits", data.get("totalHits", len(hits))))
        raw_facets = data.get("facetDistribution") or {}
        facets = {
            str(k): {str(fk): int(fv) for fk, fv in v.items()}
            for k, v in raw_facets.items()
            if isinstance(v, Mapping)
        }
        return SearchResult(
            hits=hits,
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def status(self) -> dict[str, Any]:
        url = f"{self._base_url}/health"
        data = await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Meilisearch",
            action="health check",
            send=lambda c: c.get(url),
        )
        healthy = isinstance(data, Mapping) and data.get("status") == "available"
        return {"engine": "meilisearch", "healthy": healthy, "raw": data}
