# Localization

`karu.i18n` shows your app in the reader's language. Translations live in standard gettext `.po` files, so any translator, editor or translation service can work with them. The English text in your code is the key, and text without a translation stays in English.

## Setup

Install the extra, which adds [Babel](https://babel.pocoo.org) to read and write the files:

```bash
uv add "karu[i18n]"
```

Point `Options` at a folder, and add `SetLocale()` after the session and authentication middleware, and before the others so that their errors are translated too. `karu new` and `karu new --jinja` do both for you.

```python
from karu import Options
from karu.i18n import SetLocale
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def register(router: Router, cfg) -> None:
    stack = (EncryptCookies(), StartSession(), SetLocale(), ValidateCSRFToken())
    router.middleware(*stack).group(pages)


options = Options(locales_path="locales")
```

Then mark text, add a language, and translate the files:

```bash
uv run python main.py i18n:extract es                   # writes messages.po (and frontend.po)
uv run python main.py i18n:extract --with-framework es  # also writes karu.po for framework strings
uv run python main.py i18n:extract --with-packages es   # also includes untranslated package strings
uv run python main.py i18n:extract                      # later: update every language
uv run python main.py i18n:check                        # fails when something is missing; use it in CI
```

```text
locales/es/LC_MESSAGES/messages.po   text in Python code and Jinja templates
locales/es/LC_MESSAGES/frontend.po   text in JavaScript and TypeScript
locales/es/LC_MESSAGES/karu.po       validation, errors and auth emails from Karu (--with-framework)
```

Folder names can be `pt_BR` or `pt-BR`; code always sees the tag `pt-BR`. A regional language falls back to its parent, so `es_MX` needs only the messages that differ from `es`. For a language that an installed package doesn't translate, such as Arabic, pass `--with-packages` to include the package's untranslated strings in `messages.po` (otherwise `i18n:check` reports them as an informational note and existing overrides in `messages.po` are still preserved). `i18n:extract` keeps translations and comments, but not the extra `X-...` headers and previous texts (`#|`) that some tools add. The app loads every file when it starts, and doesn't start when it finds one it can't read. In local development, edited files are picked up on the next request that passes `SetLocale`.

`AppConfig.locale` (default `"en"`, editable at runtime via the `"app.locale"` setting) is the default language, the one used when nothing else matches. If it isn't English and you also want to offer English, add a `locales/en/LC_MESSAGES/` folder with only a `.gitkeep` file, because Git doesn't store empty folders.

## Translating text

```python
from karu.i18n import gettext as _
from karu.i18n import gettext_noop, ngettext, pgettext

STATUSES = {"paid": gettext_noop("Paid"), "open": gettext_noop("Open")}


def summary(name: str, count: int, status: str) -> list[str]:
    return [
        _("Hello {name}", name=name),
        ngettext("{n} order", "{n} orders", count),
        pgettext("door", "Open"),
        _(STATUSES[status]),
    ]
```

- **Placeholders** are `{name}` with the values as keyword arguments. Don't use an f-string: `i18n:extract` needs the text itself, and warns when it can't read it. A placeholder can't reach into its value, so a translation can't read attributes.
- **`ngettext(singular, plural, n)`** picks the right form for the language, which can have one to six of them (Spanish has three: the extra one is for round millions), and fills in `{n}`.
- **`pgettext(context, text)`** keeps apart equal texts that need different translations. `npgettext` combines both.
- **`gettext_noop(text)`** marks a constant. Module-level code runs before there is a language, so translate it where you use it.

Jinja templates have the same functions as globals, plus `locale()` and `text_direction()`: `<html lang="{{ locale() }}" dir="{{ text_direction() }}">` and `{{ _("Hello {name}", name=user.name) }}`. The result is escaped as usual. Don't translate in a `{% set %}` at the top of a file that others `{% import %}`: Jinja runs it once and keeps the first visitor's language. Translate inside the macro instead.

## Right to left

`text_direction()`, in a template or from `karu.i18n` in Python, gives `"rtl"` for languages such as Arabic, Hebrew and Persian, and `"ltr"` otherwise. `karu new` apps set it on `<html>`, and React apps keep `lang` and `dir` in step after visits that don't reload the page (`resources/js/lib/language.ts`). `useI18n().dir` has the same value. In your styles, say start and end rather than left and right, such as Tailwind's `ms-4` and `text-start`, and flip arrows with `rtl:rotate-180`.

## Which language is used

`SetLocale` takes the first one the app has:

1. `preferred_locale` on the signed-in user, an attribute or a method, if `SetLocale` runs after the middleware that signs the user in
2. the language saved with `remember_locale(request, "es")`, which the session keeps
3. the browser's `Accept-Language` header
4. the `"app.locale"` runtime setting (defaulting to `AppConfig.locale`)

Responses get `Vary: Cookie, Accept-Language`, so that a cache never shows a page in someone else's language.

A language picker is a small handler:

```python
from contextlib import suppress

from karu import inertia
from karu.i18n import remember_locale
from karu.web import Request, Response, back


async def update(request: Request) -> Response:
    with suppress(ValueError):  # not a language of this app
        remember_locale(request, str(await request.input("locale", "")))
    return inertia.location(back(request).headers["location"], request=request)
```

`inertia.location()` reloads the whole page, so `<html lang>` changes too. If your users have a `preferred_locale`, save the choice there as well, because it comes first.

New apps register `router.fallback()` inside the web routes group, so "page not found" uses the language saved in the session. A 405, and an unknown API address, skip the route middleware. New apps therefore also add `SetLocale()` with `stacks.global_.append(...)` in `Options(middleware=...)`; these answers use the browser's language.

`current_locale()` returns the current language, and `set_locale("es")` changes it for the rest of the request, job or command. `use_locale("es")` changes it inside a `with` block only, without affecting other tasks of the same request. It ignores `None` and languages the app doesn't have, so you can pass a saved preference as it is.

## Dates and numbers

Templates have filters that write a value the way the current language does, with [Babel](https://babel.pocoo.org) (in `karu[i18n]`):

```jinja
{{ post.published_at|dateformat("long") }}   {# 2. März 2026 #}
{{ post.published_at|datetimeformat }}       {# 02.03.2026, 00:30:00 #}
{{ post.published_at|timeformat("short") }}  {# 00:30 #}
{{ order.total|currencyformat("EUR") }}      {# 1.234,50 € #}
{{ stats.views|decimalformat }}              {# 12.345 #}
{{ stats.share|percentformat }}              {# 25 %, for 0.25 #}
```

In Python, `karu.i18n` has the same as `format_date`, `format_datetime`, `format_time`, `format_currency`, `format_decimal` and `format_percent`. Moments are shown in `AppConfig.timezone`, and a naive `datetime` is read as UTC. A missing value such as `None` raises instead of being formatted, so write `{% if post.published_at %}` around optional ones. `karu.number` doesn't depend on the language, and neither does the filter `{{ post.published_at|strftime("%Y-%m-%d %H:%M") }}`, which shows a moment in the app's timezone without Babel. A moment that the timezone would move past the year 9999, such as an end date that stands for "never", is shown in the time zone it has, which is UTC for one from a model.

## Jobs, emails and notifications

- A queued job runs in the language that was active when it was dispatched. Background work keeps the language of its request.
- Scheduled tasks, commands and workflows start in `AppConfig.locale`. A workflow can be resumed by someone else, days later, so put the language in its payload and wrap the texts in `use_locale`.
- Notifications, password reset and email verification messages use the recipient's `preferred_locale`. For other mail, wrap the send:

```python
from karu import mail
from karu.i18n import gettext as _
from karu.i18n import preferred_locale, use_locale


async def send_welcome(user) -> None:
    with use_locale(preferred_locale(user)):
        await mail.send(mail.Email().to(user.email).subject(_("Welcome")).view("mail/welcome"))
```

## Validation and errors

Karu's rules, Pydantic's messages and HTTP error texts are translated from the `karu` file. `i18n:check` only mentions the ones without a translation, because many never appear in a given app.

Translate your own texts as usual: `raise ValueError(_("Title is required."))` in a validator, and `labels()` for field names. Error messages in logs stay in English.

## React

Every page receives the `i18n` prop with the messages of `frontend.po`. The browser keeps it, so it's sent once per language. `useI18n` from `resources/js/hooks/useI18n.ts` reads it:

```tsx
import { useI18n } from "../hooks/useI18n";

export default function Orders({ count, name }: { count: number; name: string }) {
  const { _, ngettext, locale } = useI18n();
  return (
    <>
      <h1>{_("Hello {name}", { name })}</h1>
      <p>{ngettext("{n} order", "{n} orders", count)}</p>
      <time>{new Intl.DateTimeFormat(locale).format(new Date())}</time>
    </>
  );
}
```

For dates from the server, `karu new` apps have `<DateTime value={post.created_at} />` (`resources/js/components/DateTime.tsx`). It shows them in the reader's language. A time is shown in `AppConfig.timezone`, the zone that [forms are read in](validation-and-security.md#how-validation-runs), with the name of the zone. `zone="reader"` shows it in the zone of the reader's device instead. The app shares the zone as the `app_timezone` prop (`app/middleware.py`).

Say the zone next to a `datetime-local` input too, with `useTimeZone()` from the same file. The `TextField` of an app with `--auth` does that itself.

In React, use the browser's `Intl` for dates, numbers and currencies. Everything in `frontend.po` is visible to visitors, so don't put private text there.

## Packages

A `Package` can bring its own translations with `registrar.translations(path)`, where `path` is a folder like `locales/` that holds `messages.po` files. The app's own translations win: add an entry with the same text to your `messages.po` to override one. A package never adds a language to the app.

## Testing

Send a language like a browser does, and keep translations complete:

```python
from karu.testing import TestClient, assert_translations_complete


async def test_home_in_spanish(client: TestClient) -> None:
    page = await client.get("/", headers={"Accept-Language": "es"})
    page.assert_see("Hola")


def test_translations_are_complete(client: TestClient) -> None:
    assert_translations_complete(client.app)
```
