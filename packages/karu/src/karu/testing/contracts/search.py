"""Reusable backend-agnostic contract suite for ``karu.search.SearchEngine`` engines."""

from __future__ import annotations

from karu.search.types import SearchEngine, SearchQuery, SearchResult
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_search_engine"]


async def contract_search_engine(
    engine: SearchEngine,
    *,
    index: str = "karu_contract_search",
) -> None:
    """Verify upsert, search, filters, sorting, pagination, facets, delete, flush, and status."""
    check(isinstance(engine, SearchEngine), "engine must satisfy karu.search.SearchEngine")

    await engine.flush(index)

    docs = [
        {
            "id": "1",
            "title": "Async Python Guide",
            "category": "python",
            "views": 300,
        },
        {
            "id": "2",
            "title": "Python Search Engines",
            "category": "python",
            "views": 150,
        },
        {
            "id": "3",
            "title": "Distributed Rust Systems",
            "category": "rust",
            "views": 500,
        },
    ]
    await engine.upsert(index, docs)

    # Full-text search
    res = await engine.search(SearchQuery(index=index, query="python"))
    check(isinstance(res, SearchResult), "search() must return SearchResult")
    check(res.total == 2, f"expected 2 hits for 'python', got {res.total}")
    check({h.id for h in res.hits} == {"1", "2"}, "unexpected hit IDs for 'python'")

    # Exact filter + facets
    filtered = await engine.search(
        SearchQuery(
            index=index,
            query="python",
            filters={"category": "python"},
            facets=("category",),
        )
    )
    check(filtered.total == 2, f"expected 2 filtered hits, got {filtered.total}")
    check(
        filtered.facets.get("category", {}).get("python") == 2,
        f"expected category facet count 2, got {filtered.facets!r}",
    )

    # Sorting & pagination
    sorted_page = await engine.search(
        SearchQuery(
            index=index,
            order_by=(("views", "desc"),),
            limit=2,
            page=1,
        )
    )
    check(sorted_page.total == 3, f"expected total 3, got {sorted_page.total}")
    check(
        [h.id for h in sorted_page.hits] == ["3", "1"],
        f"expected ['3', '1'], got {[h.id for h in sorted_page.hits]!r}",
    )

    page2 = await engine.search(
        SearchQuery(
            index=index,
            order_by=(("views", "desc"),),
            limit=2,
            page=2,
        )
    )
    check([h.id for h in page2.hits] == ["2"], f"expected ['2'] on page 2, got {page2.hits!r}")

    # Upsert update semantics
    await engine.upsert(
        index,
        [{"id": "2", "title": "Updated Python Search", "category": "python", "views": 999}],
    )
    updated = await engine.search(SearchQuery(index=index, query="updated"))
    check(updated.total == 1 and updated.hits[0].id == "2", "upsert update failed")

    # Delete
    await engine.delete(index, ["1"])
    after_del = await engine.search(SearchQuery(index=index))
    check(after_del.total == 2, f"expected 2 docs after delete, got {after_del.total}")
    check({h.id for h in after_del.hits} == {"2", "3"}, "unexpected IDs after delete")

    # Status
    st = await engine.status()
    check(isinstance(st, dict) and bool(st.get("engine")), f"invalid status payload: {st!r}")

    # Flush
    await engine.flush(index)
    after_flush = await engine.search(SearchQuery(index=index))
    check(after_flush.total == 0 and not after_flush.hits, "flush() did not clear index")
