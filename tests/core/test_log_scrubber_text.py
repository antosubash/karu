"""How the log redacts secrets in text, keys and values, and what it leaves readable."""

from __future__ import annotations

import enum
import io
import json
import re
import time
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest

from karu.config import LogConfig
from karu.log.logger import create_logger
from karu.log.scrubber import REDACTED, is_secret_key, scrub_value

R = REDACTED
_JSON = json.dumps({"password": 'hunter2"x', "size": 3})


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        # Unquoted names
        ("x-api-key=hunter2 page=1", f"x-api-key={R} page=1"),
        ("x-api-key: hunter2", f"x-api-key: {R}"),
        ("password: hunter2 (user 7)", f"password: {R} (user 7)"),
        ("password:hunter2", f"password:{R}"),
        ("Password : hunter2", f"Password : {R}"),
        ("password = hunter2", f"password = {R}"),
        ("password := 'hunter2'", f"password := {R}"),
        ("password => 'hunter2'", f"password => {R}"),
        ("- password: 'hunter2'\n- user: ann", f"- password: {R}\n- user: ann"),
        ("x" * 70 + "_password=hunter2", "x" * 70 + f"_password={R}"),
        ("user[password]=hunter2", f"user[password]={R}"),
        ("config['password'] = 'hunter2'", f"config['password'] = {R}"),
        # Unquoted values with punctuation in them
        ("password=hunter2,hunter2 page=1", f"password={R} page=1"),
        ("password=x'hunter2\"hunter2)hunter2", f"password={R}"),
        ("password=a&hunter2", f"password={R}"),
        ("password=hunter2,user=ann", f"password={R},user=ann"),
        ("f(password=hunter2)", f"f(password={R})"),
        ("token=hunter2&page=1", f"token={R}&page=1"),
        ("token=hunter2&amp;page=1", f"token={R}&amp;page=1"),
        ("/x?token=a'hunter2&page=1", f"/x?token={R}&page=1"),
        # Headers have values with spaces
        ("Authorization: Token hunter2\r\nHost: a", f"Authorization: {R}\r\nHost: a"),
        ('Authorization: Digest user="a b", response="hunter2"', f"Authorization: {R}"),
        ("Cookie: a=b; sid=hunter2\nHost: a", f"Cookie: {R}\nHost: a"),
        ("Set-Cookie: a=it's; sid=hunter2", f"Set-Cookie: {R}"),
        ("curl -H 'Cookie: a=1; b=hunter2' https://h", f"curl -H 'Cookie: {R}' https://h"),
        ("authorization=Token hunter2", f"authorization={R}"),
        ("Request(cookie=None, name='x')", f"Request(cookie={R}, name='x')"),
        # Command lines
        ("mysql --password hunter2 -h db", f"mysql --password {R} -h db"),
        ("['mysql', '--password', 'hunter2', '-h']", f"['mysql', '--password', {R}, '-h']"),
        # Quoted names
        ('{"password" : "hunter2", "a": 1}', f'{{"password" : {R}, "a": 1}}'),
        ('{"password"\t:\n  "hunter2"}', f'{{"password"\t:\n  {R}}}'),
        ('{"user.password": "hunter2"}', f'{{"user.password": {R}}}'),
        ('{"user[password]": "hunter2"}', f'{{"user[password]": {R}}}'),
        ('"password" => "hunter2"', f'"password" => {R}'),
        ("[[b'cookie', b'hunter2'], [b'host', b'h']]", f"[[b'cookie', {R}], [b'host', b'h']]"),
        ('{"credentials": {\n"a": ["x",\n"hunter2"]}, "b": 1}', f'{{"credentials": {R}, "b": 1}}'),
        # Escaped JSON
        (r'{\"password\": \"hunter2\", \"a\": 1}', rf'{{\"password\": {R}, \"a\": 1}}'),
        (json.dumps(_JSON), rf'"{{\"password\": {R}, \"size\": 3}}"'),
        # URLs
        ("https://hunter2@git.example/x", f"https://{R}@git.example/x"),
        ("https://hunter2:@git.example/x", f"https://{R}@git.example/x"),
        ("https://hunter2:x-oauth-basic@git.example/x", f"https://{R}@git.example/x"),
        ("mysql://u:p@hunter2/x@h/db", f"mysql://u:{R}@h/db"),
        ("mongodb+srv://u:p@hunter2@h/db", f"mongodb+srv://u:{R}@h/db"),
        ("/x?user%5Bpassword%5D=hunter2&a=1", f"/x?user%5Bpassword%5D={R}&a=1"),
        ("/login?next=%2Freset%3Ftoken%3Dhunter2&a=1", f"/login?next=%2Freset%3Ftoken%3D{R}&a=1"),
        ("/x?next=%252Freset%253Ftoken%253Dhunter2", f"/x?next=%252Freset%253Ftoken%253D{R}"),
        ("/x?q=%7B%22password%22%3A%22hunter2%22%7D", f"/x?q=%7B%22password%22%3A{R}"),
    ],
)  # fmt: skip
def test_secrets_are_redacted_and_the_rest_stays(text: str, shown: str) -> None:
    assert scrub_value(text) == shown
    assert "hunter2" not in scrub_value(text)


def test_json_that_was_encoded_several_times_is_redacted() -> None:
    text = json.dumps({"password": "a\"hunter2\\'hunter2", "size": 3})
    for _ in range(4):
        shown = scrub_value(text)
        assert "hunter2" not in shown
        assert "size" in shown
        text = json.dumps(text)


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-25 07:12:05 GET /api/ping 200 in 1.2 ms from 127.0.0.1:5000",
        "KeyError: 'password'",
        "ValueError: token has 3 parts",
        "Enter the password:\nTraceback (most recent call last):",
        "token_count=3 tokens: 5 password_hash_rounds: 12",
        'File "/srv/app/token.py", line 3, in token',
        "https://h/a?page=2&next=%2Fhome%3Fpage%3D1",
        "git@github.com:a/b and https://h/@ann and https://h:80/x",
        '{"name": "ann", "tags": ["a", "b"]}',
        "['password', 'email'] are required",
        "sent to ann@example.com: ok",
    ],
)
def test_ordinary_text_stays_as_it_is(text: str) -> None:
    assert scrub_value(text) == text


class _Url(enum.Enum):
    CACHE = "redis://u:hunter2@h"


class _Setting(enum.StrEnum):
    PASSWORD = "hunter2"
    LINK = "/reset?token=hunter2"


class _Plain(enum.Enum):
    PASSWORD = "password"  # the name of a field, not a secret
    NUMBER = 3
    PAIR = (1, "b")


def test_enum_members_and_paths_are_redacted() -> None:
    values = [_Url.CACHE, *_Setting, Path("/x?token=hunter2"), PurePosixPath("password=hunter2")]
    assert "hunter2" not in repr(scrub_value(values))
    assert "hunter2" not in repr([scrub_value(value) for value in values])
    kept = [*_Plain, Path("/srv/app")]
    assert all(scrub_value(value) is value for value in kept)


def test_keys_of_a_mapping_are_redacted() -> None:
    keys: list[Any] = [
        "redis://u:hunter2@h", b"token=hunter2", ("password", "hunter2"), Path("/x?token=hunter2"),
        _Setting.LINK,
    ]  # fmt: skip
    for key in keys:
        shown = scrub_value({key: 1, "a": 2})
        assert "hunter2" not in repr(shown)
        assert list(shown.values()) == [1, 2]


def test_names_of_nested_fields_are_secret() -> None:
    for name in ("user[password]", "user.password", "user%5Bpassword%5D", "--api-key", "api key"):
        assert is_secret_key(name), name
        assert scrub_value({name: "hunter2"}) == {name: R}
    assert is_secret_key("card[pin]", extra_secret_keys=["pin"])
    assert is_secret_key("пин", extra_secret_keys=["пин"])
    assert not is_secret_key("имя", extra_secret_keys=["пин", "--"])
    assert not is_secret_key("password.length")


def test_a_secret_option_of_a_command_is_redacted() -> None:
    command = ["mysql", "--password", "hunter2", "-h", "db"]
    assert scrub_value(command) == ["mysql", "--password", R, "-h", "db"]
    assert scrub_value(tuple(command)) == ("mysql", "--password", R, "-h", "db")
    assert scrub_value([[b"cookie", b"hunter2"]])[0][1] == R


def test_the_log_line_holds_no_secret_in_a_key_or_an_enum() -> None:
    stream = io.StringIO()
    logger = create_logger(LogConfig(format="json"), stream=stream, extra_secret_keys=["pin"])
    logger.info("pin: hunter2", **{"/x?token=hunter2": 1, "setting": _Setting.LINK})
    line = json.loads(stream.getvalue())
    assert "hunter2" not in stream.getvalue()
    assert line["event"] == f"pin: {R}"
    assert line[f"/x?token={R}"] == 1


@pytest.mark.parametrize(
    "piece",
    [
        "\\", "password ", "password=\\'", "\\'password\\'", "'password': ", "password: a,", "%25",
        "%3D", "token%3D", "a-", "--token ", "https://a", "cookie: =\"", "cookie: a='", "cookie:",
        "password=((", "password=[(\n", "password=a&", "password=[()", "cookie=\\", "\t",
    ],
)  # fmt: skip
def test_long_text_takes_linear_time(piece: str) -> None:
    text = piece * (60_000 // len(piece))
    started = time.perf_counter()
    scrub_value([text, f"password={text}", SimpleNamespace(cookie=text)])
    assert time.perf_counter() - started < 1.5


def test_redacting_twice_changes_nothing() -> None:
    once = scrub_value("password: a cookie: b; c https://u:p@h/?token=x&b=1 Bearer abc")
    assert scrub_value(once) == once
    assert re.search("abc|:p@|=x", once) is None
