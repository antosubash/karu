"""Reusable backend-agnostic contract suite for ``karu.search.SearchEngine`` engines."""

from __future__ import annotations

from typing import Any

from karu.search.manager import SearchManager
from karu.search.types import SearchEngine, SearchQuery, SearchResult
from karu.testing.contracts._helpers import require_capability as check

__all__ = ["contract_search_engine"]


async def contract_search_engine(
    engine: SearchEngine,
    *,
    index: str = "karu_contract_search",
    vector_only: bool = False,
) -> None:
    """Verify upsert, search, filters, sorting, pagination, facets, delete, flush, and status."""
    check(isinstance(engine, SearchEngine), "engine must satisfy karu.search.SearchEngine")

    await engine.flush(index)

    probe: tuple[float, ...] | None = (1.0, 0.0, 0.0) if vector_only else None

    docs: list[dict[str, Any]] = [
        {
            "id": "1",
            "title": "Async Python Guide",
            "category": "python",
            "views": 300,
            **({"embedding": [1.0, 0.0, 0.0]} if vector_only else {}),
        },
        {
            "id": "2",
            "title": "Python Search Engines",
            "category": "python",
            "views": 150,
            **({"embedding": [0.9, 0.1, 0.0]} if vector_only else {}),
        },
        {
            "id": "3",
            "title": "Distributed Rust Systems",
            "category": "rust",
            "views": 500,
            **({"embedding": [0.0, 1.0, 0.0]} if vector_only else {}),
        },
    ]
    await engine.upsert(index, docs)

    # Primary search (full-text or vector similarity ranking)
    if vector_only:
        res = await engine.search(SearchQuery(index=index, vector=probe))
        check(isinstance(res, SearchResult), "search() must return SearchResult")
        check(res.total == 3, f"expected 3 hits, got {res.total}")
        check([h.id for h in res.hits] == ["1", "2", "3"], f"unexpected vector order: {res.hits!r}")
    else:
        res = await engine.search(SearchQuery(index=index, query="python"))
        check(isinstance(res, SearchResult), "search() must return SearchResult")
        check(res.total == 2, f"expected 2 hits for 'python', got {res.total}")
        check({h.id for h in res.hits} == {"1", "2"}, "unexpected hit IDs for 'python'")

    everything = await engine.search(SearchQuery(index=index))
    check(everything.total == 3, "a query without text or vector must list every document")

    # Exact filter + facets
    filtered = await engine.search(
        SearchQuery(
            index=index,
            query="" if vector_only else "python",
            vector=probe,
            filters={"category": "python"},
            facets=("category",),
        )
    )
    check(filtered.total == 2, f"expected 2 filtered hits, got {filtered.total}")
    check({h.id for h in filtered.hits} == {"1", "2"}, "unexpected filtered hit IDs")
    check(
        filtered.facets.get("category", {}).get("python") == 2,
        f"expected category facet count 2, got {filtered.facets!r}",
    )

    # A second condition on a field never replaces the first
    builder = SearchManager(engine=engine).query(index)
    if probe is not None:
        builder = builder.vector(probe)
    builder = builder.where("category", "python")
    again = await builder.where("category", "python").get()
    check({h.id for h in again.hits} == {"1", "2"}, "the same where() twice must change nothing")
    try:
        builder.where("category", "rust")
    except ValueError:
        pass
    else:
        check(False, "where() must refuse another value for a field that it filters by")

    # Sorting & pagination
    sorted_page = await engine.search(
        SearchQuery(
            index=index,
            vector=probe,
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
            vector=probe,
            order_by=(("views", "desc"),),
            limit=2,
            page=2,
        )
    )
    check([h.id for h in page2.hits] == ["2"], f"expected ['2'] on page 2, got {page2.hits!r}")

    # Upsert update semantics
    updated_doc: dict[str, Any] = {
        "id": "2",
        "title": "Updated Python Search",
        "category": "python",
        "views": 999,
        **({"embedding": [0.0, 0.0, 1.0]} if vector_only else {}),
    }
    await engine.upsert(index, [updated_doc])
    if vector_only:
        updated = await engine.search(SearchQuery(index=index, vector=(0.0, 0.0, 1.0), limit=1))
        check(
            updated.total == 3 and len(updated.hits) == 1 and updated.hits[0].id == "2",
            "upsert update failed",
        )
    else:
        updated = await engine.search(SearchQuery(index=index, query="updated"))
        check(updated.total == 1 and updated.hits[0].id == "2", "upsert update failed")

    # A repeated id in one batch keeps the last document, and a filter matches an item of a list
    def tagged(title: str, tags: list[str]) -> dict[str, Any]:
        embedding = {"embedding": [1.0, 0.0, 0.0]} if vector_only else {}
        return {"id": "1", "title": title, "category": "python", "tags": tags, **embedding}

    await engine.upsert(index, [tagged("First", ["old"]), tagged("Second", ["new", "guide"])])
    by_tag = await engine.search(SearchQuery(index=index, vector=probe, filters={"tags": "guide"}))
    check(
        [h.document["title"] for h in by_tag.hits] == ["Second"],
        f"expected the last document with id '1', got {by_tag.hits!r}",
    )

    if vector_only:
        narrowed = await engine.search(SearchQuery(index=index, query="rust", vector=probe))
        check([h.id for h in narrowed.hits] == ["3"], "text beside a vector must narrow the hits")

    # Delete
    await engine.delete(index, ["1"])
    after_del = await engine.search(SearchQuery(index=index, vector=probe))
    check(after_del.total == 2, f"expected 2 docs after delete, got {after_del.total}")
    check({h.id for h in after_del.hits} == {"2", "3"}, "unexpected IDs after delete")

    # Status
    st = await engine.status()
    check(isinstance(st, dict) and bool(st.get("engine")), f"invalid status payload: {st!r}")

    # Flush
    await engine.flush(index)
    after_flush = await engine.search(SearchQuery(index=index, vector=probe))
    check(after_flush.total == 0 and not after_flush.hits, "flush() did not clear index")
