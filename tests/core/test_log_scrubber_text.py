"""How the log redacts secrets in text, keys and values, and what it leaves readable."""

from __future__ import annotations

import enum
import io
import itertools
import json
import re
import time
import uuid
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
        ('Cookie: prefs={"a":"b c"}; sid=hunter2\nHost: a', f"Cookie: {R}\nHost: a"),
        ("Authorization: Digest user='a', response='hunter2'", f"Authorization: {R}"),
        (r'{"h": "Cookie: p={\"a\":1}; b=hunter2", "c": 1}', f'{{"h": "Cookie: {R}", "c": 1}}'),
        ("Request(cookie=Cookie(name='sid', value='hunter2'))", f"Request(cookie={R})"),
        ("f(cookie={'sid': 'hunter2'}, a=1)", f"f(cookie={R}, a=1)"),
        ("f(authorization=('ann', 'hunter2'))", f"f(authorization={R})"),
        # Fields inside other text
        ("Invalid option 'password=hunter2': unknown", f"Invalid option 'password={R}': unknown"),
        ("Command 'deploy --token hunter2': failed", f"Command 'deploy --token {R}': failed"),
        ("('password=hunter2', 3)", f"('password={R}', 3)"),
        ("Invalid credentials: password='a b hunter2'", f"Invalid credentials: {R}"),
        ("Invalid credentials: password: hunter2 x", f"Invalid credentials: {R} {R} x"),
        ("Invalid credentials: a;password = hunter2 x", f"Invalid credentials: {R} x"),
        ("Invalid credentials: a;password='b hunter2' x", f"Invalid credentials: {R} x"),
        ("Invalid token: Cookie: a=1; sid=hunter2", f"Invalid token: {R} {R}"),
        ('/x?a=1&password="b hunter2"', f"/x?a=1&password={R}"),
        ("Invalid credentials: 'password': 'a hunter2' x", f"Invalid credentials: {R}: {R} x"),
        ("password=hunter2-token==", f"password={R}"),
        ("password=hunter2-secret:hunter2 a", f"password={R} a"),
        ("Cookie: XSRF-TOKEN=abc; session=hunter2\nHost: a", f"Cookie: {R}\nHost: a"),
        ("Authorization: token=abc, response=hunter2", f"Authorization: {R}"),
        ('"Cookie: a="b"; sid=hunter2", 1', f'"Cookie: {R}", 1'),
        (r'C:\"password": hunter2', rf'C:\"password": {R}'),
        ("cookie='''hunter2''' x\nb = 1\nq = '''z'''", f"cookie={R}\nb = 1\nq = '''z'''"),
        ('/x?user%5Bpassword%5D="b hunter2"&a=1', f"/x?user%5Bpassword%5D={R}&a=1"),
        ("password%3D'hunter2'", f"password%3D{R}"),
        ('/x?token=hunter2#top', f"/x?token={R}#top"),
        ("a &password: hunter2 &password= hunter2", f"a &password: {R} &password= {R}"),
        ("/x?" + "y" * 70 + "_token=hunter2", "/x?" + "y" * 70 + f"_token={R}"),
        ("token=f(x);password='b hunter2'", f"token={R}"),
        ("token=f(x);password: hunter2", f"token={R} {R}"),
        ("/login?a=1&password=#hunter2 failed", f"/login?a=1&password={R} failed"),
        ("/x?api key=hunter2&a=1", f"/x?api key={R}&a=1"),
        ("/x?password=&page=1&token=hunter2", f"/x?password=&page=1&token={R}"),
        ("Bad 'cookie={'sid': 'hunter2'}': unknown", f"Bad 'cookie={R}': unknown"),
        ("'cookie=Cookie('sid', 'hunter2') failed'", f"'cookie={R}'"),
        ("/x?token=b'x'hunter2&a=1", f"/x?token={R}&a=1"),
        ("x(credentials=[('a', 'p)w'), ('b', 'hunter2')], c=1)\nb", f"x(credentials={R}\nb"),
        ("x(credentials={'a': ('b', 'p)w'), 'c': 'hunter2'}, d=1)\nb", f"x(credentials={R}\nb"),
        ("x(cookie=[('a', 'p)w'), ('sid', 'hunter2')])", f"x(cookie={R}"),
        ("credentials=['p)w', 'hunter2'] b", f"credentials={R}"),
        ("credentials=['a', (1], 'hunter2'\nb", f"credentials={R}\nb"),
        (r'\"credentials\": [\"p]w\", \"hunter2\"], \"a\": 1', rf'\"credentials\": {R}'),
        ("token[]=hunter2 password[0]=hunter2", f"token[]={R} password[0]={R}"),
        ("/x?token%5B%5D=hunter2&password[0]=hunter2", f"/x?token%5B%5D={R}&password[0]={R}"),
        ("a:\n  password: |\n    hunter2\n\n    hunter2\n  b: 1", f"a:\n  password: {R}\n  b: 1"),
        ("credentials=[\n <User O'Brien>,\n 'hunter2',\n] a\nb", f"credentials={R}\nb"),
        ("credentials=['\''a\nb'\'', 'hunter2'] a", f"credentials={R} a"),
        ("credentials=Any(user=User('x'),\n q='hunter2') a\nb", f"credentials={R}\nb"),
        ("password[0][a]=hunter2 b", f"password[0][a]={R} b"),
        ("user[password][first]=hunter2 b", f"user[password][first]={R} b"),
        ("/x?password%5Ba%5D=hunter2&b=1", f"/x?password%5Ba%5D={R}&b=1"),
        ("password: >- # c\r\n  hunter2\r\nb: 1", f"password: {R}\r\nb: 1"),
        ('"password": |\n  hunter2\nb: 1', f'"password": {R}\nb: 1'),
        ("Bad token=hunter2 and user=ann", f"Bad token={R} and user=ann"),
        ("if token == cached and user.id == 5:", f"if token == {R} and user.id == 5:"),
        ("config['password'] = x or 'hunter2'", f"config['password'] = {R}"),
        ("/x?a=1&'password': Box(value='a hunter2')", f"/x?a=1&'password': {R}"),
        ("f(credentials=[(user, 'a')] + [('b', 'hunter2')])", f"f(credentials={R}"),
        ("password=(get(x) or y) + salt + 'hunter2'", f"password={R}"),
        ("{'credentials': {'a': ['a'], 'key': 'p}w hunter2", f"{{'credentials': {R}"),
        ("credentials={'a': ['a'], 'k': '" + "a" * 600 + "} hunter2'}", f"credentials={R}"),
        ("password={'dev': env('X')}.get(mode, 'hunter2')", f"password={R}"),
        ("credentials=[<User O'Brien>, (1), 'a]b hunter2']", f"credentials={R}"),
        ("'cookie=None.get(m, 'a'; 'hunter2'}", f"'cookie={R}"),
        (r"credentials=['p\'q]w hunter2', 'x']", f"credentials={R}"),
        # Source lines in a traceback
        ("login(password=get(str(x)) or 'hunter2')\nb", f"login(password={R}\nb"),
        ("login(password=get(x) or 'hunter2')", f"login(password={R})"),
        ("password = 'a' + 'hunter2' or 'hunter2'", f"password = {R}"),
        ('token="""\n File "a", line 1\n  x"""', f'token={R}\n File "a", line 1\n  x"""'),
        ('token="""a\n File "hunter2"""', f"token={R}"),
        ("password = token = value = 'a hunter2'", f"password = {R}"),
        ("api_key: Optional[str] = 'a hunter2'", f"api_key: {R}"),
        ("password=ab(c)-hunter2 b=1", f"password={R} b=1"),
        ("if password == 'hunter2':", f"if password == {R}:"),
        ("if password != 'hunter2':", f"if password != {R}:"),
        ("api_key: str = 'a hunter2'", f"api_key: {R}"),
        ("api_key: str | None = 'a hunter2'", f"api_key: {R}"),
        ("password=f'a hunter2', b=1", f"password={R}, b=1"),
        ('password = """a\n\'hunter2\'"""\nb = 1', f"password = {R}\nb = 1"),
        ('password = """a \'hunter2\'\nb = 1', f"password = {R}\nb = 1"),
        ("password=ab(c)hunter2 b=1", f"password={R} b=1"),
        # Command lines
        ("mysql --password -hunter2 -h db", f"mysql --password {R} -h db"),
        ("mysql --password -h h3 --token --b", "mysql --password -h h3 --token --b"),
        ("['mysql', '--password', '-hunter2', '-h']", f"['mysql', '--password', {R}, '-h']"),
        ("mysql --password hunter2 -h db", f"mysql --password {R} -h db"),
        ("['mysql', '--password', 'hunter2', '-h']", f"['mysql', '--password', {R}, '-h']"),
        # Quoted names
        ('{"password" : "hunter2", "a": 1}', f'{{"password" : {R}, "a": 1}}'),
        ('{"password"\t:\n  "hunter2"}', f'{{"password"\t:\n  {R}}}'),
        ('{"user.password": "hunter2"}', f'{{"user.password": {R}}}'),
        ('{"user[password]": "hunter2"}', f'{{"user[password]": {R}}}'),
        ('"password" => "hunter2"', f'"password" => {R}'),
        ("[[b'cookie', b'hunter2'], [b'host', b'h']]", f"[[b'cookie', {R}], [b'host', b'h']]"),
        ('{"credentials": {\n"a": ["x",\n"hunter2"]}, "b": 1}\na', f'{{"credentials": {R}\na'),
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


_FORMS = (
    "password=S", "password: S", "password='b S'", 'api_key = "b S"', "x-api-key:S", "f(token=S)",
    "{'password': 'S'}", '{"password": "b S"}', r'{\"token\": \"b S\"}', "('password', 'S')",
    "token=f('S')", "credentials=['a', 'S']", "credentials={'a': ('S',)}", "password: str = 'b S'",
    "Cookie: a=1; b=S", "'Cookie: a=1; b=S'", "Authorization: Digest a='b', c=\"S\"",
    "cookie={'sid': 'S'}", "/x?token=S&a=1", "/x?user%5Bpassword%5D=S", "/x?a=%3Ftoken%3DS",
    "--password S", "['--password', 'S']", "[b'cookie', b'S']", "https://u:S@h/", "https://S@h/",
    "redis://u:a@S@h", "Bearer S", "[type=int_type, input_value='S', input_type=str]",
    "Input tag 'S' found using 'k'", "Failing row contains (1, S).",
    "Key (api_token)=(S) already exists.",
)  # fmt: skip
_BETWEEN = (" ", "\n", ";", ",", ", ", ".", "/", "-", ": ", "=", "&", "'", '"', "' ", '": ', "\\")


@pytest.mark.parametrize("before", ["", "'", "Bad credentials: ", "x = ("])
def test_one_form_never_uncovers_another(before: str) -> None:
    """Each form hides its secret alone, so it must also do so next to any other form."""
    for first, between, second in itertools.product(_FORMS, _BETWEEN, _FORMS):
        if between == "-" and second.startswith("--"):
            continue  # ``x---password`` is another name
        text = before + first.replace("S", "hunter1") + between + second.replace("S", "hunter2")
        shown = scrub_value(text)
        assert "hunter" not in shown, (text, shown)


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


class _Named(enum.Enum):
    SECRET = b"hunter2"
    API_KEY = "hunter2-app-secret"
    DB_PASSWORD = "hunter2_password"
    TOKEN = "hunter2_token"
    USER_TOKEN = uuid.UUID("6f1c2d3e-0000-4000-8000-1234567890ab")


class _Plain(enum.Enum):
    PASSWORD = "password"  # the name of a field, not a secret
    RESET_TOKEN = "password_reset_token"
    USER_TOKEN = "token"
    INVALID_TOKEN = 40101
    PAIR = (1, "b")


def test_enum_members_and_paths_are_redacted() -> None:
    values = [
        _Url.CACHE,
        *_Named,
        *_Setting,
        Path("/x?token=hunter2"),
        PurePosixPath("password=hunter2"),
    ]
    assert "hunter2" not in repr(scrub_value(values))
    assert "6f1c" not in repr(scrub_value(values))
    assert "hunter2" not in repr([scrub_value(value) for value in values])
    kept = [*_Plain, enum.Flag("Empty", "READ")(0), Path("/srv/app")]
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


def test_keys_that_differ_only_in_their_secret_are_all_kept() -> None:
    shown = scrub_value({"/x?token=a": 1, "/x?token=b": 2, "/x?token=c": 3})
    assert shown == {f"/x?token={R}": 1, f"/x?token={R} (2)": 2, f"/x?token={R} (3)": 3}
    assert scrub_value({"token=a": 1, f"token={R}": 2}) == {f"token={R}": 1, f"token={R} (2)": 2}
    stream = io.StringIO()
    create_logger(LogConfig(format="json"), stream=stream).info("x", **{"token=a": 1, "token=b": 2})
    line = json.loads(stream.getvalue())
    assert (line[f"token={R}"], line[f"token={R} (2)"]) == (1, 2)


def test_a_key_that_refuses_to_be_compared_can_be_logged() -> None:
    class Column:
        __hash__ = object.__hash__

        def __eq__(self, other: object) -> bool:
            raise TypeError("no")

        def __repr__(self) -> str:
            return "User.posts"

    assert scrub_value({Column(): 3, "a": 1}) == {"User.posts": 3, "a": 1}


@pytest.mark.parametrize(
    "rest",
    ["  File \"/b.py\", line 9, in connect\nSyntaxError: unmatched ']'", "ValueError: 1) no"],
)
def test_a_call_that_is_cut_off_leaves_the_rest_of_the_traceback(rest: str) -> None:
    line = f"  connect(credentials=[(user, pw),\n{rest}"
    assert scrub_value(line) == f"  connect(credentials={R}\n{rest}"


def test_a_member_whose_class_replaces_its_name_can_be_logged() -> None:
    class Code(enum.IntEnum):
        OK = 1

        @property
        def name(self) -> Any:
            return 5

    assert scrub_value([Code.OK]) == [Code.OK]


def test_names_that_an_app_adds_also_cover_longer_names() -> None:
    assert is_secret_key("user_pin", extra_secret_keys=["pin"])
    assert is_secret_key("userPin", extra_secret_keys=["pin"])
    assert not is_secret_key("spin", extra_secret_keys=["pin"])


def test_names_of_nested_fields_are_secret() -> None:
    for name in ("user[password]", "user.password", "user%5Bpassword%5D", "--api-key", "api key"):
        assert is_secret_key(name), name
        assert scrub_value({name: "hunter2"}) == {name: R}
    assert is_secret_key("card[pin]", extra_secret_keys=["pin"])
    assert is_secret_key("пин", extra_secret_keys=["пин"])
    assert not is_secret_key("имя", extra_secret_keys=["пин", "--"])
    assert is_secret_key("token[]")
    for name in (
        "password\n",
        "Client Secret",
        "user:password",
        "password.0",
        "user[password][0]",
        "user[password][a][0]",
        "password[a]",
    ):
        assert is_secret_key(name), name
    assert is_secret_key("pin", extra_secret_keys=["pin\n"])
    for name in ("signing key", "signing_key", "Signing Key"):
        assert is_secret_key(name, extra_secret_keys=["signing key"]), name
    assert is_secret_key("password[0]")
    for name in ("password.length", "/oauth/token", "POST /password", "Enter a valid token"):
        assert not is_secret_key(name), name


def test_a_secret_option_of_a_command_is_redacted() -> None:
    command = ["mysql", "--password", "hunter2", "-h", "db"]
    assert scrub_value(command) == ["mysql", "--password", R, "-h", "db"]
    assert scrub_value(tuple(command)) == ("mysql", "--password", R, "-h", "db")
    assert scrub_value(["--password", "-hunter2", "-h"]) == ["--password", R, "-h"]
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
        "password=((", "password=[(\n", "password=a&", "password=[()", "cookie=\\", "\t", "25",
        "token:cookie:", 'token=[\\"\n\\\\"?\\"', "token=[(\n)",
        "'credentials=[\\'b'\n", "credentials=[\\\\\\", "a[b]", "%5Ba%5D",
        "password[a]", "password=[", "password=['", "password=[ '", "password: |\n ",
        "password=a or ", "password=f(x) + ", "[]", "%5B%5D", "password=('a' ", "[b'password', ",
        "password=;", "password={'token': ",
        "'password\":", "'password': ", "'''cookie://", "cookie=\\'a\\'x\n",
        "cookie='''a''' x\n",
        "\"cookie: a=\"", "a;password='", "password=';", "'a=", "password: a| b",
        "'cookie:",
        "'password=", "password:password=", "password=f(", "a;password=x(", "password=\'\'\'",
    ],
)  # fmt: skip
def test_long_text_takes_linear_time(piece: str) -> None:
    def cost(length: int) -> float:
        text = piece * (length // len(piece))
        shapes = [text, f"%{text}", f"password=;{text}", f"password={text}"]
        started = time.process_time()  # not the clock, which other work on a busy machine moves
        scrub_value([*shapes, SimpleNamespace(cookie=text)])
        return time.process_time() - started

    if cost(60_000) < 0.5:
        return
    # Four times the text takes four times as long, or sixteen times when the time is quadratic.
    # The best of three, because a busy machine can slow down any single run.
    assert min(cost(60_000) for _ in range(3)) < 9 * min(cost(15_000) for _ in range(3))


def test_redacting_twice_changes_nothing() -> None:
    once = scrub_value("password: a cookie: b; c https://u:p@h/?token=x&b=1 Bearer abc")
    assert scrub_value(once) == once
    assert re.search("abc|:p@|=x", once) is None


@pytest.mark.parametrize("value", ["hunter2", "a). b, hunter2", "a).\n[SQL: hunter2", "hun\nter2"])
def test_the_row_in_an_error_of_postgresql_is_redacted(value: str) -> None:
    error = (
        'new row for relation "users" violates check constraint "users_credit_check"\n'
        f"DETAIL:  Failing row contains (3, ada@example.com, {value}, null).\n[SQL: INSERT]"
    )
    shown = scrub_value(f"{error}\n\nThe above exception\n{error}")
    hidden = error.replace(f"3, ada@example.com, {value}, null", REDACTED)
    assert shown == f"{hidden}\n\nThe above exception\n{hidden}"


def test_a_row_that_was_cut_off_is_redacted() -> None:
    assert scrub_value("Failing row contains (1, a") == f"Failing row contains ({REDACTED}"


@pytest.mark.parametrize(
    ("columns", "is_hidden"),
    [
        ("api_token", True),
        ("company_id, api_token", True),
        ("lower(reset_token)", True),
        ("email", False),
        ("tokens_used", False),
    ],
)
@pytest.mark.parametrize(
    "end",
    [
        ") already exists.",
        ') is not present in table "users".',
        ') is still referenced from table "users".',
    ],
)
def test_a_secret_key_in_an_error_of_postgresql_is_redacted(
    columns: str, is_hidden: bool, end: str
) -> None:
    shown = scrub_value(f"DETAIL:  Key ({columns})=(1, some value{end}")
    assert shown == f"DETAIL:  Key ({columns})=({REDACTED if is_hidden else '1, some value'}{end}"


def test_both_keys_of_a_conflict_are_redacted() -> None:
    shown = scrub_value("Key (token)=(abc) conflicts with existing key (token)=(def).")
    assert shown == f"Key (token)=({REDACTED}) conflicts with existing key (token)=({REDACTED})."
