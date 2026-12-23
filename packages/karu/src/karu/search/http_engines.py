"""External HTTP search engines (Meilisearch, Typesense, Turbopuffer) over karu.httpclient."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from karu._internal.json import SecretStr, encode_json_str
from karu._internal.outbound import outbound_http_client, unwrap_secret, validate_https_url
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpClientError, HttpConnectionError
from karu.search.types import SearchError, SearchHit, SearchQuery, SearchResult, extract_document

__all__ = [
    "MeilisearchEngine",
    "TurbopufferEngine",
    "TypesenseEngine",
]

_REGION_RE = re.compile(r"^[a-z0-9-]+$")


def _parse_json_response(response: Any, *, provider: str) -> Any:
    if response.status < 200 or response.status >= 300:
        raise SearchError(f"{provider} request failed with HTTP {response.status}.")
    if not response.body.strip():
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise SearchError(f"{provider} returned invalid JSON.") from exc


def _format_meili_filter(filters: Mapping[str, Any]) -> list[str]:
    clauses: list[str] = []
    for key, val in filters.items():
        if isinstance(val, bool):
            clauses.append(f"{key} = {'true' if val else 'false'}")
        elif isinstance(val, (int, float)):
            clauses.append(f"{key} = {val}")
        else:
            escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
            clauses.append(f'{key} = "{escaped}"')
    return clauses


def _format_typesense_filter(filters: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key, val in filters.items():
        if isinstance(val, bool):
            parts.append(f"{key}:={'true' if val else 'false'}")
        elif isinstance(val, (int, float)):
            parts.append(f"{key}:={val}")
        else:
            escaped = str(val).replace("`", "\\`")
            parts.append(f"{key}:=`{escaped}`")
    return " && ".join(parts)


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
        url = f"{self._base_url}/indexes/{quote(index, safe='')}/documents"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).post(url, json=docs)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Meilisearch upsert failed: {exc}") from exc
        _parse_json_response(response, provider="Meilisearch")

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        url = f"{self._base_url}/indexes/{quote(index, safe='')}/documents/delete-batch"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).post(url, json=id_list)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Meilisearch delete failed: {exc}") from exc
        _parse_json_response(response, provider="Meilisearch")

    async def flush(self, index: str) -> None:
        url = f"{self._base_url}/indexes/{quote(index, safe='')}/documents"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).delete(url)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Meilisearch flush failed: {exc}") from exc
        _parse_json_response(response, provider="Meilisearch")

    async def search(self, query: SearchQuery) -> SearchResult:
        url = f"{self._base_url}/indexes/{quote(query.index, safe='')}/search"
        payload: dict[str, Any] = {
            "q": query.query,
            "limit": query.limit,
            "offset": (query.page - 1) * query.limit,
        }
        if query.filters:
            payload["filter"] = _format_meili_filter(query.filters)
        if query.order_by:
            payload["sort"] = [f"{col}:{direction}" for col, direction in query.order_by]
        if query.facets:
            payload["facets"] = list(query.facets)
        if query.vector is not None:
            payload["vector"] = list(query.vector)

        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).post(url, json=payload)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Meilisearch search failed: {exc}") from exc

        data = _parse_json_response(response, provider="Meilisearch")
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
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).get(url)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Meilisearch health check failed: {exc}") from exc
        data = _parse_json_response(response, provider="Meilisearch")
        healthy = isinstance(data, Mapping) and data.get("status") == "available"
        return {"engine": "meilisearch", "healthy": healthy, "raw": data}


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
        url = f"{self._base_url}/collections/{quote(index, safe='')}/documents/import"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                client = self._configure_client(base).with_headers({"Content-Type": "text/plain"})
                response = await client.post(url, params={"action": "upsert"}, content=body)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Typesense upsert failed: {exc}") from exc
        if response.status < 200 or response.status >= 300:
            raise SearchError(f"Typesense request failed with HTTP {response.status}.")

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        url = f"{self._base_url}/collections/{quote(index, safe='')}/documents"
        filter_by = f"id:=[{','.join(id_list)}]"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).delete(
                    url, params={"filter_by": filter_by}
                )
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Typesense delete failed: {exc}") from exc
        _parse_json_response(response, provider="Typesense")

    async def flush(self, index: str) -> None:
        url = f"{self._base_url}/collections/{quote(index, safe='')}/documents"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).delete(
                    url, params={"filter_by": "id:!=__karu_none__"}
                )
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Typesense flush failed: {exc}") from exc
        _parse_json_response(response, provider="Typesense")

    async def search(self, query: SearchQuery) -> SearchResult:
        url = f"{self._base_url}/collections/{quote(query.index, safe='')}/documents/search"
        params: dict[str, Any] = {
            "q": query.query.strip() or "*",
            "query_by": self.default_query_by,
            "per_page": str(query.limit),
            "page": str(query.page),
        }
        if query.filters:
            params["filter_by"] = _format_typesense_filter(query.filters)
        if query.order_by:
            params["sort_by"] = ",".join(f"{col}:{direction}" for col, direction in query.order_by)
        if query.facets:
            params["facet_by"] = ",".join(query.facets)
        if query.vector is not None:
            vec_csv = ",".join(repr(v) for v in query.vector)
            params["vector_query"] = f"embedding:([{vec_csv}], k:{query.limit})"

        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).get(url, params=params)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Typesense search failed: {exc}") from exc

        data = _parse_json_response(response, provider="Typesense")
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
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).get(url)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Typesense health check failed: {exc}") from exc
        data = _parse_json_response(response, provider="Typesense")
        healthy = isinstance(data, Mapping) and bool(data.get("ok"))
        return {"engine": "typesense", "healthy": healthy, "raw": data}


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
        url = f"{self._endpoint}/v2/namespaces/{quote(index, safe='')}"
        payload = {"upsert_rows": rows, "distance_metric": self.distance_metric}
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).post(url, json=payload)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Turbopuffer upsert failed: {exc}") from exc
        _parse_json_response(response, provider="Turbopuffer")

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        url = f"{self._endpoint}/v2/namespaces/{quote(index, safe='')}"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).post(url, json={"deletes": id_list})
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Turbopuffer delete failed: {exc}") from exc
        _parse_json_response(response, provider="Turbopuffer")

    async def flush(self, index: str) -> None:
        url = f"{self._endpoint}/v2/namespaces/{quote(index, safe='')}"
        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).delete(url)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Turbopuffer flush failed: {exc}") from exc
        _parse_json_response(response, provider="Turbopuffer")

    async def search(self, query: SearchQuery) -> SearchResult:
        url = f"{self._endpoint}/v2/namespaces/{quote(query.index, safe='')}/query"
        payload: dict[str, Any] = {
            "top_k": query.limit,
            "include_attributes": True,
        }
        if query.vector is not None:
            payload["rank_by"] = ["vector", "ANN", list(query.vector)]
        elif query.query.strip():
            payload["rank_by"] = ["text", "BM25", query.query.strip()]
        if query.filters:
            filter_items = [[k, "Eq", v] for k, v in query.filters.items()]
            payload["filters"] = (
                filter_items[0] if len(filter_items) == 1 else ["And", filter_items]
            )

        async with outbound_http_client(self.http_client, timeout=self.timeout) as base:
            try:
                response = await self._configure_client(base).post(url, json=payload)
            except (HttpClientError, HttpConnectionError) as exc:
                raise SearchError(f"Turbopuffer search failed: {exc}") from exc

        data = _parse_json_response(response, provider="Turbopuffer")
        raw_rows = (
            data.get("rows", data.get("results", ()))
            if isinstance(data, Mapping)
            else (data if isinstance(data, list) else ())
        )
        hits: list[SearchHit] = []
        for row in raw_rows:
            if not isinstance(row, Mapping):
                continue
            doc = {k: v for k, v in row.items() if k not in ("$dist", "dist")}
            raw_dist = row.get("$dist", row.get("dist"))
            score = float(raw_dist) if isinstance(raw_dist, (int, float)) else None
            hits.append(SearchHit(id=str(row.get("id", "")), document=doc, score=score))
        return SearchResult(
            hits=tuple(hits),
            total=len(hits),
            page=query.page,
            per_page=query.limit,
        )

    async def status(self) -> dict[str, Any]:
        return {"engine": "turbopuffer", "healthy": True, "endpoint": self._endpoint}
