"""Comprehensive tests for karu.feature scoped feature flags."""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console as RichConsole
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import karu
from karu import App, Options, Registrar, Routes, ScopeError, StartupError, feature, orm
from karu.config.env import read_testing_env
from karu.console import Console
from karu.feature import (
    GLOBAL_SCOPE_KEY,
    DatabaseFeatureStore,
    FeatureManager,
    MemoryFeatureStore,
    RequireFeature,
    features_migration,
    serialize_scope,
)
from karu.testing import CommandTester, FeatureFake, TestClient, two_apps
from karu.testing.contracts import contract_feature_store
from karu.web import Request, Response, json_response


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


@pytest.mark.integration
async def test_database_feature_store_contract_postgres(pg_schema_url: str) -> None:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": pg_schema_url}),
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

        async def get_many(self, pairs: Any) -> dict[tuple[str, str], Any]:
            self.get_count += 1
            return await super().get_many(pairs)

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
            assert store.get_count == 2  # before the resolver ran, and after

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

            # Direct swap_features() works as well (while app is open, before lifespan shutdown)
            custom = FeatureManager(definitions={"new-banner": True})
            prev = app.swap_features(custom)
            assert prev is original_mgr
            assert app.features is custom
            assert await app.features.active("new-banner") is True
            app.swap_features(prev)
    finally:
        await app.close()


async def test_for_everyone_changes_only_stored_scopes() -> None:
    mgr = FeatureManager(definitions={"checkout": lambda who: who == "alice", "other": True})
    for who in ("alice", "bob"):
        await mgr.active("checkout", scope=who)
    await mgr.active("other", scope="bob")
    everyone = mgr.for_everyone()

    assert await everyone.activate("checkout") == 2
    assert await mgr.active("checkout", scope="bob") is True
    assert await mgr.active("checkout", scope="carol") is False  # never checked: resolver runs

    assert await everyone.activate("checkout", {"color": "blue"}) == 3
    assert await mgr.value("checkout", scope="carol") == {"color": "blue"}

    assert await everyone.deactivate("checkout") == 3
    assert await mgr.inactive("checkout", scope="alice") is True

    assert await everyone.forget("checkout") == 3
    assert await mgr.active("checkout", scope="alice") is True
    assert await mgr.active("checkout", scope="bob") is False
    assert await everyone.deactivate("never-stored") == 0
    assert await mgr.active("other", scope="bob") is True


async def test_for_everyone_refreshes_values_remembered_in_the_same_unit() -> None:
    app = App(Options(env=read_testing_env(), features={"beta": False}))
    try:
        async with app.scope():
            assert await feature.active("beta", scope="bob") is False
            assert await feature.for_everyone().activate("beta") == 1
            assert await feature.active("beta", scope="bob") is True
        async with TestClient(app) as client, app.scope():
            with client.features() as fake:
                fake.define("beta", False).deactivate("beta", scope="bob")
                fake.activate_for_everyone("beta")
                fake.assert_active("beta", scope="bob")
                await feature.for_everyone().deactivate("beta")
                fake.assert_inactive("beta", scope="bob")
    finally:
        await app.close()


def test_karu_exports_feature_module() -> None:
    assert hasattr(karu, "feature")
    assert karu.feature is feature


# ---------------------------------------------------------------------------
# 8. Review regression & boundary tests
# ---------------------------------------------------------------------------


async def test_sequential_feature_fakes_in_same_unit_scope_do_not_leak_memo() -> None:
    import gc

    app = App(Options(env=read_testing_env(), features={"beta": False}))
    try:
        async with TestClient(app) as client, app.scope():
            with client.features() as fake1:
                fake1.activate("beta")
                assert await feature.active("beta") is True
            del fake1
            gc.collect()

            with client.features() as fake2:
                assert await feature.active("beta") is False
                fake2.assert_checked("beta", times=1)
    finally:
        await app.close()


async def test_db_transaction_and_savepoint_rollback_invalidates_feature_memo(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "tx_features.db"
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(features_migration(),),
            features={"beta": False, "gamma": True},
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            store = DatabaseFeatureStore(app.db)
            mgr = FeatureManager(store=store, definitions={"beta": False, "gamma": True})
            app.swap_features(mgr)

            # Seed baseline state
            await feature.activate("gamma", value="v1")
            assert await feature.value("gamma") == "v1"

            # Root transaction rollback: activate + forget must revert memo
            with pytest.raises(RuntimeError, match="boom"):
                async with app.db.transaction():
                    await feature.activate("beta")
                    await feature.forget("gamma")
                    assert await feature.active("beta") is True
                    raise RuntimeError("boom")

            assert await feature.active("beta") is False
            assert await feature.value("gamma") == "v1"

            # for_everyone() inside a rolled-back transaction must not be remembered either
            with pytest.raises(RuntimeError, match="everyone"):
                async with app.db.transaction():
                    await feature.for_everyone().activate("gamma", "v2")
                    assert await feature.value("gamma") == "v2"
                    raise RuntimeError("everyone")
            assert await feature.value("gamma") == "v1"

            # Nested savepoint rollback inside an outer transaction
            async with app.db.transaction():
                await feature.activate("beta", value="outer")
                with pytest.raises(RuntimeError, match="inner"):
                    async with app.db.transaction():
                        await feature.activate("beta", value="inner")
                        assert await feature.value("beta") == "inner"
                        raise RuntimeError("inner")
                assert await feature.value("beta") == "outer"
    finally:
        await app.close()


def test_serialize_scope_edge_cases_and_unsaved_model() -> None:
    from uuid import UUID

    class _Base(orm.Model, DeclarativeBase):
        pass

    class _ScopeItem(_Base):
        __tablename__ = "feature_scope_items"

        id: Mapped[int | None] = mapped_column(primary_key=True, default=None)
        name: Mapped[str] = mapped_column(default="")

    class _UuidId:
        def __init__(self, uid: UUID) -> None:
            self.id = uid

    class _UuidRouteKey:
        def __init__(self, uid: UUID) -> None:
            self._uid = uid

        def route_key(self) -> UUID:
            return self._uid

    class _BadRouteKeyable:
        def __init__(self, val: Any) -> None:
            self._val = val

        def route_key(self) -> Any:
            return self._val

        def route_key_name(self) -> str:
            return "id"

    class _EmptyId:
        id = ""

    class _NonStrFeatureScope:
        def feature_scope_id(self) -> Any:
            return 123

    uid = UUID("12345678-1234-5678-1234-567812345678")
    assert serialize_scope(_UuidId(uid)).endswith(f":{uid}")
    assert serialize_scope(_UuidRouteKey(uid)).endswith(f":{uid}")

    # Unsaved model (PK is None) raises TypeError (wrapping ValueError)
    with pytest.raises(TypeError):
        serialize_scope(_ScopeItem(id=None, name="unsaved"))

    # RouteKeyable returning object(), "", None, or bool -> TypeError
    for bad in (object(), "", None, True, {"k": "v"}):
        with pytest.raises(TypeError):
            serialize_scope(_BadRouteKeyable(bad))

    with pytest.raises(TypeError):
        serialize_scope(_EmptyId())

    with pytest.raises(TypeError):
        serialize_scope(_NonStrFeatureScope())


async def test_purge_and_batch_reads_reject_bare_string_or_bytes(tmp_path: Path) -> None:
    mem = MemoryFeatureStore()
    mgr = FeatureManager(store=mem, definitions={"beta": True})
    for bad in ("beta", b"beta"):
        bad_arg: Any = bad
        with pytest.raises(TypeError, match="iterable"):
            await mem.purge(bad_arg)
        with pytest.raises(TypeError, match="iterable"):
            await mgr.purge(bad_arg)
        with pytest.raises(TypeError, match="iterable"):
            await mgr.values(bad_arg)
        with pytest.raises(TypeError, match="iterable"):
            await mgr.all_active(bad_arg)
        with pytest.raises(TypeError, match="iterable"):
            await mgr.some_active(bad_arg)

    db_path = tmp_path / "purge_str.db"
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(features_migration(),),
        )
    )
    try:
        async with app.scope():
            await app.migrator().run()
            db_store = DatabaseFeatureStore(app.db)
            with pytest.raises(TypeError, match="iterable"):
                await db_store.purge("beta")
    finally:
        await app.close()


async def test_memo_and_recorded_checks_clone_mutable_variant_values() -> None:
    shared_payload = {"plan": "pro", "limits": [1, 2]}

    class _SharedRefStore(MemoryFeatureStore):
        async def get_many(self, pairs: Any) -> dict[tuple[str, str], Any]:
            shared = {pair: shared_payload for pair in pairs if pair[0] == "stored"}
            return await super().get_many(pairs) | shared

    app = App(
        Options(
            env=read_testing_env(),
            feature_store=_SharedRefStore(),
            features={"config": lambda _s: {"plan": "pro", "limits": [1, 2]}},
        )
    )
    try:
        async with app.scope():
            # Resolver path
            first = await feature.value("config")
            first["plan"] = "mutated"
            first["limits"].append(99)
            second = await feature.value("config")
            assert second == {"plan": "pro", "limits": [1, 2]}

            # Store-hit path: mutating returned dict must not mutate store's shared reference
            hit = await feature.value("stored")
            hit["limits"].append(42)
            assert shared_payload == {"plan": "pro", "limits": [1, 2]}

        # FeatureFake.checked must also be isolated from caller mutation
        async with TestClient(app) as client, app.scope():
            with client.features() as fake:
                fake.activate("cfg", value={"k": [1]})
                got = await feature.value("cfg")
                got["k"].append(2)
                assert fake.checked[-1][2] == {"k": [1]}
                assert await feature.value("cfg") == {"k": [1]}
    finally:
        await app.close()


async def test_name_normalization_validation_and_undefined_memo() -> None:
    class _CountingStore(MemoryFeatureStore):
        def __init__(self) -> None:
            super().__init__()
            self.gets = 0

        async def get_many(self, pairs: Any) -> dict[tuple[str, str], Any]:
            self.gets += 1
            return await super().get_many(pairs)

    store = _CountingStore()
    app = App(Options(env=read_testing_env(), feature_store=store, features={" beta ": True}))
    try:
        async with app.scope():
            # Whitespace-padded names normalize consistently
            assert await feature.active("beta") is True
            assert await feature.active(" beta ") is True

            # Undefined flag is memoized per UnitScope (only 1 read)
            gets_before = store.gets
            assert await feature.active("unknown-flag") is False
            assert await feature.active("unknown-flag") is False
            assert store.gets == gets_before + 1

            # Runtime define() invalidates stale memo for that name
            app.features.define("unknown-flag", True)
            assert await feature.active("unknown-flag") is True

            # overwrite=False rejects duplicate; overwrite=True replaces
            with pytest.raises(ValueError, match="Duplicate"):
                app.features.define("unknown-flag", False, overwrite=False)
            app.features.define("unknown-flag", False, overwrite=True)
            await feature.forget("unknown-flag")
            assert await feature.active("unknown-flag") is False

            # Blank / invalid names fail loudly
            for bad_name in ("", "   "):
                with pytest.raises(ValueError):
                    await feature.active(bad_name)
                with pytest.raises(ValueError):
                    await feature.activate(bad_name)
                with pytest.raises(ValueError):
                    await feature.forget(bad_name)
                with pytest.raises(ValueError):
                    await feature.purge([bad_name])

            bad_resolver: Any = 123
            with pytest.raises(TypeError):
                app.features.define("bad-resolver", bad_resolver)

            # flush_cache() forces re-read from store
            await store.set("beta", "__global__", False)
            assert await feature.active("beta") is True  # still memoized
            feature.flush_cache()
            assert await feature.active("beta") is False

            # when() with when_inactive=None returns None when inactive
            assert await feature.when("beta", lambda: "yes") is None
    finally:
        await app.close()


async def test_feature_fake_and_command_additional_surface() -> None:
    from karu.feature.commands import FeaturePurgeCommand
    from karu.testing import fake_features

    # FeaturePurgeCommand without an app ends with exit code 1
    out = io.StringIO()
    console = Console(defaults=(FeaturePurgeCommand(),), console=RichConsole(file=out, width=100))
    assert await console.arun(["feature:purge"]) == 1
    assert "requires an application instance" in out.getvalue()

    async def _async_flag(_scope: Any) -> bool:
        return True

    app = App(Options(env=read_testing_env(), features={"async-flag": _async_flag}))
    try:
        async with TestClient(app) as client:
            async with client.fake_features() as fake:
                with pytest.raises(AssertionError, match="async resolver"):
                    fake.assert_active("async-flag")
                fake.define("dynamic", lambda _s: True)
                fake.assert_active("dynamic")
                fake.activate("dynamic", value=False)
                fake.assert_inactive("dynamic")
                fake.forget("dynamic")
                fake.assert_active("dynamic")

            with fake_features(app) as app_fake:
                app_fake.activate("async-flag")
                app_fake.assert_active("async-flag")
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# Regressions
# ---------------------------------------------------------------------------


async def test_a_running_check_does_not_undo_activate() -> None:
    manager = FeatureManager()
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(_scope: Any) -> bool:
        started.set()
        await release.wait()
        return False

    manager.define("k", slow)
    check = asyncio.create_task(manager.active("k"))
    await started.wait()
    await manager.activate("k")
    release.set()
    assert await check is True
    assert await manager.active("k") is True


async def test_concurrent_first_checks_agree() -> None:
    answers = iter([True, False, True, False])

    async def draw(_scope: Any) -> bool:
        await asyncio.sleep(0)
        return next(answers)

    manager = FeatureManager(definitions={"rollout": draw})
    assert len(set(await asyncio.gather(*(manager.value("rollout") for _ in range(4))))) == 1


async def test_first_check_returns_the_stored_form() -> None:
    manager = FeatureManager(definitions={"limits": lambda _scope: (1, 2)})
    assert [await manager.value("limits") for _ in range(2)] == [[1, 2], [1, 2]]


async def test_fake_returns_the_stored_form_too() -> None:
    class Tier(Enum):
        FREE = 0

    async with TestClient(App(Options())) as client:
        with client.features() as fake:
            fake.activate("limits", value=(1, 2))
            assert await client.app.features.value("limits") == [1, 2]
            fake.define("tier", lambda _scope: Tier.FREE)
            fake.assert_inactive("tier")
            assert await client.app.features.active("tier") is False
            fake.activate_for_everyone("limits", {1: "a"})
            assert await client.app.features.value("limits") == {"1": "a"}


async def test_entering_a_fake_twice_restores_the_real_manager() -> None:
    app = App(Options())
    real = app.features
    fake = FeatureFake(app)
    with fake, fake:
        assert app.features is fake.manager
    assert app.features is real
    await app.close()


async def test_optional_callback_parameters_keep_their_defaults() -> None:
    manager = FeatureManager(definitions={"on": True})

    def show(page: int = 1) -> int:
        return page

    assert await manager.when("on", show) == 1
    assert await manager.when("on", lambda value: value) is True


async def test_on_inactive_keeps_its_own_optional_parameter() -> None:
    def deny(request: Request, status: int = 403) -> Response:
        return json_response({}, status=status)

    def routes(r: Any) -> None:
        r.get("/x", lambda request: json_response({})).middleware(
            RequireFeature("beta", on_inactive=deny)
        )

    async with TestClient(App(Options(routes=Routes(web=routes)))) as client:
        assert (await client.get("/x")).status_code == 403


async def test_concurrent_first_checks_inside_refresh_database() -> None:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:"}),
            migrations=(features_migration(),),
            features={"k": True},
        )
    )
    app.swap_features(FeatureManager(DatabaseFeatureStore(app), {"k": True}))

    async def check() -> bool:
        async with app.scope():
            return await app.features.active("k", scope="new")

    async with TestClient(app) as client, client.refresh_database():
        assert await asyncio.gather(*(check() for _ in range(5))) == [True] * 5


@pytest.mark.integration
async def test_long_scopes_fit_the_database_column(pg_schema_url: str) -> None:
    app = App(
        Options(env=read_testing_env({"DB_URL": pg_schema_url}), migrations=(features_migration(),))
    )
    try:
        async with app.scope():
            await app.migrator().run()
            store = DatabaseFeatureStore(app)
            await store.set("f", "s" * 300 + "1", True)
            assert await store.get("f", "s" * 300 + "1") == (True, True)
            assert await store.get("f", "s" * 300 + "2") == (False, None)
    finally:
        await app.close()


async def test_feature_override_and_reset_commands(tmp_path: Path) -> None:
    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": f"sqlite+aiosqlite:///{tmp_path}/flags.db",
                    "FEATURE_STORE": "database",
                }
            ),
            features={"checkout": True},
            migrations=(feature.features_migration(),),
        )
    )
    try:
        await app.migrator().run()
        tester = CommandTester(app)

        off = await tester.run("feature:override", "checkout", "off")
        assert off.exit_code == 0, off.output
        async with app.scope():
            assert await feature.active("checkout") is False

        reset = await tester.run("feature:reset", "checkout")
        assert reset.exit_code == 0, reset.output
        async with app.scope():
            assert await feature.active("checkout") is True

        for command in (("feature:override", "nope", "off"), ("feature:reset", "nope")):
            unknown = await tester.run(*command)
            assert unknown.exit_code == 1
            assert "defines no such feature flag" in unknown.output
    finally:
        await app.close()


@pytest.mark.parametrize("command", [("feature:override", "a", "on"), ("feature:reset", "a")])
async def test_commands_refuse_flags_kept_in_memory(command: tuple[str, ...]) -> None:
    app = App(Options(env=read_testing_env(), features={"a": False}))
    try:
        result = await CommandTester(app).run(*command)
        assert result.exit_code == 1
        assert "FEATURE_STORE=database" in result.output
        assert await app.features.overrides() == {}
    finally:
        await app.close()
