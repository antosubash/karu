"""Pytest entry point for Relay tests.

Helpers live in ``relay_testkit`` (a uniquely named module) so test files can import them
without colliding with other apps' ``conftest`` modules in a combined pytest run.
"""

from relay_testkit import ws_clients

__all__ = ["ws_clients"]
