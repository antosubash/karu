"""What ``make:test`` writes for a route that needs a sign-in."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from karu.auth import Authenticate, RequireTokenScopes, RequireVerifiedEmail, api_token
from karu.auth.via import ViaGuard
from karu.i18n import SetLocale
from karu.inertia import InertiaMiddleware
from karu.pwa import OncePerSubmission
from karu.rate import Throttle
from karu.scaffold import _stubs
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

__all__ = ["guarded_test", "sign_in_of"]


# Middleware of Karu that lets a plain GET through.
_OPEN = (
    EncryptCookies,
    InertiaMiddleware,
    OncePerSubmission,
    RequireTokenScopes,  # the token of the test has every scope
    SetLocale,
    StartSession,
    Throttle,
    ValidateCSRFToken,
)


def sign_in_of(middleware: Iterable[object]) -> str | None:
    """What the middleware of a route asks of a GET.

    ``None``: nothing. ``"token"`` or ``"user"``: a sign-in that a test can make. ``"other"``:
    another sign-in. ``"unknown"``: middleware that may refuse the request.
    """
    found: str | None = None
    verified = False
    for item in middleware:
        if isinstance(item, ViaGuard):
            if not item.is_optional:
                found = "token" if item.uses(api_token) else "other"
        elif isinstance(item, RequireVerifiedEmail):
            verified = True
            found = found or "user"
        elif isinstance(item, Authenticate):
            found = found or "user"
        elif not isinstance(item, _OPEN) and type(item).__name__ != "ShareInertiaProps":
            return "unknown"
    # A token of no user has no address to verify.
    return "other" if verified and found == "token" else found


def guarded_test(name: str, snake: str, path: str, guard: str, *, root: Path | None) -> str:
    """A test that a guest is refused, and that who may sign in gets the page.

    ``root`` is the app's folder when its tests share the ``client`` fixture, else ``None``. Only
    that fixture points at a test database, so only there may a test create a user.
    """
    refused = f'(await client.get("{path}")).assert_unauthorized()'
    allowed = f'(await client.get("{path}")).assert_ok()'
    imports = ["from karu.testing import TestClient"]
    lines = [refused]
    local = ""
    factory = None if root is None else root / "app/database/factories/user_factory.py"
    if guard == "token":
        imports.insert(0, "from karu.auth import ApiToken")
        signed_in = ['with client.acting_as(ApiToken("test", "test", ("*",))):', f"    {allowed}"]
        if root is not None:  # the page may read the database
            signed_in = ["async with client.refresh_database():"] + [f"    {x}" for x in signed_in]
        lines += signed_in
    elif guard == "user" and factory is not None and factory.is_file():
        local = "from app.database.factories.user_factory import UserFactory\n"
        lines += [
            "async with client.refresh_database():",
            "    user = await UserFactory().create()",
            "    with client.acting_as(user):",
            f"        {allowed}",
        ]
    else:
        lines.insert(0, "# Sign in with client.acting_as(user) to test what the page shows.")
    body = "".join(f"    {line}\n" for line in lines)
    argument = "client: TestClient"
    if root is None:
        local = "from app.bootstrap import create_options\n"
        argument = ""
        body = "    async with TestClient(create_options()) as client:\n" + "".join(
            f"    {line}\n" for line in body.splitlines()
        )
    block = "\n".join(imports) + "\n" + (f"\n{local}" if local else "")
    return _stubs.TEST_GUARDED.format(
        name=name, snake=snake, imports=block, argument=argument, body=body
    )
