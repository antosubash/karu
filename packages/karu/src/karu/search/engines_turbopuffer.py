"""Turbopuffer vector/hybrid search engine over karu.httpclient."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from karu._internal.json import SecretStr
from karu._internal.outbound import unwrap_secret, validate_https_url
from karu.httpclient.client import Client
from karu.search._http_common import (
    _http_json,
    _validate_filter_field,
    _validate_http_index,
)
from karu.search.types import SearchError, SearchHit, SearchQuery, SearchResult, extract_document

__all__ = ["TurbopufferEngine"]

_REGION_RE = re.compile(r"^[a-z0-9-]+$")


@dataclass(slots=True)
class TurbopufferEngine:
    """Turbopuffer vector/hybrid search engine over ``karu.httpclient``."""

    api_key: str | SecretStr = field(repr=False)
    region: str = "gcp-us-central1"
    base_url: str | None = None
    distance_metric: str = field(default="cosine_distance", kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _endpoint: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.base_url is not None and self.base_url.strip():
            raw_url = self.base_url.strip()
        else:
            cleaned_region = self.region.strip().lower()
            if not cleaned_region or not _REGION_RE.fullmatch(cleaned_region):
                raise ValueError(f"Invalid Turbopuffer region: {self.region!r}.")
            raw_url = f"https://{cleaned_region}.turbopuffer.com"
        self._endpoint = validate_https_url(
            raw_url,
            label="TurbopufferEngine",
            allow_http=self.allow_http_for_testing,
        ).rstrip("/")

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def _configure_client(self, base: Client) -> Client:
        token = unwrap_secret(self.api_key).strip()
        if not token:
            raise SearchError("TurbopufferEngine requires a non-empty api_key.")
        return base.accept_json().with_token(token)

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        if not documents:
            return
        rows = [extract_document(doc)[1] for doc in documents]
        url = f"{self._endpoint}/v2/namespaces/{_validate_http_index(index)}"
        payload = {"upsert_rows": rows, "distance_metric": self.distance_metric}
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Turbopuffer",
            action="upsert",
            send=lambda c: c.post(url, json=payload),
        )

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        url = f"{self._endpoint}/v2/namespaces/{_validate_http_index(index)}"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Turbopuffer",
            action="delete",
            send=lambda c: c.post(url, json={"deletes": id_list}),
        )

    async def flush(self, index: str) -> None:
        url = f"{self._endpoint}/v2/namespaces/{_validate_http_index(index)}"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Turbopuffer",
            action="flush",
            send=lambda c: c.delete(url),
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        url = f"{self._endpoint}/v2/namespaces/{_validate_http_index(query.index)}/query"
        top_k = query.page * query.limit
        payload: dict[str, Any] = {
            "top_k": top_k,
            "include_attributes": True,
        }
        if query.vector is not None:
            payload["rank_by"] = ["vector", "ANN", list(query.vector)]
        elif query.query.strip():
            payload["rank_by"] = ["text", "BM25", query.query.strip()]
        if query.filters:
            filter_items = [[_validate_filter_field(k), "Eq", v] for k, v in query.filters.items()]
            payload["filters"] = (
                filter_items[0] if len(filter_items) == 1 else ["And", filter_items]
            )

        data = await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Turbopuffer",
            action="search",
            send=lambda c: c.post(url, json=payload),
        )
        raw_rows = (
            data.get("rows", data.get("results", ()))
            if isinstance(data, Mapping)
            else (data if isinstance(data, list) else ())
        )
        all_hits: list[SearchHit] = []
        for row in raw_rows:
            if not isinstance(row, Mapping):
                continue
            doc = {k: v for k, v in row.items() if k not in ("$dist", "dist")}
            raw_dist = row.get("$dist", row.get("dist"))
            score = float(raw_dist) if isinstance(raw_dist, (int, float)) else None
            all_hits.append(SearchHit(id=str(row.get("id", "")), document=doc, score=score))
        start = (query.page - 1) * query.limit
        page_hits = all_hits[start : start + query.limit]
        return SearchResult(
            hits=tuple(page_hits),
            total=len(all_hits),
            page=query.page,
            per_page=query.limit,
        )

    async def status(self) -> dict[str, Any]:
        return {"engine": "turbopuffer", "healthy": True, "endpoint": self._endpoint}
