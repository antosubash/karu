"""Contract tests for HTTP search engines (Meilisearch, Typesense) backed by MemorySearchEngine."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

import karu
from karu import SecretStr
from karu.search import (
    MeilisearchEngine,
    MemorySearchEngine,
    SearchQuery,
    TypesenseEngine,
)
from karu.testing import HttpFake
from karu.testing.contracts import contract_search_engine


def _parse_order_by(items: list[str]) -> tuple[tuple[str, Literal["asc", "desc"]], ...]:
    out: list[tuple[str, Literal["asc", "desc"]]] = []
    for item in items:
        if ":" not in item:
            continue
        col, raw_dir = item.split(":", 1)
        direction: Literal["asc", "desc"] = "desc" if raw_dir == "desc" else "asc"
        out.append((col, direction))
    return tuple(out)


async def test_meilisearch_engine_contract_via_http_fake() -> None:
    backend = MemorySearchEngine()

    def _index_name(req: Any) -> str:
        return str(req.url.path).split("/")[2]

    async def handle_documents(req: Any) -> Any:
        idx = _index_name(req)
        if req.method == "DELETE":
            await backend.flush(idx)
            return HttpFake.response({"taskUid": 1})
        await backend.upsert(idx, karu.json.loads(req.content))
        return HttpFake.response({"taskUid": 2})

    async def handle_delete_batch(req: Any) -> Any:
        await backend.delete(_index_name(req), [str(i) for i in karu.json.loads(req.content)])
        return HttpFake.response({"taskUid": 3})

    async def handle_search(req: Any) -> Any:
        idx = _index_name(req)
        body = karu.json.loads(req.content)
        filters: dict[str, Any] = {}
        for expr in body.get("filter", ()):
            field, _, raw_val = expr.partition(" = ")
            filters[field.strip()] = karu.json.loads(raw_val.strip())
        limit = int(body.get("limit", 20))
        offset = int(body.get("offset", 0))
        page = (offset // limit) + 1 if limit > 0 else 1
        res = await backend.search(
            SearchQuery(
                index=idx,
                query=body.get("q", ""),
                filters=filters,
                order_by=_parse_order_by(list(body.get("sort", ()))),
                facets=tuple(body.get("facets", ())),
                limit=limit,
                page=page,
            )
        )
        return HttpFake.response(
            {
                "hits": [hit.document for hit in res.hits],
                "estimatedTotalHits": res.total,
                "facetDistribution": res.facets,
            }
        )

    engine = MeilisearchEngine("https://meili.contract.test", api_key=SecretStr("meili-key"))
    with HttpFake() as fake:
        fake.fake(
            "https://meili.contract.test/indexes/*/documents/delete-batch", handle_delete_batch
        )
        fake.fake("https://meili.contract.test/indexes/*/documents", handle_documents)
        fake.fake("https://meili.contract.test/indexes/*/search", handle_search)
        fake.fake("https://meili.contract.test/health", HttpFake.response({"status": "available"}))
        await contract_search_engine(engine)


async def test_typesense_engine_contract_via_http_fake() -> None:
    backend = MemorySearchEngine()

    def _col_name(req: Any) -> str:
        return str(req.url.path).split("/")[2]

    async def handle_import(req: Any) -> Any:
        lines = [line for line in req.content.decode("utf-8").splitlines() if line.strip()]
        docs = [karu.json.loads(line) for line in lines]
        await backend.upsert(_col_name(req), docs)
        return HttpFake.response("\n".join('{"success":true}' for _ in lines), status=200)

    async def handle_delete(req: Any) -> Any:
        col = _col_name(req)
        qs = parse_qs(urlparse(str(req.url)).query)
        filter_by = qs.get("filter_by", [""])[0]
        if filter_by == "id:!=__karu_none__":
            await backend.flush(col)
            return HttpFake.response({"num_deleted": 0})
        ids = re.findall(r"`([^`]*)`", filter_by)
        await backend.delete(col, ids)
        return HttpFake.response({"num_deleted": len(ids)})

    async def handle_search(req: Any) -> Any:
        col = _col_name(req)
        qs = parse_qs(urlparse(str(req.url)).query)
        raw_q = qs.get("q", ["*"])[0]
        q = "" if raw_q == "*" else raw_q
        filters: dict[str, Any] = {}
        if "filter_by" in qs:
            for part in qs["filter_by"][0].split(" && "):
                field, _, raw_val = part.partition(":=")
                filters[field.strip()] = raw_val.strip().strip("`")
        res = await backend.search(
            SearchQuery(
                index=col,
                query=q,
                filters=filters,
                order_by=_parse_order_by(qs.get("sort_by", [""])[0].split(",")),
                facets=tuple(f for f in qs.get("facet_by", [""])[0].split(",") if f),
                limit=int(qs.get("per_page", ["20"])[0]),
                page=int(qs.get("page", ["1"])[0]),
            )
        )
        return HttpFake.response(
            {
                "found": res.total,
                "hits": [{"document": hit.document, "text_match": 100} for hit in res.hits],
                "facet_counts": [
                    {
                        "field_name": fname,
                        "counts": [{"value": k, "count": v} for k, v in counts.items()],
                    }
                    for fname, counts in res.facets.items()
                ],
            }
        )

    engine = TypesenseEngine("https://ts.contract.test", api_key=SecretStr("ts-key"))
    with HttpFake() as fake:
        fake.fake("https://ts.contract.test/collections/*/documents/import*", handle_import)
        fake.fake("https://ts.contract.test/collections/*/documents/search*", handle_search)
        fake.fake("https://ts.contract.test/collections/*/documents*", handle_delete)
        fake.fake("https://ts.contract.test/health", HttpFake.response({"ok": True}))
        await contract_search_engine(engine)
