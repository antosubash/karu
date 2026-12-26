"""Find secrets in text: the names that hold one, and the ways to write a name and its value."""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Collection, Iterable, Iterator
from functools import lru_cache

from karu._internal.password_fields import PASSWORD_FIELDS

__all__ = [
    "REDACTED",
    "SECRET_KEYS",
    "names_secret",
    "normalize_extra_keys",
    "normalize_key",
    "redact_text",
]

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
# In ``x-api-key``, and in ``user[password]``, which a URL writes as ``user%5Bpassword%5D``. Not a
# "/" or a space, so that a path or a sentence that ends in ``token`` isn't a name.
_SEPARATOR_RE = re.compile(r"(?:%[0-9a-f]{2}|[-_.:$\[\]])+")
_PART_END_RE = re.compile(r"(?:%[0-9A-Fa-f]{2}|[.:$\[\]])+")
# In ``password[0]``, ``password[first]`` and ``token[]``.
_INDEX_RE = re.compile(r"(?:\[[\w-]{0,64}\]|%5B[\w-]{0,64}%5D|\.\d{1,9})\Z", re.IGNORECASE)
# In ``API key`` and ``Client Secret``, but not in "Enter a valid token".
_TWO_WORDS_RE = re.compile(
    r"(access|api|app|auth|client|csrf|database|db|private|refresh|secret|user)"
    r" (key|password|secret|token|url)"
)
_MAX_CACHED_NAME = 64


def normalize_key(key: str) -> str:
    key = key.strip().lower()
    if words := _TWO_WORDS_RE.fullmatch(key):
        return f"{words[1]}_{words[2]}"
    return _SEPARATOR_RE.sub("_", key).strip("_ ")


def normalize_extra_keys(extra_secret_keys: Collection[str]) -> frozenset[str]:
    # An app can use ``signing key`` for both ``signing key`` and ``signing_key``.
    spellings = [text for key in extra_secret_keys if key for text in (key, key.replace(" ", "_"))]
    return frozenset(name for text in spellings if (name := normalize_key(text)))


def names_secret(key: str, extra_keys: frozenset[str]) -> bool:
    # A client can send long names, which must not fill the cache.
    check = _is_secret_name if len(key) <= _MAX_CACHED_NAME else _is_secret_name.__wrapped__
    return check(key, extra_keys)


@lru_cache(maxsize=1024)
def _is_secret_name(key: str, extra_keys: frozenset[str]) -> bool:
    suffixes = (*_SECRET_KEY_SUFFIXES, *(f"_{name}" for name in extra_keys))
    last_part = next(filter(None, reversed(_PART_END_RE.split(key))), "")  # of ``card[pin]``
    names = [key, last_part]
    for _ in range(4):  # ``user[password][first][0]``
        names.append(_INDEX_RE.sub("", names[-1] if len(names) > 2 else key))
    return any(
        name in SECRET_KEYS or name in extra_keys or name.endswith(suffixes)
        for text in names
        for name in (normalize_key(text), normalize_key(_WORD_START_RE.sub("_", text)))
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

# --- Rejected input --------------------------------------------------------------------------
# Pydantic's errors quote it: ``[type=int_type, input_value='x', input_type=str]``. It ends at the
# last end on its line, because it can have one in it, even if that hides the next error of a text
# without line breaks. Without an end, as in a text that was cut off, it takes the rest.
_INPUT_END = r"(?=, input_type=[^\s\],]++\])"
_REJECTED_INPUT_RE = re.compile(
    r"\[(?:(?:type|field_name)=[^\n\[\]]{1,200}?, )?input_value="
    rf"(.*{_INPUT_END}|(?s:.*?)(?:{_INPUT_END}|\Z))"
)
_REJECTED_TAG_RE = re.compile(r"Input tag \\*+'((?s:.*?))(?:(?=\\*+' found using )|\Z)")
# The names in the text of ``errors()`` or ``json()``: {'type': ..., 'loc': ..., 'msg': ...,
# 'input': 'x', 'ctx': {'discriminator': ..., 'tag': 'x'}, 'url': 'https://errors.pydantic.dev/'}
_ERROR_KEY_RE = re.compile(
    r"(?:,\s*+\\*+)?+['\"](loc|msg|input|discriminator|tag|url)\\*+['\"]\s*+:\s*+"
    r"(\\*+['\"]https://errors\.pydantic\.dev/)?"
)
_KEYS_BESIDE_INPUT = {"input": {"loc", "msg"}, "tag": {"discriminator"}}
_NOT_INPUT = {""}

# --- Rows in PostgreSQL's errors -------------------------------------------------------------
# "Failing row contains (1, ada@example.com, $argon2id$..., null)." has every column of the row and
# no names. A value can have a ")." in it, so it ends at the last one before the next such row.
_ROW = r"Failing row contains \("
_IN_ROW = rf"(?s:(?:(?!{_ROW}).)*)"
_FAILING_ROW_RE = re.compile(rf"{_ROW}({_IN_ROW}(?=\)\.(?:\s|\\|['\"]|\Z))|{_IN_ROW})")
# "Key (user_id, api_token)=(1, x) already exists.", which can be ``lower(api_token)`` too.
_KEY_RE = re.compile(
    r"\b[Kk]ey \(([^\n=]{1,1000})\)=\("
    r"((?s:.*?)(?:(?=\)(?:\.| (?:already|is|conflicts)\b))|\Z))"
)
_COLUMN_RE = re.compile(r"\w+")

# --- Names and their values ------------------------------------------------------------------
# The last group that takes part in a match of these is the name.

_QUERY_NAME_RE = re.compile(r"[?&]([^?&=#\s'\"]++)=")
# ``user%5Bpassword%5D=x``, or a URL or JSON inside a query: ``next=%2Freset%3Ftoken%3Dx``. Each
# further encoding turns the ``%`` into ``%25``.
_ENCODED_NAME_RE = re.compile(
    r"""(?:%(?:25){0,8}[0-9A-F]{2}|(?<![\w%-]))([\w-]++)
        (?:(?:%(?:25){0,8}(?:5B[\w-]*+%(?:25){0,8}5D|5D|2[27])){1,4}+(?:%(?:25){0,8}3[AD]|=)|%(?:25){0,8}3[AD])""",
    re.VERBOSE | re.IGNORECASE,
)
# The start of an option in a command. A password such as ``-hunter2`` isn't one.
_OPTION = r"(?:--[A-Za-z]|-[A-Za-z0-9]?(?:[\s'\"\\]|\Z))"
OPTION_RE = re.compile(_OPTION)
_FIELD_NAME_RE = re.compile(
    rf"""
    # password=x, x-api-key: x, user[password]=x and API key: x
    (?<![\w-])((?:(?i:access|api|app|private|secret)[ ](?=(?i:key)\b))?[\w-]++)
        (?:\[[\w-]*+\]|\]){{0,4}}+[^\S\n]*+(?:[:!]=|=>|==?=?|:)[^\S\n]*+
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
# A string that was cut off runs to the end of the line, and a long one stops at a frame, so that
# the rest of a traceback stays readable. An escaped one ends at a quote with as many backslashes
# as it started with.
_IN_LONG_STRING = r'(?:(?!\n[ |+]*File "[^"\n]*", line ).)*?'
_QUOTED = (
    r"""(?i:[rbuf]{0,2})(?:"""
    rf"""\'{{3}}{_IN_LONG_STRING}\'{{3}}|"{{3}}{_IN_LONG_STRING}"{{3}}|(?:\'{{3}}|"{{3}})[^\n]*"""
    r"""|'(?:[^'\\]|\\.)*+'|"(?:[^"\\]|\\.)*+"|(\\++)(['"]).*?(?<!\\)\1\2|\\*+['"][^\n]*)"""
)
_IN_QUERY = rf"(?:[^&#\s'\"]|['\"]{_INSIDE_VALUE})"
_QUERY_VALUE_RE = re.compile(rf"{_QUOTED}{_IN_QUERY}*+|{_IN_QUERY}++", re.DOTALL)
_BARE = rf"(?:[^\s,)\]}}&'\"]|[,&'\")\]}}]{_INSIDE_VALUE})++"
_QUOTED_VALUE_RE = re.compile(_QUOTED, re.DOTALL)
_BARE_VALUE_RE = re.compile(_BARE)
_OPENING_BRACKET_RE = re.compile(r"[\w.]*[(\[{]")
_FLAT_RE = re.compile(r"[^()\[\]{}]*+[)\]}]")
_OPENING_BRACKETS = ("(", "[", "{")
_CLOSING_BRACKETS = (")", "]", "}")
# A line of a traceback that isn't part of a collection: a frame, or the error.
_OTHER_LINE_RE = re.compile(r'[ |+]*File "|[A-Za-z]')
_MAX_NESTED_LINES = 20
_MAX_NESTED_LENGTH = 2_000
# What a value goes on with in source code: ``api_key: str | None = 'x'`` and ``f(x) or 'y'``.
_CONTINUED_RE = re.compile(
    r"[ \t]*+(?:(?:\|[ \t]*+[\w.\[\]]++[ \t]*+)*+=(?!=)[ \t]*+"
    r"|(?:[|+%]|[=!]=|(?:or|and|if|else)\b)[ \t]*+(?=[A-Za-z]{0,2}\\*+['\"]))"
)
# ``password: |`` in YAML, with the value on the lines below.
_BLOCK_RE = re.compile(r"[|>][-+\d]{0,2}[ \t]*+(?:#[^\r\n]*+)?(?=\r?\n)")
# ``Cookie: a=1; b=2`` and ``Authorization: Digest user="x", response="y"`` take the whole line,
# but in ``f(cookie=make(a), b=1)`` the value ends before the comma.
_HEADER_NAMES = ("authorization", "cookie")
_HEADER_OBJECT_END_RE = re.compile(r"[ \t]*+(?:[,)\]}\r\n]|\Z)")
_NONE_RE = re.compile(r"None(?=[ \t]*+(?:[,)\]}\r\n]|\Z))")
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

    The input that a validation error quotes is redacted too, because it can be anything.

    ``also`` are texts to redact wherever they are. Every search reads the text as it came, and
    what any of them finds is redacted, so that one can't uncover what another one hides.
    """
    if not also and type(text) is str and _MAY_HOLD_SECRET_RE.match(text) is None:
        return text
    spans = _limit(_find_fields(text, extra_keys), text)
    for pattern in (_QUERY_NAME_RE, _ENCODED_NAME_RE):
        spans += _limit(_find_query_values(text, extra_keys, pattern), text)
    spans += _find_rejected_details(text)
    spans += [found.span(1) for found in _FAILING_ROW_RE.finditer(text)]
    for key in _KEY_RE.finditer(text):
        if any(names_secret(name, extra_keys) for name in _COLUMN_RE.findall(key[1])):
            spans.append(key.span(2))
    if "://" in text:
        for pattern in (_URL_USERINFO_RE, _URL_TOKEN_RE, _DATABASE_USERINFO_RE):
            spans += [found.span(1) for found in pattern.finditer(text)]
    for pattern in (_INLINE_BEARER_RE, _INLINE_BASIC_RE, _REJECTED_INPUT_RE, _REJECTED_TAG_RE):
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


def _find_rejected_details(text: str) -> Iterator[_Span]:
    """Find the input in the text of Pydantic's ``errors()``.

    It can be a whole request body, and its ``repr`` can look like anything, so nothing in it says
    where it ends: that is at the ``url`` of its error, or else at the end of the text.
    """
    if "input" not in text and "tag" not in text:
        return
    keys = list(_ERROR_KEY_RE.finditer(text))
    names = {key[1] for key in keys}
    urls = [key.start() for key in keys if key[2]]
    done = 0
    for key in keys:
        # Anywhere in the text, because the keys can be sorted.
        if key.start() >= done and _KEYS_BESIDE_INPUT.get(key[1], _NOT_INPUT) <= names:
            following = bisect_left(urls, key.end())
            done = urls[following] if following < len(urls) else len(text)
            yield key.end(), done


def _find_query_values(
    text: str, extra_keys: frozenset[str], name_re: re.Pattern[str]
) -> Iterator[_Span]:
    position = 0
    while name := name_re.search(text, position):
        position = name.end(1)  # what follows can be a name too, as in ``user%5Bpassword%5D``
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
        # What is inside the quotes of a name can be a field, as in ``'password=x': 1``, and what
        # follows a name can be one too, as in ``user[password]=x``.
        position = field.start(group) if group > 2 else field.end(group)
        if names_secret(field[group], extra_keys):
            end = _find_value_end(text, field)
            if end > field.end():
                yield field.end(), end


def _find_value_end(text: str, field: re.Match[str]) -> int:
    """Where the value of ``field`` ends; the end of ``field`` when it has none."""
    start = field.end()
    if field.lastindex not in (1, 4):  # not ``name = x`` or ``'name': x``
        return _find_one_end(text, start)
    if field.lastindex == 1 and field[1].lower().endswith(_HEADER_NAMES):
        return _find_header_end(text, field)
    if block := _BLOCK_RE.match(text, start):
        return _find_block_end(text, field.start(), block.end())
    # A collection isn't part of a URL, as in ``x&credentials=['a', 'b']``.
    in_query = field.lastindex == 1 and text[max(0, field.start() - 1)] in "?&"
    is_text = not text.startswith(_OPENING_BRACKETS, start)
    if in_query and is_text and (value := _QUERY_VALUE_RE.match(text, start)):
        end = value.end()
    else:
        end = _find_one_end(text, start)
    while end > start and (operator := _CONTINUED_RE.match(text, end)):
        start = operator.end()
        end = _find_one_end(text, start)
    return end


def _find_one_end(text: str, start: int) -> int:
    end = _find_object_end(text, start)
    # After a string nothing follows, but after a call it can, as in ``make(a).key``.
    if end > start and text[end - 1] not in _CLOSING_BRACKETS:
        return end
    bare = _BARE_VALUE_RE.match(text, end)
    return bare.end() if bare else end


def _find_object_end(text: str, start: int) -> int:
    """Where a string, a call or a collection ends, or ``start`` when none starts there."""
    if quoted := _QUOTED_VALUE_RE.match(text, start):
        return quoted.end()
    opening = _OPENING_BRACKET_RE.match(text, start)
    if opening is None:
        return start
    flat = _FLAT_RE.match(text, opening.end())
    if flat is None:
        return _find_nested_end(text, opening.end())
    # The bracket can be in a string: ['p]w']. An escaped quote says nothing about that.
    if "\\" in flat[0] or any(flat[0].count(quote) % 2 for quote in "'\""):
        return max(flat.end(), _find_nested_end(text, opening.end()))
    return flat.end()


def _find_nested_end(text: str, start: int) -> int:
    """The end of the line on which a collection ends that has others in it.

    Never the closing bracket itself: a bracket in a string, a string that was cut off or a call
    after the collection would make it the wrong one. A collection that isn't closed ends with
    its first line.
    """
    depth = 1
    first_end = None
    position = start
    for _ in range(_MAX_NESTED_LINES):
        end = text.find("\n", position)
        if end < 0:
            end = len(text)
        if first_end is None:
            first_end = end
        depth += sum(text.count(bracket, position, end) for bracket in _OPENING_BRACKETS)
        depth -= sum(text.count(bracket, position, end) for bracket in _CLOSING_BRACKETS)
        if depth <= 0:
            return end
        position = end + 1
        is_over = position - start > _MAX_NESTED_LENGTH or position > len(text)
        if is_over or _OTHER_LINE_RE.match(text, position):
            break
    return len(text) if first_end is None else first_end


def _find_block_end(text: str, start: int, end: int) -> int:
    """Where the lines below ``end`` stop that are indented more than the line of ``start``."""
    line_start = text.rfind("\n", 0, start) + 1
    indent = start - line_start - len(text[line_start:start].lstrip(" \t"))
    lines = re.compile(
        rf"(?:\r?\n[ \t]*+(?=\r?\n)|\r?\n[ \t]{{{min(indent, 1000) + 1},}}[^\r\n]*)*+"
    )
    block = lines.match(text, end)
    return block.end() if block else end


def _find_header_end(text: str, field: re.Match[str]) -> int:
    none = _NONE_RE.match(text, field.end())
    end = none.end() if none else _find_object_end(text, field.end())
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
    rest = re.compile(line).match(text, end)
    return rest.end() if rest else end
