"""Sign-up, login, email verification and password reset, called by app/routes/web.py."""

from __future__ import annotations

from karu.auth import Authenticate, RedirectIfAuthenticated
from karu.rate import Throttle
from karu.routing import Router

from app.handlers import email_verifications, password_resets, registrations, sessions


def register(router: Router) -> None:
    """Register the routes that take a visitor from guest to verified user."""
    router.middleware(RedirectIfAuthenticated(redirect_to="/dashboard")).group(_guest_routes)
    router.middleware(Authenticate()).group(_member_routes)


def _guest_routes(router: Router) -> None:
    router.get("/register", registrations.create).name("register")
    router.post("/register", registrations.store).middleware(Throttle(5, 60, prefix="register"))
    router.get("/login", sessions.create).name("login")
    router.post("/login", sessions.store).middleware(Throttle(20, 60, prefix="login"))
    router.get("/forgot-password", password_resets.create).name("password.request")
    router.post("/forgot-password", password_resets.store).middleware(
        Throttle(5, 60, prefix="forgot-password")
    )
    # Its token is in the query string, which the request log leaves out. Keep it out of the path.
    router.get("/reset-password", password_resets.edit).name("password.reset")
    router.post("/reset-password", password_resets.update).name("password.update").middleware(
        Throttle(5, 60, prefix="reset-password")
    )


def _member_routes(router: Router) -> None:
    router.delete("/logout", sessions.destroy).name("logout")
    router.get("/verify-email", email_verifications.create).name("verification.notice")
    router.post("/verify-email", email_verifications.store).middleware(
        Throttle(3, 60, prefix="verify-email")
    )
    router.get("/verify-email/{id}/{hash}", email_verifications.show).name("verification.verify")
