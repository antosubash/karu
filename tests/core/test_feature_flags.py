"""Comprehensive tests for karu.feature scoped feature flags."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options, Registrar, Routes, ScopeError, StartupError, feature
from karu.config.env import read_testing_env
from karu.feature import (
    GLOBAL_SCOPE_KEY,
    DatabaseFeatureStore,
    FeatureManager,
    MemoryFeatureStore,
    features_migration,
    serialize_scope,
)
from karu.testing import CommandTester, FeatureFake, TestClient, two_apps
from karu.testing.contracts import contract_feature_store
from karu.web import Request, Response
from karu.web import json as json_response


@dataclass
class _User:
    id: int
    name: str
    is_beta: bool = False


@dataclass
class _SlugModel:
    slug: str

    def route_key(self) -> str:
        return self.slug

    def route_key_name(self) -> str:
        return "slug"


@dataclass
class _CustomScope:
    tenant: str

    def feature_scope_id(self) -> str:
        return f"tenant:{self.tenant}"


# ---------------------------------------------------------------------------
# 1. Store contract tests (Memory & Database)
# ---------------------------------------------------------------------------


async def test_memory_feature_store_contract() -> None:
    await contract_feature_store(MemoryFeatureStore())


async def test_database_feature_store_contract(tmp_path: Path) -> None:
    db_path = tmp_path / "features.db"
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(features_migration(),),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            store = DatabaseFeatureStore(app.db)
            await contract_feature_store(store)
    finally:
        await app.close()


async def test_database_feature_store_missing_table_hint(tmp_path: Path) -> None:
    from karu.db.errors import DBError

    db_path = tmp_path / "missing_table.db"
    app = App(Options(env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"})))
    try:
        async with app.scope():
            store = DatabaseFeatureStore(app.db)
            with pytest.raises(DBError, match="features_migration"):
                await store.get("beta", GLOBAL_SCOPE_KEY)
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 2. Scope serialization
# ---------------------------------------------------------------------------


def test_serialize_scope_supported_and_rejected_types() -> None:
    assert serialize_scope(None) == "__global__"
    assert serialize_scope(_CustomScope("acme")) == "tenant:acme"
    assert serialize_scope(_SlugModel("launch-post")) == "_SlugModel:launch-post"
    assert serialize_scope(_User(id=42, name="Ada")) == "_User:42"
    assert serialize_scope("org-9") == "str:org-9"
    assert serialize_scope(123) == "int:123"

    with pytest.raises(TypeError):
        serialize_scope(True)
    with pytest.raises(TypeError):
        serialize_scope(object())

    @dataclass
    class _Unsaved:
        id: int | None = None

    with pytest.raises(TypeError):
        serialize_scope(_Unsaved())

    class _EmptyScope:
        def feature_scope_id(self) -> str:
            return ""

    with pytest.raises(TypeError):
        serialize_scope(_EmptyScope())


# ---------------------------------------------------------------------------
# 3. Resolvers, variants, fluent ScopedFeatures API, and mutations
# ---------------------------------------------------------------------------


async def test_sync_async_resolvers_variants_and_fluent_api() -> None:
    calls: dict[str, int] = {"beta": 0, "tier": 0}

    def resolve_beta(user: Any) -> bool:
        calls["beta"] += 1
        return bool(getattr(user, "is_beta", False))

    async def resolve_tier(user: Any) -> dict[str, Any]:
        calls["tier"] += 1
        await asyncio.sleep(0)
        return {"plan": "pro" if getattr(user, "id", 0) == 1 else "free", "seats": 5}

    mgr = FeatureManager(
        definitions={
            "global-on": True,
            "global-off": False,
            "beta": resolve_beta,
            "tier": resolve_tier,
        }
    )

    alice = _User(id=1, name="Alice", is_beta=True)
    bob = _User(id=2, name="Bob", is_beta=False)

    assert await mgr.active("global-on") is True
    assert await mgr.inactive("global-off") is True
    assert await mgr.active("undefined-flag") is False

    # Scoped evaluation with sync + async resolvers and rich JSON variants
    alice_scope = mgr.for_scope(alice)
    bob_scope = mgr.for_scope(bob)

    assert await alice_scope.active("beta") is True
    assert await bob_scope.active("beta") is False
    assert await alice_scope.value("tier") == {"plan": "pro", "seats": 5}
    assert await bob_scope.value("tier") == {"plan": "free", "seats": 5}
    assert await alice_scope.values(("beta", "tier")) == {
        "beta": True,
        "tier": {"plan": "pro", "seats": 5},
    }

    # First resolution persists to store; second call does not re-run resolvers
    assert await alice_scope.active("beta") is True
    assert await alice_scope.value("tier") == {"plan": "pro", "seats": 5}
    assert calls == {"beta": 2, "tier": 2}

    # all_active / some_active
    assert await alice_scope.all_active(("beta", "tier")) is True
    assert await bob_scope.all_active(("beta", "tier")) is False
    assert await bob_scope.some_active(("beta", "tier")) is True
    assert await bob_scope.some_active(("beta", "global-off")) is False

    # when() with value-accepting and zero-arg callbacks (sync + async)
    got_active = await alice_scope.when("tier", lambda v: f"plan={v['plan']}")
    assert got_active == "plan=pro"

    async def _inactive_cb() -> str:
        return "disabled"

    got_inactive = await bob_scope.when("beta", lambda: "enabled", _inactive_cb)
    assert got_inactive == "disabled"

    # Mutations: activate, deactivate, forget, purge
    await bob_scope.activate("beta")
    assert await bob_scope.active("beta") is True
    await bob_scope.deactivate("beta")
    assert await bob_scope.inactive("beta") is True

    # Forget clears stored value so resolver runs again
    await alice_scope.forget("beta")
    assert await alice_scope.active("beta") is True
    assert calls["beta"] == 3

    # Purge removes stored values
    assert sorted(await mgr.stored_names()) == ["beta", "global-off", "global-on", "tier"]
    removed = await mgr.purge(["beta"])
    assert removed == 2
    assert "beta" not in await mgr.stored_names()

    removed_all = await mgr.purge()
    assert removed_all >= 3
    assert await mgr.stored_names() == []


# ---------------------------------------------------------------------------
# 4. Module-level helpers & UnitScope memoization / isolation
# ---------------------------------------------------------------------------


async def test_module_helpers_require_unit_scope() -> None:
    with pytest.raises(ScopeError):
        await feature.active("beta")
    with pytest.raises(ScopeError):
        feature.for_scope("u1")


async def test_unit_scope_memoization_invalidation_and_request_isolation() -> None:
    class _CountingStore(MemoryFeatureStore):
        def __init__(self) -> None:
            super().__init__()
            self.get_count = 0

        async def get(self, name: str, scope_key: str) -> tuple[bool, Any]:
            self.get_count += 1
            return await super().get(name, scope_key)

    store = _CountingStore()
    resolver_calls = 0

    def resolve_beta(scope: Any) -> bool:
        nonlocal resolver_calls
        resolver_calls += 1
        return scope == "alice"

    def api_routes(r: Any) -> None:
        async def check_handler(req: Request) -> Response:
            who = req.query_params.get("who", "alice")
            # Evaluate 3 times in the same request: should hit store once and memo twice.
            first = await feature.for_scope(who).active("beta")
            second = await feature.active("beta", scope=who)
            third = await feature.value("beta", scope=who)
            return json_response({"first": first, "second": second, "third": third})

        async def mutate_handler(req: Request) -> Response:
            who = req.query_params.get("who", "bob")
            before = await feature.active("beta", scope=who)
            await feature.activate("beta", scope=who, value="upgraded")
            after_activate = await feature.value("beta", scope=who)
            await feature.deactivate("beta", scope=who)
            after_deactivate = await feature.active("beta", scope=who)
            await feature.forget("beta", scope=who)
            after_forget = await feature.active("beta", scope=who)
            return json_response(
                {
                    "before": before,
                    "after_activate": after_activate,
                    "after_deactivate": after_deactivate,
                    "after_forget": after_forget,
                }
            )

        r.get("/check", check_handler)
        r.post("/mutate", mutate_handler)

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(api=api_routes),
            features={"beta": resolve_beta},
            feature_store=store,
        )
    )

    try:
        async with TestClient(app) as client:
            res = await client.get("/api/check?who=alice")
            assert res.status_code == 200
            assert res.json() == {"first": True, "second": True, "third": True}
            assert resolver_calls == 1
            assert store.get_count == 1

            # Concurrent requests for different scopes are isolated
            r_alice, r_bob = await asyncio.gather(
                client.get("/api/check?who=alice"),
                client.get("/api/check?who=bob"),
            )
            assert r_alice.json()["first"] is True
            assert r_bob.json()["first"] is False

            # Mutations invalidate/update current UnitScope memo immediately
            mut = await client.post("/api/mutate?who=bob")
            assert mut.status_code == 200
            assert mut.json() == {
                "before": False,
                "after_activate": "upgraded",
                "after_deactivate": False,
                "after_forget": False,
            }
    finally:
        await app.close()


async def test_two_apps_have_isolated_feature_managers() -> None:
    calls = 0

    def _next_opts() -> Options:
        nonlocal calls
        calls += 1
        return Options(features={"new-ui": calls == 1})

    async with two_apps(_next_opts) as pair:
        async with pair.a.app.scope():
            assert await feature.active("new-ui") is True
            await feature.activate("dynamic", value="from-a")
        async with pair.b.app.scope():
            assert await feature.active("new-ui") is False
            assert await feature.active("dynamic") is False


# ---------------------------------------------------------------------------
# 5. Package registration & fail-fast duplicate validation
# ---------------------------------------------------------------------------


async def test_package_registration_and_duplicate_fail_fast() -> None:
    class _BillingPkg:
        def register(self, r: Registrar) -> None:
            r.feature("billing-v2", lambda scope: scope == "vip")

    app = App(
        Options(
            env=read_testing_env(),
            packages=(_BillingPkg(),),
            features={"search-v2": True},
        )
    )
    try:
        assert app.features.defined_names() == ["billing-v2", "search-v2"]
        assert await app.features.active("billing-v2", scope="vip") is True
        assert await app.features.active("billing-v2", scope="free") is False
    finally:
        await app.close()

    # Duplicate across package and Options.features fails fast with StartupError
    with pytest.raises(StartupError, match="Duplicate feature flag name"):
        App(
            Options(
                env=read_testing_env(),
                packages=(_BillingPkg(),),
                features={"billing-v2": False},
            )
        )

    # Duplicate within package fails fast with StartupError
    class _DupPkg:
        def register(self, r: Registrar) -> None:
            r.feature("dup", True)
            r.feature("dup", False)

    with pytest.raises(StartupError, match="Duplicate feature flag name"):
        App(Options(env=read_testing_env(), packages=(_DupPkg(),)))


# ---------------------------------------------------------------------------
# 6. CLI command: feature:purge
# ---------------------------------------------------------------------------


async def test_feature_purge_cli_command() -> None:
    app = App(
        Options(
            env=read_testing_env(),
            features={"alpha": True, "beta": True},
        )
    )
    try:
        await app.features.activate("alpha", scope="u1")
        await app.features.activate("beta", scope="u1")
        await app.features.activate("beta", scope="u2")

        tester = CommandTester(app)
        res_named = await tester.run("feature:purge", "alpha")
        assert res_named.exit_code == 0
        assert "1" in res_named.output
        assert await app.features.stored_names() == ["beta"]

        res_all = await tester.run("feature:purge")
        assert res_all.exit_code == 0
        assert "2" in res_all.output
        assert await app.features.stored_names() == []
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 7. FeatureFake & client.features() / app.swap_features()
# ---------------------------------------------------------------------------


async def test_feature_fake_and_swap_features() -> None:
    def api_routes(r: Any) -> None:
        async def banner(req: Request) -> Response:
            uid = int(req.query_params.get("uid", "1"))
            enabled = await feature.active("new-banner", scope=uid)
            theme = await feature.value("theme", scope=uid)
            return json_response({"enabled": enabled, "theme": theme})

        r.get("/banner", banner)

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(api=api_routes),
            features={"new-banner": False, "theme": lambda _s: "light"},
        )
    )

    try:
        original_mgr = app.features
        async with TestClient(app) as client:
            with client.features() as fake:
                assert isinstance(fake, FeatureFake)
                fake.activate("new-banner", scope=7)
                fake.set_value("theme", "dark", scope=7)
                fake.deactivate("new-banner", scope=8)

                resp = await client.get("/api/banner?uid=7")
                assert resp.status_code == 200
                assert resp.json() == {"enabled": True, "theme": "dark"}

                fake.assert_checked("new-banner", scope=7, times=1)
                fake.assert_checked("theme", scope=7, times=1)
                fake.assert_not_checked("new-banner", scope=8)
                fake.assert_active("new-banner", scope=7)
                fake.assert_inactive("new-banner", scope=8)

                with pytest.raises(AssertionError):
                    fake.assert_inactive("new-banner", scope=7)
                with pytest.raises(AssertionError):
                    fake.assert_checked("new-banner", scope=99)

            # Original FeatureManager restored cleanly after context exits
            assert app.features is original_mgr
            assert await app.features.active("new-banner", scope=7) is False

        # Direct swap_features() works as well
        custom = FeatureManager(definitions={"new-banner": True})
        prev = app.swap_features(custom)
        assert prev is original_mgr
        assert app.features is custom
        assert await app.features.active("new-banner") is True
        app.swap_features(prev)
    finally:
        await app.close()


def test_karu_exports_feature_module() -> None:
    assert hasattr(karu, "feature")
    assert karu.feature is feature
