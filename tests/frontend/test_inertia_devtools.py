"""Direct behavioral tests for ``karu.inertia.devtools.DevToolsRecorder``."""

from __future__ import annotations

from karu.inertia.devtools import DevToolsRecorder


def test_devtools_disabled_outside_local_env() -> None:
    for env in ("production", "staging", "testing"):
        rec = DevToolsRecorder(app_env=env)
        assert rec.is_enabled() is False
        assert rec.is_host_allowed("localhost") is False
        assert rec.is_host_allowed("127.0.0.1:8000") is False
        rec.record(
            host="localhost",
            method="GET",
            url="/",
            component="Home",
            status=200,
            is_xhr=False,
            props_keys=("user",),
        )
        assert rec.entries() == ()


def test_devtools_loopback_and_ipv6_host_stripping() -> None:
    rec = DevToolsRecorder(app_env="local")
    assert rec.is_enabled() is True
    assert rec.is_host_allowed("localhost") is True
    assert rec.is_host_allowed("localhost:8000") is True
    assert rec.is_host_allowed("127.0.0.1:3000") is True
    assert rec.is_host_allowed("::1") is True
    assert rec.is_host_allowed("[::1]:8000") is True
    assert rec.is_host_allowed("   ") is False
    assert rec.is_host_allowed("example.com") is False
    assert rec.is_host_allowed("evil.localhost.example.com") is False


def test_devtools_custom_allowed_hosts_and_wildcards() -> None:
    rec = DevToolsRecorder(app_env="local", allowed_hosts=("*.dev.local", "preview.internal"))
    assert rec.is_host_allowed("app.dev.local:8443") is True
    assert rec.is_host_allowed("preview.internal") is True
    assert rec.is_host_allowed("localhost") is False


def test_devtools_record_ssr_ring_buffer_and_clear() -> None:
    rec = DevToolsRecorder(app_env="local", max_entries=2)
    for idx in range(3):
        rec.record(
            host="[::1]:8000",
            method="GET",
            url=f"/page/{idx}",
            component=f"Page{idx}",
            status=200,
            is_xhr=(idx == 2),
            props_keys=("a", "b"),
            ssr_used=(idx == 1),
        )

    entries = rec.entries()
    assert len(entries) == 2
    assert [e.component for e in entries] == ["Page1", "Page2"]
    assert entries[0].ssr_used is True
    assert entries[1].ssr_used is False
    assert entries[1].is_xhr is True
    assert entries[0].props_keys == ("a", "b")

    rec.clear()
    assert rec.entries() == ()
