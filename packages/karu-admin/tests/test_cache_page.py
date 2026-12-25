"""The cache stores, and clearing one."""

from __future__ import annotations

import dataclasses

from admin_app import app_options, signed_in
from karu.cache import MemoryStore

from karu_admin import AdminPackage, anyone
from karu_admin.rules import no_one

PAGE = "/admin/cache"


async def test_one_store_is_cleared_and_no_other() -> None:
    options = app_options(AdminPackage(can_enter=anyone, can_operate=anyone))
    stores = {"default": MemoryStore(), "reports/daily": MemoryStore()}
    async with signed_in(dataclasses.replace(options, cache_stores=stores)) as client:
        reports, default = client.app.cache.use("reports/daily"), client.app.cache.use()
        await reports.put("may", "s3cret-total")
        await default.put("kept", 1)
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')
        page = (await client.get(PAGE)).assert_ok().assert_see("reports/daily")
        page.assert_see("MemoryStore").assert_dont_see("s3cret-total")
        address = f"{PAGE}/reports%252Fdaily/clear"
        page.assert_see(f'action="{address}"').assert_see_text("running twice")
        (await client.post(address)).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("Deleted 1 entry of reports/daily.")
        assert await reports.get("may") is None
        assert await default.get("kept") == 1
        (await client.post(f"{PAGE}/nope/clear")).assert_not_found()


async def test_only_operators_clear_a_cache() -> None:
    async with signed_in(app_options(AdminPackage(can_enter=anyone, can_operate=no_one))) as client:
        await client.app.cache.put("kept", 1)
        (await client.get("/admin")).assert_ok().assert_dont_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_forbidden()
        (await client.post(f"{PAGE}/default/clear")).assert_forbidden()
        assert await client.app.cache.get("kept") == 1
