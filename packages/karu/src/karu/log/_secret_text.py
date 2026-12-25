"""Find secrets in text: the names that hold one, and the ways to write a name and its value."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator
from functools import lru_cache

from karu._internal.password_fields import PASSWORD_FIELDS

__all__ = ["REDACTED", "SECRET_KEYS", "names_secret", "normalize_extra_keys", "redact_text"]

REDACTED = "[REDACTED]"

SECRET_KEYS: frozenset[str] = PASSWORD_FIELDS | frozenset(
    {
        "access_key",
        "api_key",
        "apikey",
        "app_key",
        "app_previous_keys",
        "authorization",
        "client_secret",
        "cookie",
        "credentials",
        "csrf_token",
        "database_url",
        "db_url",
        "passphrase",
        "passwd",
        "private_key",
        "proxy_authorization",
        "redis_url",
        "remember_token",
        "secret",
        "secret_key",
        "set_cookie",
        "token",
        "access_token",
        "refresh_token",
        "x_api_key",
        "x_auth_token",
        "x_csrf_token",
    }
)

# --- Names -----------------------------------------------------------------------------------

# Names built from a known one, such as ``slack_api_token`` or ``s3_secret_access_key``.
_SECRET_KEY_SUFFIXES = tuple(f"_{name}" for name in SECRET_KEYS)
# In names such as ``dbPassword`` and ``AWSSecretKey``.
_WORD_START_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# In ``x-api-key``, and in ``user[password]``, which a URL writes as ``user%5Bpassword%5D``.
_SEPARATOR_RE = re.compile(r"(?:%[0-9a-f]{2}|[\W_])+")
_PART_END_RE = re.compile(r"(?:%[0-9A-Fa-f]{2}|[^\w-])+")
_MAX_CACHED_NAME = 64


def _normalize_key(key: str) -> str:
    return _SEPARATOR_RE.sub("_", key.lower()).strip("_")


def normalize_extra_keys(extra_secret_keys: Collection[str]) -> frozenset[str]:
    return frozenset(name for key in extra_secret_keys if key and (name := _normalize_key(key)))


def names_secret(key: str, extra_keys: frozenset[str]) -> bool:
    # A client can send long names, which must not fill the cache.
    check = _is_secret_name if len(key) <= _MAX_CACHED_NAME else _is_secret_name.__wrapped__
    return check(key, extra_keys)


@lru_cache(maxsize=1024)
def _is_secret_name(key: str, extra_keys: frozenset[str]) -> bool:
    suffixes = (*_SECRET_KEY_SUFFIXES, *(f"_{name}" for name in extra_keys))
    last_part = next(filter(None, reversed(_PART_END_RE.split(key))), "")  # of ``card[pin]``
    return any(
        name in SECRET_KEYS or name in extra_keys or name.endswith(suffixes)
        for text in (key, last_part)
        for name in (_normalize_key(text), _normalize_key(_WORD_START_RE.sub("_", text)))
    )


# --- Credentials without a name --------------------------------------------------------------

# Repetition is limited or possessive so that a long text without a match takes linear time.
_URL_USERINFO_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}://[^/\s:@?#]*:([^/\s@?#]+)@")
# Git hosts take a token in place of the user.
_URL_TOKEN_RE = re.compile(r"\bhttps?://([^/\s:@?#'\"]+(?::(?:x-oauth-basic)?)?)@", re.IGNORECASE)
# People paste database passwords unescaped, so this one runs up to the last "@"
# and only stops at a quote that ends the URL.
_DATABASE_USERINFO_RE = re.compile(
    r"(?:postgres(?:ql)?|rediss?|mysql|mariadb|mongodb|amqps?)(?:\+\w{1,16})?://"
    r"[^/\s:]{0,128}:((?:[^\s\"']|[\"'](?![\s,:;)\]}]|$)){1,256})@",
    re.IGNORECASE,
)
_INLINE_BEARER_RE = re.compile(r"\bBearer\s+(?=([A-Za-z0-9._~+/=-]+))", re.IGNORECASE)
_INLINE_BASIC_RE = re.compile(
    r"\b(?i:Basic)\s+"
    r"(?=[A-Za-z0-9+/=_-]*(?:[0-9+/=_-]|[a-z][A-Z]|[A-Z]{2,}[a-z]|[A-Z][a-z]+[A-Z]))"
    r"(?=([A-Za-z0-9+/=_-]{4,}))"
)

# --- Names and their values ------------------------------------------------------------------
# The last group that takes part in a match of these is the name.

_QUERY_NAME_RE = re.compile(r"[?&]([^?&=#\s'\"]++)=")
# ``user%5Bpassword%5D=x``, or a URL or JSON inside a query: ``next=%2Freset%3Ftoken%3Dx``. Each
# further encoding turns the ``%`` into ``%25``.
_ENCODED_NAME_RE = re.compile(
    r"""(?:%(?:25){0,8}[0-9A-F]{2}|(?<![\w%-]))([\w-]++)
        (?:(?:%(?:25){0,8}(?:5D|2[27]))++(?:%(?:25){0,8}3[AD]|=)|%(?:25){0,8}3[AD])""",
    re.VERBOSE | re.IGNORECASE,
)
# The start of an option in a command. A password such as ``-hunter2`` isn't one.
_OPTION = r"(?:--[A-Za-z]|-[A-Za-z0-9]?(?:[\s'\"\\]|\Z))"
OPTION_RE = re.compile(_OPTION)
_FIELD_NAME_RE = re.compile(
    rf"""
    # password=x, x-api-key: x, user[password]=x and API key: x
    (?<![\w-])((?:(?i:access|api|app|private|secret)[ ](?=(?i:key)\b))?[\w-]++)
        \]?[^\S\n]*+(?:[:!]=|=>|==?=?|:)[^\S\n]*+
    # --password x
    | (?<![\w-])(--[\w-]++)[ \t]++(?!{_OPTION})(?=\S)
    # 'password': 'x', also in JSON inside a string, and config['password'] = 'x'
    | (?<!\\)(\\*+['"])([^'"\\\n]{{1,64}})\\*+['"]\]?\s*+(?:[:!]=|=>|==?=?|:)\s*+
    # ('password', 'x') and [b'password', b'x']
    | (?:\(b?|\[b)(\\*+['"])([^'"\\\n]{{1,64}})\5,\s*+
    # ['--password', 'x']
    | (?<!\\)(\\*+['"])(--[\w-]{{1,64}})\7,\s*+(?=\\*+['"](?!{_OPTION}))
    """,
    re.VERBOSE,
)

# Punctuation ends a bare value only when no more of the value, or another field, follows it.
_INSIDE_VALUE = r"(?=[\w!@#$%^*+~])(?!amp;|[\w-]{1,64}\]?[ ]?[=:])"
# A string that was cut off runs to the end of the line, so that the rest of a traceback stays
# readable. An escaped one ends at a quote with as many backslashes as it started with.
_QUOTED = (
    r"""(?i:[rbuf]{0,2})(?:\'{3}.*?\'{3}|"{3}.*?"{3}|(?:\'{3}|"{3})[^\n]*"""
    r"""|'(?:[^'\\]|\\.)*+'|"(?:[^"\\]|\\.)*+"|(\\++)(['"]).*?(?<!\\)\1\2|\\*+['"][^\n]*)"""
)
_IN_QUERY = rf"(?:[^&#\s'\"]|['\"]{_INSIDE_VALUE})"
_QUERY_VALUE_RE = re.compile(rf"{_QUOTED}{_IN_QUERY}*+|{_IN_QUERY}++", re.DOTALL)
_BRACKETED = r"[^()\[\]{}]"
for _ in range(3):  # how deep a collection over several lines can be
    _BRACKETED = rf"(?:[^()\[\]{{}}]|[(\[{{]{_BRACKETED}*+[)\]}}])"
_CALL_OR_COLLECTION = rf"[\w.]*[(\[{{](?:{_BRACKETED}*+[)\]}}]|[^\n]*)"
_BARE = rf"(?:[^\s,)\]}}&'\"]|[,&'\")\]}}]{_INSIDE_VALUE})++"
_ENCLOSED_VALUE_RE = re.compile(rf"{_QUOTED}|{_CALL_OR_COLLECTION}(?:{_BARE})?", re.DOTALL)
_BARE_VALUE_RE = re.compile(_BARE)
# The rest of ``api_key: str | None = 'x'`` after ``str``.
_ANNOTATED_RE = re.compile(r"[ \t]*+(?:\|[ \t]*+[\w.\[\]]++[ \t]*+)*+=[ \t]*+")
# ``Cookie: a=1; b=2`` and ``Authorization: Digest user="x", response="y"`` take the whole line,
# but in ``f(cookie=make(a), b=1)`` the value ends before the comma.
_HEADER_NAMES = ("authorization", "cookie")
_HEADER_OBJECT_RE = re.compile(rf"None|{_QUOTED}|{_CALL_OR_COLLECTION}", re.DOTALL)
_HEADER_OBJECT_END_RE = re.compile(r"[ \t]*+(?:[,)\]}\r\n]|\Z)")
_OPENING_QUOTE_RE = re.compile(r"\\{0,64}['\"]\Z")

# Every match of a pattern above has one of these characters, which
# ``tests/core/test_log_scrubber_speed.py`` proves. Most values in a log line, such as a path or
# an id, have none, and don't need the slower search. Neither does the time of the line.
_NEEDED_CHARACTERS = r"\s=(:%'\""
_MAY_HOLD_SECRET_RE = re.compile(
    rf"(?!\d{{4}}-\d\d-\d\dT[\d:.]++Z\Z)[^{_NEEDED_CHARACTERS}]*+[{_NEEDED_CHARACTERS}]"
)


type _Span = tuple[int, int]

# How much text the values of a text may cover, counting a value inside another one again.
_MIN_BUDGET = 10_000
_BUDGET_PER_CHARACTER = 20


def redact_text(text: str, extra_keys: frozenset[str], also: Collection[str] = ()) -> str:
    """Redact credentials in URLs, headers, query strings, command lines and shown objects.

    ``also`` are texts to redact wherever they are. Every search reads the text as it came, and
    what any of them finds is redacted, so that one can't uncover what another one hides.
    """
    if not also and type(text) is str and _MAY_HOLD_SECRET_RE.match(text) is None:
        return text
    spans = _limit(_find_fields(text, extra_keys), text)
    for pattern in (_QUERY_NAME_RE, _ENCODED_NAME_RE):
        spans += _limit(_find_query_values(text, extra_keys, pattern), text)
    if "://" in text:
        for pattern in (_URL_USERINFO_RE, _URL_TOKEN_RE, _DATABASE_USERINFO_RE):
            spans += [found.span(1) for found in pattern.finditer(text)]
    for pattern in (_INLINE_BEARER_RE, _INLINE_BASIC_RE):
        spans += [found.span(1) for found in pattern.finditer(text)]
    for secret in filter(None, also):
        spans += [found.span() for found in re.finditer(re.escape(secret), text)]
    return _redact_spans(text, spans) if spans else text


def _redact_spans(text: str, spans: list[_Span]) -> str:
    parts: list[str] = []
    done = 0
    for start, end in sorted(spans):
        if start > done or not parts:
            parts += text[done:start], REDACTED
        done = max(done, end)
    return "".join((*parts, text[done:]))


def _limit(spans: Iterable[_Span], text: str) -> list[_Span]:
    """Return ``spans``, or hide the rest of a text that has only values in values in values.

    Searching all of that would take quadratic time.
    """
    found: list[_Span] = []
    budget = _MIN_BUDGET + _BUDGET_PER_CHARACTER * len(text)
    for start, end in spans:
        budget -= end - start
        if budget < 0:
            return [*found, (start, len(text))]
        found.append((start, end))
    return found


def _find_query_values(
    text: str, extra_keys: frozenset[str], name_re: re.Pattern[str]
) -> Iterator[_Span]:
    for name in name_re.finditer(text):
        if names_secret(name[1], extra_keys) and (value := _QUERY_VALUE_RE.match(text, name.end())):
            yield value.span()


def _find_fields(text: str, extra_keys: frozenset[str]) -> Iterator[_Span]:
    """Find the value after each secret name, also after a name inside another value.

    A value is never a reason to skip a name: it can end too early, and what the name in it hides
    would then show.
    """
    position = 0
    while field := _FIELD_NAME_RE.search(text, position):
        group = field.lastindex or 0
        # What is inside the quotes of a name can be a field, as in ``'password=x': 1``.
        position = field.start(group) if group > 2 else field.end()
        if names_secret(field[group], extra_keys):
            end = _find_value_end(text, field)
            if end > field.end():
                yield field.end(), end


def _find_value_end(text: str, field: re.Match[str]) -> int:
    """Where the value of ``field`` ends; the end of ``field`` when it has none."""
    end = field.end()
    if field.lastindex != 1:
        return _match_end(end, text, _ENCLOSED_VALUE_RE, _BARE_VALUE_RE)
    if field[1].lower().endswith(_HEADER_NAMES):
        return _find_header_end(text, field)
    # A collection isn't part of a URL, as in ``x&credentials=['a', 'b']``.
    if text[max(0, field.start() - 1)] in "?&" and text[end : end + 1] not in ("[", "{", "("):
        end = _match_end(end, text, _QUERY_VALUE_RE, _ENCLOSED_VALUE_RE, _BARE_VALUE_RE)
    else:
        end = _match_end(end, text, _ENCLOSED_VALUE_RE, _BARE_VALUE_RE)
    while end > field.end() and (default := _ANNOTATED_RE.match(text, end)):
        end = _match_end(default.end(), text, _ENCLOSED_VALUE_RE, _BARE_VALUE_RE)
    return end


def _match_end(start: int, text: str, *patterns: re.Pattern[str]) -> int:
    """Where the first of ``patterns`` that matches at ``start`` ends, or ``start``."""
    return next((found.end() for p in patterns if (found := p.match(text, start))), start)


def _find_header_end(text: str, field: re.Match[str]) -> int:
    end = _match_end(field.end(), text, _HEADER_OBJECT_RE)
    if end > field.end() and _HEADER_OBJECT_END_RE.match(text, end):
        return end
    line = r"[^\r\n]*+"
    # In 'Cookie: a=1' the quote that opens before the name ends the header, but not in
    # "Cookie: a="b"; c=1", where it is around a value.
    if quote := _OPENING_QUOTE_RE.search(text, max(0, field.start() - 65), field.start()):
        mark = re.escape(quote[0])
        line = (
            rf"(?:={mark}(?:(?!{mark})[^\r\n])*+{mark}"
            rf"|(?!(?<!\\){mark}(?!\w))[^\r\n])*+"
        )
    return _match_end(end, text, re.compile(line))
