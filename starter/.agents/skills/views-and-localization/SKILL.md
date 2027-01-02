---
name: views-and-localization
description: Render sync Jinja2 views, SSR forms, static public assets, SEO head tags and JSON-LD, and gettext localization (karu.i18n) across Python, Jinja, and React.
---

# Views, Head Tags & Localization (`karu.view`, `karu.head`, `karu.i18n`)

Locate the bundled guides for complete details:

```bash
uv run python main.py docs:search "SetLocale"
uv run python -c "from karu.docs import read_doc; print(read_doc('localization.md'))"
```

Read `frontend-and-inertia.md`, `theming.md` (`custom-theme.md` for a look of your own) and `localization.md` in `karu.docs`.

## Sync Jinja2 Views (`karu.view`)

Karu renders Jinja2 synchronously (`enable_async=False`) via `app.views` (`ViewEngine`) and `karu.view.view(name, data=None, *, status=200)`:

- Built-in request-scoped template globals: `csrf_token()`, `csrf_field()`, `method_field(verb)`, `old(key, default="")`, `flash(key, default=None)`, `errors(bag="default")`, `error(key, bag="default")`, `route(name, *params, **named)`, `route_path(name, *params, **named)`, `auth_user(cls=None)`, `vendor_asset(ns, path)`, `head`, `locale()`, `text_direction()`, `_` / `gettext`, `ngettext`, `pgettext`, `npgettext`.
- Embed JSON safely in `<script>` or single-quoted attributes with `{{ state|json }}` (never add `|safe`; refuses `SecretStr` and escapes `<`, `>`, `&`, `'`).
- Custom HTML error templates: place `errors/<status>.html` or `errors/<N>xx.html` in `VIEWS_PATH` (default `resources/views`). Unmatched 404s and global errors run outside `stacks.web`, so omit CSRF forms inside error views. The view gets `status`, `message`, `reason`, `retry_url` (set for some 419 and 429 pages; link it as "Try again") and `exception`.
- Customize Jinja filters/globals via `Options(configure_views=fn)`.
- Serve plain static files safely from `public/` via `karu.web.public_asset_handler(PUBLIC_ROOT)` (defaults to `allow_prefixes=("css/", "js/", "images/", "fonts/")`, blocks dotfiles, adds `nosniff` and sandbox CSP).
- Publish package templates and vendor assets with `uv run python main.py vendor:publish [--namespace=<ns>] [--force]`.

## Brand and Theme (`karu.brand`)

Set the brand once with `Options(brand=Brand(name=..., tokens=ThemeTokens(...)))`, link `{{ theme_stylesheet() }}` in the layout, and use the `--karu-*` variables in your CSS (`var(--karu-accent)`).

### Rules for Every Page You Design

- **Mobile-first layout:** write base styles for phones and scale up with `min-width` media queries (never desktop-only layouts or `max-width`-only retrofits). Include `<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">` (or `initial-scale=1`), keep zero horizontal overflow at `390×844` and `320×640`, and wrap or scroll wide tables, toolbars, and code blocks within their container.
- Take colors from the tokens, by their job: `accent` for links and the one main button, `danger` for errors and deleting, `ink-muted` for less important text. Never write color values in a template or component. In a `--jinja` app, a button that isn't the main one takes `class="quiet"` (or `secondary`), and one that deletes `class="danger"`.
- In a `--jinja` app, link a file of `public/` with `{{ asset('css/app.css') }}`, never by its plain address, so a deploy shows at once.
- Give `accent` a `ColorPair` and set `on_accent` with it. Test that `karu.brand.contrast_problems(tokens)` is empty. Text needs 4.5:1, field borders and focus outlines 3:1. Colors Karu calculates, such as an unset `field_border`, aren't checked.
- Give every field a visible `<label>`, 16px text on phones, and the `field-border` color. Show its error next to it with `aria-invalid` and `aria-describedby`, and keep what was typed.
- Never show a state by color alone, and never remove the focus outline without a new one of at least 2px.
- Main controls are at least 44px high, phones get a margin at the edges (`>= 16px`), and spacing uses logical sides (`margin-inline-start`, `ms-4`) for right-to-left languages.

## Installable App (`karu.pwa`)

`Options(pwa=PWA())` in `app/bootstrap.py` and `{{ pwa_head() }}` in the `<head>` of each layout, after `head()` and in place of your own icon links. A layout without `head()` calls `pwa_head(brand=brand)`, which writes the brand's icons too. Signed-in pages are never stored on the device. Mark elements `hidden` with `data-pwa-install`, `data-pwa-install-help` or `data-pwa-offline`. Read `pwa.md` in `karu.docs`.

## SEO Head Tags & JSON-LD (`karu.head`)

Build escaped `<head>` metadata with `Head` (`title`, `description`, `canonical`, `robots`, `og`, `twitter`, `theme_color`, `icon`, `preload`, `feed`, `image`, `link`, `paginated`, `json_ld`, `error`):

```python
from karu.head import Head, jsonld

page_head = (
    Head()
    .title("Pricing")
    .description("Simple plans for growing teams.")
    .canonical("https://example.com/pricing")
    .json_ld(jsonld.organization(name="Acme", url="https://example.com"))
)
```

- Pass `head=page_head` to `inertia.render(...)` (printed by `{{ inertia_head }}` with `serverHead: true`) or pass `{"page_head": page_head}` to `view(...)` (printed by `{{ page_head.render() }}`) — do not name the template variable `head`, which would shadow the `head()` Jinja global used in `layouts/base.html`.
- Open Graph & pagination links: `Head().og("type", "article")` and `Head().paginated(page, lambda n: f"/articles?page={n}")`.
- `karu.head.jsonld` helpers: `organization`, `website`, `article`, `breadcrumb_list`, `event`, `faq_page`, `product`.
- `karu.head.rss()` / `atom()` emit `<link rel="alternate">` discovery tags only, not XML feeds.

## Localization (`karu.i18n`)

Requires `karu[i18n]` (`babel`). Point `Options(locales_path="locales")` at your catalogs and put `SetLocale()` on your web stack *after* `StartSession()` and auth middleware (and optionally on `stacks.global_` so 405s/API errors also honor `Accept-Language`).

### Marking Text

```python
from karu.i18n import gettext as _
from karu.i18n import gettext_noop, ngettext, pgettext

STATUSES = {"open": gettext_noop("Open"), "closed": gettext_noop("Closed")}

msg = _("Hello {name}", name=user.name)
items = ngettext("{n} item", "{n} items", count)
label = pgettext("door", "Open")
```

- Always pass a string literal to `_()` / `ngettext()` / `pgettext()` — never an f-string or template string with interpolated values.
- Use `gettext_noop("...")` for module-level constants, then `_()` when rendering.
- In React, use `useI18n()` from `resources/js/hooks/useI18n.ts`: `const { _, ngettext, locale, dir } = useI18n();`.
- Change visitor locale with `remember_locale(request, "es")`; temporarily switch locale for mail/background work with `with use_locale(preferred_locale(user)):`.
- Locale precedence in `SetLocale`: `user.preferred_locale` -> session (`remember_locale`) -> `Accept-Language` -> `APP_LOCALE` (`"en"`).
- RTL support: set `<html lang="{{ locale() }}" dir="{{ text_direction() }}">` and use logical CSS (`ms-4`, `text-start`).

### Formatting Dates & Numbers

- Without Babel: `{{ booking.starts_at|strftime("%d.%m.%Y %H:%M") }}` shows a moment in `AppConfig.timezone`. Never call `.strftime()` on it in a template: stored times are UTC.
- With `karu[i18n]`, in the reader's language: `|dateformat`, `|datetimeformat`, `|timeformat`, `|currencyformat("EUR")`, `|decimalformat`, `|percentformat`.
- Python helpers in `karu.i18n`: `format_date`, `format_datetime`, `format_time`, `format_currency`, `format_decimal`, `format_percent`.

### Extraction, Verification & Tests

```bash
uv run python main.py i18n:extract es   # create or update locales/es/LC_MESSAGES/*.po
uv run python main.py i18n:extract      # update all existing locales
uv run python main.py i18n:check        # fail on missing translations or bad placeholders
```

In tests, assert full catalog coverage with `assert_translations_complete(client.app)` from `karu.testing`.
