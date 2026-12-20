"""Pytest entry point for Render Farm tests.

Helpers live in ``renderfarm_testkit`` (a uniquely named module) so test files can import
them without colliding with other apps' ``conftest`` modules in a combined pytest run.
"""

from renderfarm_testkit import client

__all__ = ["client"]
