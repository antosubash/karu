"""Typesense HTTP search engine built on karu.httpclient."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from karu._internal.json import SecretStr, decode_json, encode_json_str
from karu._internal.outbound import unwrap_secret, validate_https_url
from karu.httpclient.client import Client
from karu.search._http_common import (
    _escape_typesense_str,
    _format_typesense_filter,
    _http_json,
    _http_request,
    _validate_filter_field,
    _validate_http_index,
)
from karu.search.types import SearchError, SearchHit, SearchQuery, SearchResult, extract_document

__all__ = ["TypesenseEngine"]


@dataclass(slots=True)
class TypesenseEngine:
    """Typesense HTTP search engine built on ``karu.httpclient``."""

    host: str
    api_key: str | SecretStr = field(repr=False)
    default_query_by: str = field(default="*", kw_only=True)
    http_client: Client | None = field(default=None, kw_only=True, repr=False)
    timeout: float = field(default=15.0, kw_only=True)
    allow_http_for_testing: bool = field(default=False, kw_only=True)
    _base_url: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._base_url = validate_https_url(
            self.host,
            label="TypesenseEngine",
            allow_http=self.allow_http_for_testing,
        ).rstrip("/")

    @property
    def base_url(self) -> str:
        return self._base_url

    def _configure_client(self, base: Client) -> Client:
        token = unwrap_secret(self.api_key).strip()
        if not token:
            raise SearchError("TypesenseEngine requires a non-empty api_key.")
        return base.accept_json().with_headers({"X-TYPESENSE-API-KEY": token})

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        if not documents:
            return
        lines = [encode_json_str(extract_document(doc)[1]) for doc in documents]
        body = "\n".join(lines).encode("utf-8")
        url = f"{self._base_url}/collections/{_validate_http_index(index)}/documents/import"
        response = await _http_request(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            action="Typesense upsert",
            send=lambda c: c.with_headers({"Content-Type": "text/plain"}).post(
                url, params={"action": "upsert"}, content=body
            ),
        )
        if response.status < 200 or response.status >= 300:
            raise SearchError(f"Typesense request failed with HTTP {response.status}.")
        for raw_line in response.body.splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                entry = decode_json(stripped)
            except ValueError as exc:
                raise SearchError("Typesense import returned invalid JSONL.") from exc
            if not isinstance(entry, Mapping):
                raise SearchError("Typesense import returned an unexpected JSONL entry.")
            if entry.get("success") is False:
                err = entry.get("error", "unknown import error")
                raise SearchError(f"Typesense upsert failed: {err}")

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        url = f"{self._base_url}/collections/{_validate_http_index(index)}/documents"
        escaped_ids = ",".join(f"`{_escape_typesense_str(item)}`" for item in id_list)
        filter_by = f"id:=[{escaped_ids}]"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Typesense",
            action="delete",
            send=lambda c: c.delete(url, params={"filter_by": filter_by}),
        )

    async def flush(self, index: str) -> None:
        url = f"{self._base_url}/collections/{_validate_http_index(index)}/documents"
        await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Typesense",
            action="flush",
            send=lambda c: c.delete(url, params={"filter_by": "id:!=__karu_none__"}),
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        url = f"{self._base_url}/collections/{_validate_http_index(query.index)}/documents/search"
        params: dict[str, Any] = {
            "q": query.query.strip() or "*",
            "query_by": self.default_query_by,
            "per_page": str(query.limit),
            "page": str(query.page),
        }
        if query.filters:
            params["filter_by"] = _format_typesense_filter(query.filters)
        if query.order_by:
            params["sort_by"] = ",".join(
                f"{_validate_filter_field(col)}:{direction}" for col, direction in query.order_by
            )
        if query.facets:
            params["facet_by"] = ",".join(_validate_filter_field(f) for f in query.facets)
        if query.vector is not None:
            vec_csv = ",".join(repr(v) for v in query.vector)
            k = query.page * query.limit
            params["vector_query"] = f"embedding:([{vec_csv}], k:{k})"

        data = await _http_json(
            self.http_client,
            timeout=self.timeout,
            configure=self._configure_client,
            provider="Typesense",
            action="search",
            send=lambda c: c.get(url, params=params),
        )
        if not isinstance(data, dict):
            raise SearchError("Typesense returned an unexpected search payload.")
        hits: list[SearchHit] = []
        for entry in data.get("hits") or []:
            if not isinstance(entry, Mapping):
                continue
            doc = entry.get("document")
            if not isinstance(doc, Mapping):
                continue
            raw_score = entry.get("text_match", entry.get("vector_distance"))
            score = float(raw_score) if isinstance(raw_score, (int, float)) else None
            hits.append(SearchHit(id=str(doc.get("id", "")), document=dict(doc), score=score))
        facets: dict[str, dict[str, int]] = {}
        for facet_entry in data.get("facet_counts") or []:
            if not isinstance(facet_entry, Mapping):
                continue
            fname = str(facet_entry.get("field_name", ""))
            counts = {
                str(c["value"]): int(c["count"])
                for c in facet_entry.get("counts") or []
                if isinstance(c, Mapping) and "value" in c and "count" in c
            }
            if fname:
                facets[fname] = counts
        total = int(data.get("found", len(hits)))
        return SearchResult(
            hits=tuple(hits),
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
            provider="Typesense",
            action="health check",
            send=lambda c: c.get(url),
        )
        healthy = isinstance(data, Mapping) and bool(data.get("ok"))
        return {"engine": "typesense", "healthy": healthy, "raw": data}
