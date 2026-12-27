# karu-content

Multi-type content collections, visual Page Builder + Markdown authoring, RSS/Atom feeds, and a self-hosted newsletter for [Karu](https://github.com/antosubash/karu) apps.

Built directly on [`karu-pages`](https://github.com/antosubash/karu/tree/main/packages/karu-pages), every entry can be authored either in **Markdown** (in the studio or synced from `.md` files with YAML/TOML frontmatter) or visually with **inline Page Builder blocks**. It needs no frontend build step, so it works in any Karu app out of the box.

## Add it to an app

```bash
uv add karu-content
```

Register `ContentPackage` in `app/bootstrap.py` with your content collections (for example `articles`, `news`, `assets`, or any custom type):

```python
from pathlib import Path
from karu import Options
from karu.auth import ModelUsers
from karu_content import Collection, ContentPackage, Field, anyone

Options(
    packages=(
        ContentPackage(
            can_edit=anyone,  # or lambda user: user.is_staff, or an Ability
            collections=(
                Collection(slug="articles", label="Articles", path="/articles"),
                Collection(slug="news", label="News", path="/news"),
                Collection(
                    slug="assets",
                    label="Assets",
                    path="/assets",
                    fields=(
                        Field("download_url", "Download URL", kind="url"),
                        Field("file_size", "File Size", kind="text"),
                        Field(
                            "license",
                            "License",
                            kind="select",
                            options=(("mit", "MIT"), ("cc-by", "CC-BY")),
                        ),
                    ),
                ),
            ),
            content_dir=Path("content"),
        ),
    ),
    users=ModelUsers(User),
)
```

`can_edit` says who may write. With karu-admin, `can_edit=karu_admin.is_member` lets in whoever `admin:grant` let in, so you need no column of your own.

The names of collections and fields, `singular`, `description`, `placeholder` and the labels of select options are translated where they are shown. In an app with more languages, mark them with `gettext_noop` from `karu.i18n`, as in `label=gettext_noop("City guides")`, run `i18n:extract` and translate them.

Run migrations to create the tables:

```bash
python main.py migrate
```

Open `/content-studio` to manage entries, tags, newsletter issues, and subscribers. `ContentPackage` automatically bundles `PagesPackage` via `r.packages(...)` if your app hasn't registered it already, and registers two Page Builder components (`content-feed` and `newsletter-signup`) into the palette. The one it bundles lets in whoever `can_edit` here lets in. For other options or another rule, list your own `PagesPackage` **before** `ContentPackage`; listed after it, the app doesn't start.

In an app with [`Options(pwa=PWA())`](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/pwa.md), the studio and the public pages are part of the installed app.

One network gets 20 attempts to sign in to the studio a minute, and 5 for one account. Behind a proxy, set `TRUSTED_PROXIES`, or all visitors count as one network.

## Saving

Every button beside an entry (**Preview**, **Publish**, **Unpublish**, **Save snapshot**, **Send as Newsletter**, the visual page builder) and **Preview & Send** beside a newsletter issue save the form first. The studio warns before you leave a page with unsaved changes. **Unpublish** takes the entry offline even when a field can't be saved.

What you type in an entry or issue form is also kept in this browser until it is saved. If your session has ended when you save, the studio keeps the form open: sign in again in a new tab and press the button again. After a closed tab or a crash, the form offers to restore your changes.

Deleting an entry, an issue, a tag or a subscriber asks first.

**Preview** shows an entry that isn't published on its public page, to signed-in editors only. There is no link to share it with others.

## Scheduling

A draft with a **Schedule publish** date and time is published at that moment, read in `APP_TIMEZONE`. The studio shows it as "Scheduled for ...". The studio refuses a date or a cover address that it can't read, and says so at the field. To publish them, run `schedule:work` with `karu[schedule]` installed, or run `content:schedule-run` every minute from your own scheduler. In a `.md` file, a `publish_at` without an offset is UTC.

## Public pages

A collection with `path="/articles"` lists its published entries at `/articles`, shows one at `/articles/{slug}`, and, unless you set `feeds=False`, has feeds at `/articles/rss.xml` and `/articles/atom.xml`.

Article, list and newsletter pages use the app's brand (`Options(brand=...)`) for colors, corners, fonts and the logo. Once the [Page Builder](https://github.com/antosubash/karu/tree/main/packages/karu-pages) has a site header or footer (the synced sections `site-header` and `site-footer`, or a default header or footer), these pages show it too, in place of their own header with the collections. Put the links to your collections in its menu.

An entry page is in the language of the entry, and links its translations (the entries with the same slug). Lists, feeds and the Content Feed block show one language: the reader's, or the default one while the collection has nothing in theirs. `?locale=` asks a list or feed for another.

Published entries and their lists are in the page builder's sitemap, `/pages/sitemap.xml`, unless `PagesPackage` has it turned off.

A page of an entry names the editor who wrote it. For a collection with a byline field of its own, turn that off with `Collection(..., show_author=False)`.

The video block plays from the hosts in `PagesPackage(allowed_embed_hosts=...)`: YouTube, Vimeo and Loom unless you set it. To change the list, register your own `PagesPackage` before `ContentPackage`.

To link to an entry from a custom block or a page of your own, `entry_url("articles", "lisbon", locale=ctx.locale)` from `karu_content` gives its path in that language.

## Authoring modes

1. **Markdown in Studio:** Write Markdown with headings, fenced code blocks, lists, blockquotes, links, pictures, tables, and emphasis (CommonMark with tables, without indented code blocks, underlined headings and `[name]: address` references). All the tables of one text can have 5,000 cells together; past that, a table is shown as text. HTML in the text is shown as text, and addresses of links and pictures are checked. **Insert picture** picks or uploads a picture of the page builder's media library. It is there when pages have a `public_path` and the editor may use the builder. Deleting a picture in the builder breaks the articles that show it.
2. **Visual Page Builder & Forms:** Click **Open Visual Page Builder** on any entry to edit its `blocks` inline using `karu-pages`'s drag-and-drop studio — including live `form` blocks (standalone `forms` collections or embedded forms in any entry) whose submissions flow into Page Builder's Submissions dashboard.
3. **Markdown files (`.md`):** Place files under `content/<collection>/<slug>.md` with YAML (`---`) or TOML (`+++`) frontmatter and run:

```bash
python main.py content:sync
python main.py content:sync --prune
```

`title`, `slug`, `locale`, `summary`, `cover_image`, `author`, `status`, `published_at`, `publish_at` and `tags` are top-level keys. The custom fields of the collection go under `fields:` (in TOML, a `[fields]` table):

```yaml
---
title: Harvest report
status: published
fields:
  byline: A. Writer
---
```

A file whose fields don't fit is not synced. The command names it with the reason, counts it under `errors`, and exits with status 1.

Links to files outside the content directory are skipped with an error, and so are files that can't be read or parsed. `--prune` keeps their entries, and all those of a directory that can't be read or is a link.

## Languages

An entry has a **Language**, a code such as `en`, `es` or `pt-BR`. A new one gets `ContentPackage(default_locale=...)`. **Add a translation** on an entry starts a copy under the same slug. Entries of one collection with the same slug are translations of each other, as pages with one slug are in the page builder, so changing the slug of one unlinks it. In a `.md` file, `locale:` names the language, and `slug:` links it to the others.

A newsletter made from an entry is in the entry's language, when the app has that language. Subscribers have none, so every issue goes to all of them.

## Addresses

Entry and tag slugs hold the letters and digits of any script, so an Arabic title needs no Latin slug. Latin accents are dropped as before. The studio's tags field also splits at Arabic and East Asian commas.

When the slug or language of a published entry changes, in the studio, by a sync or by a restore, its old address redirects to the new one. After upgrading, run `migrate`, which adds the table for this.

## Snapshots, rollback & caching

- **Automatic snapshots:** Every Studio edit, visual block save, publish, unpublish, delete, and Markdown sync (`before_sync` batch) automatically captures a point-in-time snapshot (including Markdown, blocks, custom fields, and tags), capped per entry by `max_snapshots_per_entry` (default `50`). Restore any revision or roll back a full batch from `/content-studio/snapshots`, the Page Builder **History** tab, or the CLI.
- **Restoring and publishing:** A restore never takes a live entry offline. Restored onto a live entry, any revision is shown to readers at once, also one saved while it was a draft. An entry that is offline or deleted gets the status the revision had, so one saved while it was live is live again. Unpublishing cancels a planned publication, and a restored plan only counts if its moment is still ahead.
- **Public SSR caching:** Public entry pages, collection indexes, tag filters, and RSS/Atom feeds are cached in `karu.cache` (`cache_ttl=300` by default; `0` disables) with weak `ETag` / `304 Not Modified` support and O(1) generation invalidation on every write, also of synced sections. An entry that shows a component with `cache=False` is not kept.

## Newsletter

In the studio, **Send me a test** mails an issue to your own address as readers will get it, with the unsubscribe link leading back to the studio. **Send** asks once more, with the number of readers, before anything goes out.

- **Public signup** at `POST /newsletter/subscribe` with per-network throttling, honeypot field, same-origin check, and anti-enumeration. The address is stored and mailed in the background, after the answer.
- **Double opt-in** (default `require_double_opt_in=True`): sends a 48-hour signed confirmation link with a scanner-safe `GET` confirmation page and `POST` submit. An address gets at most three of these mails a day, however often it is signed up.
- **One-click unsubscribe:** Every newsletter issue includes signed `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` headers (RFC 8058).
- **Queued idempotent delivery:** Dispatching an issue creates unique `(issue_id, subscriber_id)` delivery rows and runs `content.send_newsletter_issue` on `karu.queue`. Each job sends mails for about 30 seconds and then queues the next one, so an issue can have any number of subscribers and other jobs get their turn. `QUEUE_TIMEOUT` doesn't apply to it.
- **No mail twice:** A delivery that fails, takes longer than 60 seconds or is interrupted counts as `failed` and is not sent again, because the mail may have arrived. If a worker is killed, the mail it was sending counts as failed after five minutes, and the issue then ends.
- **Queue driver:** Use `QUEUE_DRIVER=database` or `redis` and run `queue:work`. The default `sync` driver sends the whole issue during the request, for at most an hour, and doesn't go on after a restart. If an issue stays `sending`, because its job failed for good or was lost, continue it with `queue:retry` or by dispatching `send_newsletter_issue(issue_id)` again. On `sync`, nothing looks again on its own: if the issue is still `sending` afterwards, dispatch it once more after five minutes.

## Events

`EntryPublished`, `EntryUnpublished`, `EntryUpdated` (a stored entry changed, also a draft), `EntryDeleted`, `EntriesSynced`, `ContentSnapshotRestored`, `SubscriberConfirmed`, `SubscriberUnsubscribed` and `NewsletterSent` are dispatched through the app's events. To keep a search index or another copy current, listen to the first four, and read the entry by its id to see whether it is published.

## CLI commands

| Command | What it does |
| --- | --- |
| `content:sync [path] [--prune]` | Sync `.md` files with frontmatter into `content_entries` |
| `content:entries` | List all content entries |
| `content:publish <collection> <slug> [--locale]` | Publish a draft entry |
| `content:schedule-run` | Publish all due scheduled entries |
| `content:snapshots [--collection] [--slug] [--batch]` | List stored content snapshots |
| `content:snapshot [collection/slug] [--note]` | Create a manual snapshot for one entry or all entries |
| `content:rollback <snapshot_id \| batch_id>` | Restore a snapshot or roll back an entire batch |
| `content:subscribers` | List newsletter subscribers |
| `content:send-issue <issue_id>` | Queue a draft newsletter issue for delivery |
