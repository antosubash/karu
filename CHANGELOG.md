# Changelog

All notable changes to **Karu** are documented in this file. That includes the `karu-admin`, `karu-pages` and `karu-teams` packages, which share the same version.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Installable apps (`karu.pwa`):** `Options(pwa=PWA())` with `{{ pwa_head() }}` in the layout makes an app installable: a web app manifest in the language of the page, icons drawn from the brand, a service worker and an offline page. Only `immutable` and `public` responses are kept on the device, never the pages of signed-in users. `data-pwa-install`, `data-pwa-share` and `data-pwa-offline` add controls without a script of your own. New apps from `karu new` and the starter have it on, with an install button, the steps for an iPhone and a notice when there is no connection; `--api` apps and existing apps are unchanged. The pages of `karu-admin`, `karu-teams`, `karu-pages` and `karu-content` join the installed app when the app sets `pwa`. In layouts of your own, `pwa_head()` takes `brand=` and `language=`. See the new guide "Installable Apps".
- **Forms that wait for a connection (`karu.pwa`):** a form with `data-pwa-queue`, or one that a script gives to `karuPwa.queue()`, is kept on the device when the server can't be reached, and sent when it answers again. It is sent only while the same user is signed in, with a fresh CSRF token, and deleted when that user logs out. The new middleware `OncePerSubmission()` handles a form once, also when the browser has to send it twice; new apps have it. Forms with passwords, files or card numbers are never kept.
- **Sharing into the app (`karu.pwa`):** `PWA(share_target=ShareTarget("/share", files=("image/*",)))` puts an installed app in the share menu of the device. Your page gets text and links in its query, and files in `<input type="file" data-pwa-shared-files>` or from `karuPwa.sharedFiles()`.
- **Push notifications (`karu[push]`):** a notification with `via()` `"push"` and `Notification.to_push()`, which returns a `PushMessage`, reaches the browsers and installed apps of a user, also when they are closed. `PWA(push="/push-subscriptions")`, `push_subscriptions_migration()` and the handlers in `karu.pwa.push_subscriptions` turn it on, and a button with `data-pwa-push` lets people choose. The keys come from `APP_KEY`, the addresses of devices are encrypted, and a logout or a new password deletes them. `app.push` stores and forgets devices, and `client.fake_push()` records messages in tests. `contract_notification_channel` now also calls the `prepare_queued()` of channels that have one and checks that the result is JSON. See "Installable Apps".
- **HTTP client:** `public_only(hide_urls=True)` keeps the path and query of addresses that are secrets out of the logs of `httpx2`.
- **Auth:** `ModelUsers.find_by_ids(user_ids)` loads multiple users in chunked primary-key batches.
- **Benchmarks:** added `benchmarks/admin_cpu.py`, `benchmarks/teams_cpu.py`, and `benchmarks/scaling_cpu.py` covering `karu-admin`, `karu-teams`, large route tables, and large database tables.
- **Logs:** a warning line for a failed login, for a login refused by the attempt limit and for the first request of a window that `Throttle` answers with `429`. See "Security Events" in the deployment guide.

### Changed

- **Page builder:** links to shared previews made before this version stop working. Share the page again.
- **Page builder:** the content of a page, its header and its footer each render at most 2,000 blocks and about 5 MB of HTML. The rest is left out, with a warning in the log, and synced sections nest up to 20 levels.
- **Page builder:** canonical addresses, `og:url` and the sitemap use `APP_URL`, whichever host was asked for. Check that it is right in production.
- **Dependencies:** Karu needs `python-multipart>=0.0.31`, and `karu[mail]` needs `aiosmtplib>=5.1.2`.
- **CLI:** new apps keep every env file except `.env.example` out of git. Add `*.env`, `.env.*`, `.envrc` and `!.env.example` to the `.gitignore` of older apps.
- **Admin, page builder and content studio:** their sign-in pages take 20 attempts a minute from one network. Behind a proxy, set `TRUSTED_PROXIES`, or all visitors count as one.
- **Content:** an address gets at most three newsletter confirmation mails a day, and the public signup stores and mails it in the background, after the answer. `subscribe()` raises `ValueError` for an invalid address.
- **Content:** `karu_content.caching.current_generation()` returns two counters, and `put_cached_payload()` takes the `generation` from before the content was read.
- **Database:** new SQLite tables made with `t.id()` never give the id of a deleted row to a new one, as on PostgreSQL. Existing tables stay as they are. To change one, declare its id again in a migration: `await s.alter("posts", lambda t: t.id().change())`.
- **Search:** a second `where()` on the same field with another value raises `ValueError` instead of replacing the first one. The same value again is fine.
- **Database:** every PostgreSQL connection uses the session time zone UTC, so every stored moment can be read again. If your server, role or `DB_URL` sets another zone, this changes the result of raw SQL such as `now()::date`, of `where_date()` on a column with a time zone, of storing a date with a time zone in a column without one, and of storing or comparing text or a date without a time zone in a column with one. Name the zone where you need it: `(now() AT TIME ZONE 'Europe/Berlin')::date`. A migration that turns a `timestamp` column into `timestamp_tz` reads the stored values as UTC. If they are in another zone, name it, for example `change(using="starts_at AT TIME ZONE 'Europe/Berlin'")`.
- **Requests:** a JSON body with more than 200,000 values is answered with `413`. Raise it for a route with `Limits(max_values=...)`.
- **Performance:** `TrimStrings` and `ConvertEmptyStrings` are several times faster on large JSON bodies.
- **Admin:** columns with names such as `totp_seed`, `verification_code`, `two_factor_code`, `encryption_key` or `jwt` are left out unless `columns` lists them.
- **AI:** `ai.chat()` refuses a message with a file given by its address with a 422. Files sent inline, as `useChat` does, work as before. Pass `allow_remote_files=True` to accept addresses.

### Fixed

- **Requests:** a NUL character (`%00`) in a path or query is refused with a `400`, instead of a `500` when it reached a query on PostgreSQL. WebSocket handshakes with one are closed with `1008`.
