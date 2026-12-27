# karu-pages

A drag-and-drop visual page builder for [Karu](https://github.com/antosubash/karu) apps. It needs no frontend build step, so it works in any Karu app out of the box, including apps created with `karu new --api` or `karu new --jinja`.

## Add it to an app

```bash
uv add karu-pages
```

It has the same version as Karu and requires exactly that version, so upgrade the two together. Then turn it on:

```python
from karu import Options
from karu.auth import ModelUsers
from karu_pages import PagesPackage

Options(
    packages=(
        PagesPackage(
            can_edit=lambda user: user.is_staff,  # or an Ability
        ),
    ),
    users=ModelUsers(User),
)
```

`can_edit` gets the signed-in user. `is_staff` stands for a column of your own that no form can set. Whoever may edit can publish pages on your domain, add redirects and read what visitors sent through forms. `anyone` means every account, also one that just signed up, so use it only when nobody but your team can get an account. With karu-admin, `can_edit=karu_admin.is_member` lets in whoever `admin:grant` let in, so you need no column.

Run the migrations to create the page builder tables:

```bash
python main.py migrate
```

Open `/builder` to sign in and build pages. Published pages are served at `/pages/{slug}` by default; static pages ship zero client-side JavaScript, while pages containing interactive blocks (such as the built-in `map`) load their client runtime on demand.

> **Secure by default:** `can_edit` defaults to `no_one`, so nobody can open the builder until you pass a rule (a function such as `lambda user: user.is_staff`, or a Karu `Ability`). The app must configure `Options(users=ModelUsers(User))`. Install `karu[schedule]` if you want scheduled publish/unpublish timestamps processed automatically by `schedule:work` (otherwise run `pages:schedule-run` on your own cadence).

In an app with [`Options(pwa=PWA())`](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/pwa.md), the builder and the published pages are part of the installed app. A device keeps a published page to show without a connection only if its response is `public`.

## Features

- **Drag-and-drop visual studio:** Drag components from the categorized palette onto the canvas, reorder blocks, and nest blocks inside `Section` and `Columns` slots.
- **22 built-in responsive components:**
  - **Layout:** `section`, `columns` (2 or 3 columns), `divider`, `synced-block`, `site-menu`
  - **Navigation:** `navbar` (brand-aware responsive bar with 2-level `<details>` dropdowns & zero-JS mobile drawer), `languages` (links to the page's other languages), `footer` (multi-column navbars, bottom legal links, social links & `{year}`/`{brand}` copyright)
  - **Content:** `heading`, `text`, `richtext` (Markdown subset), `quote`, `faq` (zero-JS `<details>` accordion)
  - **Media:** `image` (with upload & media library), `video` (allowlisted YouTube/Vimeo/Loom/MP4), `map` (interactive slippy-tile map with OpenStreetMap / Humanitarian / Topographic / Offline grid / custom tiles, pan/zoom controls, and clickable markers)
  - **Marketing & Interactive:** `hero`, `button`, `cards`, `stats`, `cta`, `form` (rate-limited submissions + honeypot, see [Contact form](#contact-form))
- **Live studio controls:** Desktop / Tablet / Mobile viewport switcher, Undo / Redo (`Ctrl/Cmd+Z`), Layers hierarchy tree, settings panel for each block (including repeatable item lists), and draft Preview.
- **Draft & published lifecycle:** Draft pages stay private behind authentication; published pages render clean, light/dark-aware semantic HTML with SEO `<title>`, `<meta name="description">`, and OpenGraph tags. The canonical address, `og:url` and the sitemap use `APP_URL`, whichever host a visitor used.
- **Safe by design:** Strict Content Security Policy (no inline scripts), CSRF-protected editor endpoints, server-side block schema validation, URL scheme allowlisting (`http`, `https`, `mailto`, relative paths only), and Jinja2 autoescaping.

## The editor

- **Limited sign-ins:** One network gets 20 attempts to sign in a minute, and 5 for one account. Behind a proxy, set `TRUSTED_PROXIES`, or all visitors count as one network.
- **Unsaved work stays.** Changes are also kept in the browser's local storage until the server has them, apart for each signed-in person, and offered back after a reload. If the session ends, the editor asks you to sign in in a new tab and then retries.
- **Refused values** are shown on their block and field. A custom `Component` needs nothing for this: `min_value`, `max_value`, `required` and the other `Prop` rules are enough.
- **Synced sections** open in the same editor. They have no drafts: saving one changes every page that uses it. A section can show others, up to 20 levels deep. The content of a page renders at most 2,000 blocks and about 5 MB of HTML, and so do its header and its footer; what is beyond that is left out, with a warning in the log.
- **Admin panel:** when the app also adds `AdminPackage`, the builder's header links to it. Both use the app's session, so one sign-in covers both.
- **Small screens and keyboards:** on phones and tablets the components and settings open as sheets. Tab moves between blocks, Enter selects one, and Delete removes it.

## Add custom components

Register your own components with typed properties and either a Jinja2 template or a Python renderer. They appear automatically in the drag-and-drop palette, get their settings fields generated, and render live in the canvas:

```python
from karu_pages import BlockContext, Component, PagesPackage, Prop
from markupsafe import Markup


def render_callout(ctx: BlockContext) -> Markup:
    return Markup(
        '<aside class="callout callout-{tone}"><strong>{title}</strong><p>{body}</p></aside>'
    ).format(
        tone=ctx.props["tone"],
        title=ctx.props["title"],
        body=ctx.props["body"],
    )


Callout = Component(
    type="callout",
    label="Callout",
    category="Custom",
    icon="box",
    props=(
        Prop("title", "Title", kind="text", default="Heads up"),
        Prop("body", "Message", kind="textarea", default="Important note."),
        Prop(
            "tone",
            "Tone",
            kind="select",
            default="info",
            options=(("info", "Info"), ("warning", "Warning")),
        ),
    ),
    render=render_callout,
)

PagesPackage(
    can_edit=lambda user: user.is_staff,
    components=(Callout,),
)
```

To use a Jinja2 template instead of a Python callable, pass `template="blocks.callout"`. Templates receive `block_id`, `block_type`, `props`, `slots`, `editing`, `page_locale`, and `paragraphs`. Python `render` callables may also be `async def` so dynamic components (such as a recent-posts feed or live pricing table) can query the database directly with `from karu import db` and `async with db.session(read_only=True):`. Passing a custom component with the same `type` as a built-in replaces it.

`ctx.locale` (`page_locale` in a template) is the language of the page, so that a list of posts can show the ones in that language. Published pages are kept in the cache for `cache_ttl` seconds. A block whose content changes without the page being saved says `cache=False`, and pages with it are rendered for every request:

```python
LatestPosts = Component(type="latest-posts", label="Latest posts", render=render_posts, cache=False)
```

## Extend from other packages

Other Karu packages (and your app's `Options(register=...)` hook) can contribute components, vendor stylesheets, custom SVG palette icons, and starter page presets via `extend(r)` (which wraps Karu's `karu.builder(r, PageBuilder)`):

```python
from pathlib import Path
from karu import Registrar
from karu_pages import BlockContext, Component, Preset, Prop, extend
from markupsafe import Markup

_HERE = Path(__file__).parent


async def render_pricing(ctx: BlockContext) -> Markup:
    return Markup('<section class="billing-pricing"><h2>{}</h2></section>').format(
        ctx.props["heading"]
    )


PricingTable = Component(
    type="billing-pricing",
    label="Pricing table",
    category="Billing",
    icon="pricing",
    props=(Prop("heading", "Heading", default="Simple pricing"),),
    render=render_pricing,
)


class BillingPackage:
    def register(self, r: Registrar) -> None:
        r.vendor_assets("billing", _HERE / "assets")

        pages = extend(r)
        pages.component(PricingTable)
        pages.stylesheet("billing", "pricing.css")
        pages.icon("pricing", "M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6")
        pages.preset(
            Preset(
                name="pricing",
                label="Pricing page",
                description="Hero banner and live pricing tiers.",
                blocks=lambda: [{"type": "billing-pricing"}],
            )
        )
```

- **Order-independent:** `BillingPackage` works whether it is listed before or after `PagesPackage` in `Options(packages=...)`, and is completely harmless in apps that don't mount `PagesPackage`.
- **Conflict-safe:** Two packages registering the same component `type` fail fast at startup unless the override passes `replace=True`. Apps can also hide components with `extend(r).remove("faq")`.
- **Automatic stylesheets:** Every `pages.stylesheet(ns, path)` is loaded in both the drag-and-drop studio and published public pages under the same strict CSP.

Other addresses join the pages in `sitemap.xml` through a function, awaited each time the sitemap is asked for. List only what anyone may read:

```python
from karu import Registrar, require_app
from karu_pages import SitemapEntry, extend


async def product_addresses() -> list[SitemapEntry]:
    urls = require_app("products").urls
    return [
        SitemapEntry(urls.route_path("products.show", p.slug), p.updated_at)
        for p in await products_on_sale()
    ]


def register(r: Registrar) -> None:
    extend(r).sitemap(product_addresses)
```

A new block gets its texts in the language of the page when the app offers that language (`APP_LOCALE`, or a folder under `locales/`): `karu-pages` ships Spanish and Arabic ones, and other catalogs can add more. Every text default is looked up, so mark the ones of your own components with `gettext_noop`, and set `translate=False` on a prop whose default is a key.

## Client-side rendered components (maps, charts, interactive widgets)

Static pages ship **0 KB of JavaScript**. When a page includes a client-rendered component—like the built-in `map` or a third-party chart/calendar widget—`karu-pages` automatically loads its tiny `runtime.js` plus only the vendor scripts and stylesheets declared by the components used on that page (and always loads them inside the visual studio so dragging a widget onto the canvas mounts it live).

1. Emit a CSP-safe mount point with `client_mount(widget, props, block_id=...)` (available both in Python and inside Jinja2 block templates).
2. Attach `scripts=(VendorAsset("my_pkg", "widget.js"),)` and optional `stylesheets=(...)` to your `Component`.
3. Register the client mount/cleanup function in your vendor JS file:

```js
window.KaruPages.register("sparkline", (element, props, { blockId, editing }) => {
  const chart = mountSparkline(element, props);
  return () => chart.destroy(); // cleaned up automatically when the editor re-renders the block
});
```

You can also replace the built-in `map` component with another library (such as Leaflet or MapLibre GL JS) by registering your own `Component(type="map", ...)` with `extend(r).component(..., replace=True)` and your own vendor JS/CSS assets.

## Site header, menus & footers

Manage reusable 2-level navigation menus under `/builder/menus` and build named site headers and footers visually in the Studio under `/builder/chrome`:

- **Menus (`PageMenu`):** Localized link trees (keyed by `(locale, slug)`) supporting published page references (automatically resolving homepage `/` and omitting unpublished drafts on public pages), custom URLs, and 2-level dropdown sublinks.
- **Headers & footers (`SiteChrome`):** Named header and footer regions built from blocks (`navbar`, `footer`, `site-menu`, announcement sections, synced blocks, or custom package components) with one optional **Default** per `(locale, kind)`.
- **Synced-section fallback:** A synced section named `site-header` / `site-footer` (or `site-header-<locale>` / `site-footer-<locale>`) continues to work as the default header or footer whenever no default `SiteChrome` record exists for that locale.
- **Per-page flexibility:** In the Studio **Page** tab, each page can inherit the **Site default**, pick a specific named header or footer variant, or choose **None** to hide either region (for example on landing pages).
- **Multi-layer caching & SSR access:** Menus, headers, and footers are cached across three layers — a bounded per-`App` L1 in-process cache (clock-aware TTL and single-flight locking), shared L2 `karu.cache` (structured dicts + pre-rendered HTML under a dedicated `chrome_gen` generation separate from normal page edits), and full-page HTTP caching (`ETag` / `304`). Reuse the same cached chrome on your own Jinja or Inertia SSR routes (e.g. with `inertia.once(...)`):

```python
from karu_pages import get_menu, get_site_chrome, render_footer, render_header, render_menu

chrome = await get_site_chrome(current_path=request.path)
header_html = await render_header(current_path=request.path)
footer_html = await render_footer(current_path=request.path)
main_menu = await get_menu("main")
nav_html = await render_menu("main", current_path=request.path)
```

A custom `public_template` receives `site_header`, `site_footer`, and structured `site_chrome`.

## Sync between environments (dev → staging → prod) & automatic snapshots

Pages are exported into deterministic, Git-friendly JSON bundles keyed by `slug` (never database primary keys), so you can build pages locally or on staging and promote them cleanly to production:

```bash
# On local / dev:
python main.py pages:export pages-bundle.json --published-only

# On prod: preview exact diffs first (zero writes)
python main.py pages:import pages-bundle.json --dry-run

# On prod: import atomically (auto-snapshots every overwritten page under one batch ID)
python main.py pages:import pages-bundle.json --note "Spring launch sync"

# Need to undo that import? Roll back the whole batch in one command:
python main.py pages:rollback imp_20261225093500_a1b2c3d4
```

A bundle holds the pages (with their status, canonical URL, homepage mark, and header/footer selections), menus, headers & footers, synced sections, and images. An import gives the images new addresses in the app it goes into, and reuses an image that is already there. An export of selected pages carries only the chrome, menus, sections, and images those pages show. Bundles from older versions still import; they change neither the canonical URL, homepage, nor header/footer overrides when omitted.

An import only fills in a canonical URL where a page has none. A bundle marks at most one homepage per language. An import gives the mark but never just removes it, and moves it only for a page that goes live (never with `create_only`). With `--published-only`, pages are exported as visitors see them. A published page with unpublished edits counts as changed, also when those edits match the bundle, so that an import updates what visitors see. An import stores only the images of the entries it writes. It never deletes them again: if it fails, the next import of the bundle reuses them.

Redirects, form messages, snapshots and schedules are not in a bundle. A synced section has no drafts, so before an import replaces one it keeps the old one as a copy, and an import as drafts leaves existing sections, menus, and default live headers/footers alone. It also creates no `site-header` or `site-footer` section, which would show on live pages at once, and the report says which. A rollback brings back page content, not the sections or which page is the homepage. A snapshot of a published page keeps what visitors saw, so a restore never publishes unpublished edits. The web import is held to the app's upload limit (`max_upload_bytes` in the server settings), so import a site with many images with `pages:import`.

An import takes at most 500 pages, 500 synced sections, 1,000 images, 200 menus, 200 headers and footers, and 100 MB. **Check for problems** on the Import & export page lists the images that an export would leave out and what of it is over these limits, and `pages:export` warns about the same.

You can also run the full workflow from the web UI under `/builder/import` (**Import & export**, with file upload, a preview of the changes, and one-click confirm) and `/builder/snapshots` (**Snapshots**), or open the **History** tab inside the visual Studio.

**Automatic content protection:**
- Every save (`before_update`), publish/unpublish (`before_publish` / `before_unpublish`), deletion (`before_delete`), import overwrite (`before_import`), and rollback (`before_restore`) automatically records a point-in-time snapshot in `pages_snapshots` first.
- Restoring a snapshot always snapshots the current live state first, so even a rollback is reversible—and deleted pages can be restored cleanly with their history intact.
- A restore never takes a live page offline. A snapshot of a draft, or one made by an earlier version (which holds only one copy, usually the draft), comes back to a live page as unpublished changes, with the address and layout left as they are, and to any other page as a draft. The builder says which before you confirm. A planned publication stays planned, and publishes the draft as it is at that time.
- Use `--as-draft` (CLI) or **Import all as draft for review** (UI) to stage synced changes in production before making them live.

## Page addresses

A slug holds the letters and digits of any script, so a page titled `من نحن` gets `/pages/من-نحن`. Latin accents are dropped as before (`Café` becomes `cafe`). Slugs are stored in Unicode form NFC, and an address typed in another form finds the same page.

Renaming a published page redirects its old address. The **Redirects** screen adds others, from one page address to another, under `public_path`. It saves a redirect only to a page that exists, and says when it replaces one or when the target isn't published yet.

## Serve pages on your own routes

Set `public_path=None` to disable the built-in `/pages/{slug}` route and render published pages from your own handlers:

```python
from karu.web import Request, Response
from karu_pages import render_page


async def show_landing(request: Request) -> Response:
    return await render_page(request.path_value("slug"))
```

You can also embed blocks inside your own templates with `await render_blocks(page.blocks, locale=page.locale)`.

## Change the look

Published pages and the editor use the colors, corners, font and icons of the app's `Brand`, in light and dark mode. A section with the `dark` theme is always dark, and the cards, forms and buttons in it use the brand's dark colors.

To go further, add a stylesheet with `pages.stylesheet(...)`. The styles of the built-in blocks are in the CSS layer `karu-pages`, so a rule of your own that is not in a layer wins without a stronger selector:

```css
.kp-hero-title { font-weight: 500; }
```

Write your own components with the brand's properties, such as `var(--karu-accent)`. A template of your own (`public_template`) needs `<link rel="stylesheet" href="{{ theme_stylesheet() }}">` before `pages.css` to follow the brand.

## Options

| Option | Default | What it sets |
| --- | --- | --- |
| `can_edit` | `no_one` | Who may open the builder and edit pages: a function or an `Ability` |
| `editor_path` | `"/builder"` | URL prefix for the page builder studio |
| `public_path` | `"/pages"` | URL prefix for published pages (`None` disables built-in public routes) |
| `components` | `()` | Custom `Component` definitions added to the palette |
| `include_defaults` | `True` | Include the 22 built-in components |
| `public_template` | `"pages::public/page"` | Jinja2 template wrapping rendered blocks on public and preview pages |
| `max_snapshots_per_page` | `50` | Retention cap per page (`0` keeps all snapshots indefinitely) |
| `media_disk` | `None` | Karu storage disk name for uploaded images (`None` uses the app's default disk) |
| `max_upload_bytes` | `5242880` | Maximum uploaded image size in bytes (5 MB) |
| `cache_ttl` | `300` | Public page cache TTL in seconds via `karu.cache` (`0` disables caching). See below |
| `chrome_cache_ttl` | `None` | TTL in seconds for cached menus, headers, and footers (defaults to `max(cache_ttl, 3600)`, or `0` when `cache_ttl == 0`) |
| `default_locale` | `"en"` | Default locale tag for new pages and public fallback |
| `mount_homepage` | `False` | When `True`, serves the published page flagged `is_homepage=True` at `/`. Remove the app's own `/` route first: two routes for one address stop startup |
| `enable_sitemap` | `True` | Serves `{public_path}/sitemap.xml` for published indexable pages |
| `allowed_embed_hosts` | YouTube, Vimeo, Loom | HTTPS hostnames allowed for `video` iframe embeds and CSP `frame-src` |
| `per_page` | `25` | Default page size for paginated builder tables |
| `session` | `StartSession()` | Pass your app's `StartSession` if it uses a custom store or cookie settings |
| `form_throttle` | `Throttle(10, 600, ...)` | How often one network may send contact forms (`None` for no limit) |
| `form_notify` | `None` | Email address told about each contact form message |

**More than one process needs a shared cache.** With the default `CACHE_DRIVER=memory` each process keeps its own copy of the pages and menus. What `schedule:work`, a `pages:*` command or another web worker publishes doesn't reach a running server until its copy expires (`cache_ttl` for a page, `chrome_cache_ttl` for menus, headers and footers, an hour or more by default), or it restarts. Set `CACHE_DRIVER=database` (with `cache_migration()`) or `redis`, so that every process sees a change at once. `file` does too, but only for processes on one host that share `CACHE_PATH`.

Times scheduled in the builder are in `APP_TIMEZONE`, which the screen names, whatever zone the browser is in. A newly chosen time that passed more than two minutes ago is refused: publish or unpublish the page instead.

**Other languages.** Published pages with the same slug are versions of each other. With `mount_homepage`, the homepages of the languages are versions of each other instead, so mark each as the homepage. Such a page names its versions with `hreflang`, and the *Language links* block (in a page, or in the site header or footer) lets a reader switch. A draft is not a version, and a `noindex` page or one whose canonical URL points elsewhere is linked but not named with `hreflang`. A template of your own gets them as `alternates`.

## Contact form

A published page with a `form` block is the same for every visitor, like any other: it sets no cookie, and browsers and proxies can cache it. There is no CSRF token. Instead, a submission is refused (`403`) when the browser says that it comes from another website. Forms are sent to the built-in pages, so they need `public_path`; with `public_path=None` they go nowhere. A form on a route of your own that uses `render_page` is sent there too, and a refused one is shown on the built-in page, in `public_template`.

- A field that is wrong is marked, and what was typed stays.
- One network gets 10 attempts in 10 minutes, those with a mistake in a field included. Change it with `form_throttle=Throttle(5, 60, prefix="contact")`, or turn it off with `form_throttle=None`. Behind a proxy, set `TRUSTED_PROXIES`, or all visitors count as one.
- `form_notify="team@example.com"` mails each new message to that address, through your app's mailer and queue.
- A `public_template` of your own must load `pages.css`, which shows the success message. It can't use `csrf_field()`, as published pages have no session.

## CLI commands

| Command | What it does |
| --- | --- |
| `pages:list` | List all pages with their locale, slug, title, status, and block count |
| `pages:create <slug> [--title ...] [--locale ...] [--preset blank\|landing\|about] [--publish]` | Create a page from the command line |
| `pages:publish <slug> [--locale ...]` | Publish a page (auto-snapshots previous state) |
| `pages:unpublish <slug> [--locale ...]` | Return a page to draft status (auto-snapshots previous state) |
| `pages:export [output\|-] [--slug ...] [--published-only]` | Export pages to a portable JSON bundle file or stdout |
| `pages:import <file> [--mode upsert\|create_only\|update_only] [--as-draft] [--dry-run] [--note ...]` | Validate and import a JSON bundle atomically (auto-snapshots overwritten pages) |
| `pages:snapshots [--slug ...] [--batch ...] [--limit 30]` | List stored automatic and manual snapshots |
| `pages:snapshot [<slug> \| --all] [--locale ...] [--note ...]` | Capture a manual snapshot of one page or all pages |
| `pages:rollback <snapshot_id \| batch_id>` | Restore a single snapshot or roll back an entire import batch |
| `pages:schedule-run` | Publish or unpublish pages whose scheduled timestamp has arrived |

## Lifecycle events

Subscribe via `r.listen(...)` to react to page builder changes: `PageSaved`, `PagePublished`, `PageUnpublished`, `PageDeleted`, `PagesImported`, `SnapshotRestored`, `SyncedBlockSaved`, `MenuSaved`, `ChromeSaved`, and `FormSubmitted`.

## What it brings

- **Routes:** Builder routes under `editor_path` (all named `pages.*`, including Menus, Headers & Footers, Media, Synced Sections, Redirects, Form Submissions, Snapshots, and Sync/Import) and optional public routes under `public_path` (`{public_path}/{slug:path}`, `sitemap.xml`, signed `_preview/{page}`, `_media/{media}`, `_forms/{form_id}/{slug:path}`, plus optional `/` homepage).
- **Tables:** `pages`, `pages_snapshots`, `pages_redirects`, `pages_synced_blocks`, `pages_menus`, `pages_chrome`, `pages_media`, and `pages_form_submissions` (`pages_0001` through `pages_0005`).
- **Assets:** `pages.css`, `editor.css`, `editor.js`, `editor_safety.js`, `menu_editor.js`, `dashboard.js`, `runtime.js`, `map.css`, and `map.js`, served as versioned vendor assets under the `pages` namespace.
- **Languages:** English and Spanish (`locales/`). In an app that offers Arabic, the header, footer and contact form texts of published pages are in Arabic too.
