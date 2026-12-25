"""First-run setup wizard for creating or claiming the panel's first admin."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from karu.auth import ModelUsers, Users
from karu.dates import now
from karu.db import (
    CheckViolationError,
    DBError,
    ForeignKeyViolationError,
    NotNullViolationError,
    UniqueViolationError,
)
from karu.db.errors import is_unusable_value
from karu.i18n import gettext as _
from karu.view import view
from karu.web import (
    ExpiredSignatureError,
    ForbiddenError,
    InvalidSignatureError,
    NotFoundError,
    Request,
    Response,
    TooManyAttemptsError,
    redirect,
)

from karu_admin.handlers.sessions import can_stay
from karu_admin.setup import (
    PASSWORD_RULE,
    SETUP_LINK_LIFETIME,
    AccountCreationError,
    SetupClosedError,
    UnsupportedUserModelError,
    UserFields,
    complete_setup_existing_user,
    complete_setup_new_user,
    field_label,
    is_valid_email,
    required_user_fields,
    setup_state,
)
from karu_admin.urls import address

_SETUP_SESSION_KEY = "_admin_setup_until"
_MAX_EMAIL_LENGTH = 255
_MAX_LOGIN_PASSWORD_LENGTH = 1024


@dataclass(frozen=True, slots=True)
class _FieldSpec:
    name: str
    input_name: str
    label: str


async def create(request: Request) -> Response:
    """Show the setup readiness checklist, lock notice, or first-admin form."""
    state, ready = await setup_state(request.app)
    if state == "closed":
        raise NotFoundError()
    if state == "not_ready":
        return view("admin::setup/not_ready", {"ready": ready})

    if "signature" in request.query_params or "expires" in request.query_params:
        if not _grant_from_signature(request):
            _clear_grant(request)
            return view("admin::setup/locked", {"invalid_link": True}, status=403)
        return redirect(address("setup"), status=303)
    if not _has_grant(request):
        return view("admin::setup/locked", {"invalid_link": False})

    asked = "existing" if request.query_params.get("mode") == "existing" else "create"
    return _render_form(request, mode=asked)


async def store(request: Request) -> Response:
    """Create or claim the first admin account, close setup, and sign them in."""
    state, _ready = await setup_state(request.app)
    if state == "closed":
        raise NotFoundError()
    if state == "not_ready" or not _has_grant(request):
        raise ForbiddenError()

    sent = await _sent(request)
    users = request.app.users
    if users is None:
        raise ForbiddenError()

    fields, _reason = _inspect_user_fields(users)
    mode = sent.get("mode", "create")
    if mode != "existing" and fields is not None and isinstance(users, ModelUsers):
        return await _store_new_account(request, users, fields, sent)
    return await _store_existing_account(request, users, sent)


async def _store_new_account(
    request: Request,
    users: ModelUsers[Any],
    fields: UserFields,
    sent: Mapping[str, str],
) -> Response:
    email = sent.get("email", "").strip()
    password = sent.get("password", "")
    confirmation = sent.get("password_confirmation", "")
    remember = bool(sent.get("remember")) and can_stay(request)

    values: dict[str, Any] = {}
    shown: dict[str, Any] = {"email": email, "remember": remember}
    problems: dict[str, str] = {}

    for name in fields.texts:
        key = f"field_{name}"
        raw = sent.get(key, "").strip()
        shown[key] = raw
        if not raw:
            problems[key] = _("{field} is required.", field=field_label(name))
        else:
            values[name] = raw

    for name in fields.flags:
        key = f"field_{name}"
        checked = bool(sent.get(key))
        shown[key] = checked
        values[name] = checked

    if not email:
        problems["email"] = _("Email address is required.")
    elif len(email) > _MAX_EMAIL_LENGTH or not is_valid_email(email):
        problems["email"] = _("Enter a valid email address.")

    if password_errors := PASSWORD_RULE.validate(password):
        problems["password"] = " ".join(password_errors)
    elif confirmation != password:
        problems["password_confirmation"] = _("The passwords are not the same.")

    if problems:
        return _render_form(request, mode="create", values=shown, problems=problems, status=422)

    existing = await users.find_by_email(email)
    if existing is not None:
        notice = _(
            "{email} already has an account. Sign in with its password to become the first admin.",
            email=email,
        )
        return _render_form(
            request,
            mode="existing",
            values={"email": email, "remember": remember},
            notice=notice,
            status=422,
        )

    # Hash before opening the database transaction so hashing never holds a write lock.
    try:
        password_hash = await request.app.hasher.make(password)
    except ValueError as exc:
        problems["password"] = str(exc)
        return _render_form(request, mode="create", values=shown, problems=problems, status=422)

    try:
        account = await complete_setup_new_user(users, email, password_hash, values)
    except SetupClosedError as exc:
        _clear_grant(request)
        raise NotFoundError() from exc
    except UniqueViolationError:
        problems[""] = _("Another account already has one of these values.")
        return _render_form(request, mode="create", values=shown, problems=problems, status=422)
    except (AccountCreationError, ValueError) as exc:
        problems[""] = _("The app refused this: {reason}", reason=str(exc))
        return _render_form(request, mode="create", values=shown, problems=problems, status=422)
    except DBError as exc:
        if not _is_value_refusal(exc):
            raise
        problems[""] = _("The database refused these values.")
        return _render_form(request, mode="create", values=shown, problems=problems, status=422)

    _clear_grant(request)
    await request.app.session_guard.login(request, account, remember=remember)
    return _finish(request)


async def _store_existing_account(
    request: Request,
    users: Users[Any],
    sent: Mapping[str, str],
) -> Response:
    email = sent.get("email", "").strip()
    password = sent.get("password", "")
    remember = bool(sent.get("remember")) and can_stay(request)
    shown: dict[str, Any] = {"email": email, "remember": remember}

    if (
        not email
        or len(email) > _MAX_EMAIL_LENGTH
        or not password
        or len(password) > _MAX_LOGIN_PASSWORD_LENGTH
    ):
        problems = {"email": _("These credentials don't match an account.")}
        return _render_form(request, mode="existing", values=shown, problems=problems, status=422)

    try:
        found = await request.app.session_guard.attempt_throttled(
            request, email, password, remember=remember
        )
    except TooManyAttemptsError as exc:
        problems = {"email": _("Too many attempts. Try again later.")}
        response = _render_form(
            request, mode="existing", values=shown, problems=problems, status=429
        )
        if exc.retry_after is not None:
            response = response.with_header("Retry-After", str(exc.retry_after))
        return response

    if found is None:
        problems = {"email": _("These credentials don't match an account.")}
        return _render_form(request, mode="existing", values=shown, problems=problems, status=422)

    try:
        await complete_setup_existing_user(users, found, email)
    except SetupClosedError as exc:
        _clear_grant(request)
        await request.app.session_guard.logout_current_device(request)
        raise NotFoundError() from exc

    _clear_grant(request)
    return _finish(request)


def _is_value_refusal(exc: DBError) -> bool:
    """Return whether ``exc`` is a constraint/type refusal rather than a database outage."""
    refused_by_type = isinstance(exc.__cause__, ValueError | TypeError | LookupError)
    return (
        isinstance(exc, CheckViolationError | ForeignKeyViolationError | NotNullViolationError)
        or refused_by_type
        or is_unusable_value(exc)
    )


def _finish(request: Request) -> Response:
    if request.session is not None:
        request.session.flash(
            "admin_status",
            _("Setup is complete. You are signed in as the first admin."),
        )
    return redirect(address("dashboard"), status=303)


def _render_form(
    request: Request,
    *,
    mode: str,
    values: Mapping[str, Any] | None = None,
    problems: Mapping[str, str] | None = None,
    notice: str = "",
    status: int = 200,
) -> Response:
    users = request.app.users
    fields, reason = _inspect_user_fields(users) if users is not None else (None, "")
    can_create = fields is not None
    effective_mode = "existing" if not can_create or mode == "existing" else "create"
    text_fields = (
        [_FieldSpec(n, f"field_{n}", field_label(n)) for n in fields.texts]
        if fields is not None
        else []
    )
    flag_fields = (
        [_FieldSpec(n, f"field_{n}", field_label(n)) for n in fields.flags]
        if fields is not None
        else []
    )
    return view(
        "admin::setup/create",
        {
            "mode": effective_mode,
            "can_create": can_create,
            "cannot_create_reason": reason,
            "text_fields": text_fields,
            "flag_fields": flag_fields,
            "values": dict(values) if values else {},
            "problems": dict(problems) if problems else {},
            "notice": notice,
            "can_stay": can_stay(request),
        },
        status=status,
    )


def _inspect_user_fields(users: Users[Any]) -> tuple[UserFields | None, str]:
    try:
        return required_user_fields(users), ""
    except UnsupportedUserModelError as exc:
        if exc.missing_fields:
            reason = _(
                "A new {model} also needs {fields}, which this form can't ask for. "
                "Create the account in the app first, then sign in below.",
                model=exc.model_name,
                fields=", ".join(exc.missing_fields),
            )
        elif exc.model_name:
            reason = _(
                "Create the {model} in the app first, then sign in below.",
                model=exc.model_name,
            )
        else:
            reason = _("Create the account in the app first, then sign in below.")
        return None, reason


def _grant_from_signature(request: Request) -> bool:
    raw_expires = request.query_params.get("expires")
    if not raw_expires:
        return False
    try:
        expires_at = int(raw_expires)
    except ValueError:
        return False
    try:
        request.app.urls.verify_request(request)
    except (InvalidSignatureError, ExpiredSignatureError):
        return False
    cap = int((now() + SETUP_LINK_LIFETIME).timestamp())
    if request.session is not None:
        # Rotate and destroy any pre-existing session ID on privilege elevation (anti-fixation).
        request.session.regenerate(destroy_old=True)
        request.session.put(_SETUP_SESSION_KEY, min(expires_at, cap))
    return True


def _has_grant(request: Request) -> bool:
    until = request.session.get(_SETUP_SESSION_KEY) if request.session is not None else None
    return isinstance(until, int) and until > int(now().timestamp())


def _clear_grant(request: Request) -> None:
    if request.session is not None:
        request.session.forget(_SETUP_SESSION_KEY)


async def _sent(request: Request) -> dict[str, str]:
    form = await request.form()
    return {name: text if isinstance(text := form[name], str) else "" for name in form}
