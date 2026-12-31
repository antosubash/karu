"""Core Session object, strict session ID validation, and SessionTooLargeError."""

from __future__ import annotations

import copy
import re
import secrets
from collections.abc import Iterator, Mapping
from typing import Any

from karu._internal.errors import CSRFTokenMismatchError, KaruError
from karu._internal.scope import current_unit

__all__ = [
    "HISTORY_OWNER_KEY",
    "SESSION_ACT_AS_SCOPE_KEY",
    "SESSION_ACT_AS_TYPE_SCOPE_KEY",
    "SESSION_PASSWORD_CONFIRMED_SCOPE_KEY",
    "SESSION_SCOPE_KEY",
    "SESSION_SNAPSHOT_SCOPE_KEY",
    "CSRFTokenMismatchError",
    "Session",
    "SessionTooLargeError",
    "current_session",
    "generate_session_id",
    "is_valid_session_id",
    "user_index_key",
]

HISTORY_OWNER_KEY = "_inertia_history"
"""Session key for whose pages the browser's history has. Inertia clears it when this is gone."""
SESSION_SCOPE_KEY = "karu.session"
SESSION_SNAPSHOT_SCOPE_KEY = "_karu_session_snapshot"
SESSION_ACT_AS_SCOPE_KEY = "karu.testing.acting_as"
SESSION_ACT_AS_TYPE_SCOPE_KEY = "karu.testing.acting_as_type"
SESSION_PASSWORD_CONFIRMED_SCOPE_KEY = "karu.testing.password_confirmed"  # noqa: S105
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_FLASH_KEY = "_flash"
_TOKEN_KEY = "_token"  # noqa: S105
_ERRORS_KEY = "_errors"
_OLD_INPUT_KEY = "_old_input"
_PREVIOUS_URL_KEY = "_previous_url"
_USER_ID_KEY = "_user_id"


class SessionTooLargeError(KaruError):
    """Raised when a serialized encrypted session cookie exceeds the 4096-byte browser cap."""


def generate_session_id() -> str:
    """Generate a cryptographically random URL-safe session ID (256 bits of entropy)."""
    return secrets.token_urlsafe(32)


def is_valid_session_id(sid: str) -> bool:
    """Return True only for strict base64url session IDs between 32 and 128 chars."""
    return isinstance(sid, str) and _SESSION_ID_RE.fullmatch(sid) is not None


def user_index_key(user_id: str | int | None) -> str | None:
    """The form stores keep a session's user id in, so 7 and "7" name the same user."""
    return None if user_id is None or isinstance(user_id, bool) else str(user_id)


def current_session() -> Session | None:
    """Return the Session attached to the active UnitScope, if any."""
    unit = current_unit()
    if unit is None:
        return None
    sess = unit.get_extra(SESSION_SCOPE_KEY)
    return sess if isinstance(sess, Session) else None


class Session:
    """Per-request JSON-serializable session state with flash data, errors, and CSRF token.

    Values are read and changed by key as in a ``dict``: ``session["cart"] = [7]``.
    """

    __slots__ = ("_data", "_dirty", "_id", "_loaded_id", "_old_ids", "_regenerated")

    def __init__(
        self,
        session_id: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        if session_id is None or not is_valid_session_id(session_id):
            self._id = generate_session_id()
            self._dirty = True
        else:
            self._id = session_id
            self._dirty = False
        self._data: dict[str, Any] = dict(data) if data is not None else {}
        self._old_ids: list[str] = []
        self._regenerated = False
        self._loaded_id = None if self._dirty else self._id

    @property
    def id(self) -> str:
        return self._id

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    @property
    def regenerated(self) -> bool:
        return self._regenerated

    @property
    def is_stored(self) -> bool:
        """True while the session still has the id it was loaded from the store with."""
        return self._loaded_id == self._id

    @property
    def loaded_id(self) -> str | None:
        """The id of the stored session this one continues, also after ``regenerate()``."""
        return self._loaded_id

    def start_over(self) -> None:
        """Stop depending on the stored session: saved even if a logout has destroyed that one."""
        self._loaded_id = None

    @property
    def old_ids(self) -> tuple[str, ...]:
        return tuple(self._old_ids)

    @property
    def user_id(self) -> str | int | None:
        """The logged-in user's id. ``SessionGuard`` sets it; setting it alone logs nobody in."""
        uid = self._data.get(_USER_ID_KEY)
        if isinstance(uid, (str, int)) and not isinstance(uid, bool):
            return uid
        return None

    @user_id.setter
    def user_id(self, value: str | int | None) -> None:
        if value is None:
            self._data.pop(_USER_ID_KEY, None)
        else:
            self._data[_USER_ID_KEY] = value
        self._dirty = True

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.put(key, value)

    def __delitem__(self, key: str) -> None:
        del self._data[key]
        self._dirty = True

    def __contains__(self, key: object) -> bool:
        return key in self._data

    # No __len__: an empty session must stay true in `if request.session:`.
    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def value_or(self, key: str, default: Any) -> Any:
        value = self._data.get(key)
        return default if value is None else value

    def put(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._dirty = True

    def has(self, key: str) -> bool:
        return key in self._data

    def forget(self, *keys: str) -> None:
        for key in keys:
            if key in self._data:
                del self._data[key]
                self._dirty = True

    def pull(self, key: str, default: Any = None) -> Any:
        if key in self._data:
            self._dirty = True
            return self._data.pop(key)
        return default

    def flush(self) -> None:
        if self._data:
            self._data.clear()
            self._dirty = True

    def all(self) -> dict[str, Any]:
        return dict(self._data)

    def regenerate(self, *, destroy_old: bool = True) -> str:
        """Give the session a new id and CSRF token, so ones an attacker planted stop working."""
        previous = self._id
        if destroy_old and previous:
            self._old_ids.append(previous)
        self._id = generate_session_id()
        self._regenerated = True
        self.regenerate_token()
        return self._id

    def invalidate(self) -> str:
        """Drop all data and start over with a new id and CSRF token."""
        self._data.clear()
        self.start_over()
        return self.regenerate(destroy_old=True)

    def token(self) -> str:
        existing = self._data.get(_TOKEN_KEY)
        if isinstance(existing, str) and existing:
            return existing
        return self.regenerate_token()

    def regenerate_token(self) -> str:
        tok = secrets.token_urlsafe(32)
        self._data[_TOKEN_KEY] = tok
        self._dirty = True
        return tok

    def _flash_meta(self) -> dict[str, list[str]]:
        meta = self._data.get(_FLASH_KEY)
        if not isinstance(meta, dict):
            meta = {"new": [], "old": []}
            self._data[_FLASH_KEY] = meta
        new_list = meta.get("new")
        old_list = meta.get("old")
        if not isinstance(new_list, list):
            meta["new"] = []
        if not isinstance(old_list, list):
            meta["old"] = []
        return meta

    def flash(self, key: str, value: Any) -> None:
        self._data[key] = value
        meta = self._flash_meta()
        if key not in meta["new"]:
            meta["new"].append(key)
        if key in meta["old"]:
            meta["old"].remove(key)
        self._dirty = True

    def flash_now(self, key: str, value: Any) -> None:
        self._data[key] = value
        meta = self._flash_meta()
        if key in meta["new"]:
            meta["new"].remove(key)
        if key not in meta["old"]:
            meta["old"].append(key)
        self._dirty = True

    def reflash(self) -> None:
        meta = self._flash_meta()
        for key in meta["old"]:
            if key not in meta["new"]:
                meta["new"].append(key)
        if meta["old"]:
            self._dirty = True

    def keep(self, *keys: str) -> None:
        meta = self._flash_meta()
        for key in keys:
            if key not in meta["new"]:
                meta["new"].append(key)
            if key in meta["old"]:
                meta["old"].remove(key)
        if keys:
            self._dirty = True

    def flashed(self) -> dict[str, Any]:
        """Return a copy of the messages that were flashed for this request."""
        old = self._flash_meta()["old"]
        return copy.deepcopy({key: self._data[key] for key in old if key in self._data})

    def flash_only(self, messages: Mapping[str, Any]) -> None:
        """Flash ``messages`` for the next request, and drop everything else that was flashed."""
        meta = self._flash_meta()
        for key in (*meta["old"], *meta["new"]):
            self._data.pop(key, None)
        self._data[_FLASH_KEY] = {"new": [], "old": []}
        self._dirty = True
        for key, value in messages.items():
            self.flash(key, value)

    def age_flash_data(self) -> None:
        meta = self._data.get(_FLASH_KEY)
        if not isinstance(meta, dict):
            return
        old_keys = [k for k in meta.get("old", ()) if isinstance(k, str)]
        new_keys = [k for k in meta.get("new", ()) if isinstance(k, str)]
        new_set = set(new_keys)
        changed = False
        for key in old_keys:
            if key not in new_set and key in self._data:
                del self._data[key]
                changed = True
        if old_keys != new_keys or new_keys:
            meta["old"] = new_keys
            meta["new"] = []
            changed = True
        if not meta["old"] and not meta["new"]:
            self._data.pop(_FLASH_KEY, None)
            changed = True
        if changed:
            self._dirty = True

    def old(self, key: str, default: Any = None) -> Any:
        bucket = self._data.get(_OLD_INPUT_KEY)
        if isinstance(bucket, Mapping):
            return bucket.get(key, default)
        return default

    def drop_old_input(self) -> bool:
        """Forget the flashed form input, the part most likely to overfill a cookie session."""
        found = self.has(_OLD_INPUT_KEY)
        self.forget(_OLD_INPUT_KEY)
        return found

    def flash_input(self, data: Mapping[str, Any]) -> None:
        self.flash(_OLD_INPUT_KEY, dict(data))

    @staticmethod
    def _normalize_error_map(target: Any) -> dict[str, list[str]]:
        if not isinstance(target, Mapping):
            return {}
        return {str(k): list(v) for k, v in target.items() if isinstance(v, (list, tuple))}

    def errors(self, bag: str = "default") -> dict[str, list[str]]:
        bags = self._data.get(_ERRORS_KEY)
        return self._normalize_error_map(bags.get(bag)) if isinstance(bags, Mapping) else {}

    def error_bags(self) -> dict[str, dict[str, list[str]]]:
        bags = self._data.get(_ERRORS_KEY)
        if not isinstance(bags, Mapping):
            return {}
        return {
            str(bag_name): self._normalize_error_map(bag_map)
            for bag_name, bag_map in bags.items()
            if isinstance(bag_map, Mapping)
        }

    def flash_errors(
        self,
        errors: Mapping[str, list[str] | tuple[str, ...]],
        *,
        bag: str = "default",
    ) -> None:
        meta = self._flash_meta()
        existing = self._data.get(_ERRORS_KEY)
        bags: dict[str, dict[str, list[str]]] = (
            dict(existing) if isinstance(existing, dict) and _ERRORS_KEY in meta["new"] else {}
        )
        bags[bag] = {str(k): list(v) for k, v in errors.items()}
        self.flash(_ERRORS_KEY, bags)

    def previous_url(self) -> str | None:
        val = self._data.get(_PREVIOUS_URL_KEY)
        return val if isinstance(val, str) else None

    def set_previous_url(self, url: str) -> None:
        self._data[_PREVIOUS_URL_KEY] = url
        self._dirty = True

    def mark_clean(self) -> None:
        self._dirty = False
        self._regenerated = False
        self._old_ids.clear()
