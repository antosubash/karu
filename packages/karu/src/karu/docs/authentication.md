# Build Login

`karu new --auth` makes an app that has sign-up, login, logout, email verification and password reset, with their pages and tests:

```bash
uvx karu new my-app --auth          # React pages
uvx karu new my-app --jinja --auth    # Jinja2 templates, without Node.js
```

The code is in your app, and is yours to change. An app without the flag starts without these pages, and can [get them later](#add-it-to-an-existing-app). The reference for each part is in [Validation and Security](validation-and-security.md#authentication--authorization-karuauth).

`--auth` isn't for an app made with `--api`, which has no sessions. Such an app signs requests in with [API tokens](validation-and-security.md#api-tokens).

## Try it

After the steps that `karu new` prints, open `/register`, sign up and follow the link in the mail.

- **Where the mails are.** With `APP_ENV=local` and the default `MAIL_MAILER=log`, the text of each mail, with its link, is printed where `serve` runs.
- **Where the links go.** They start with `APP_URL`. Set it to the address you browse, such as `http://localhost:8000`, or a link leads to a host where you aren't logged in.

## What is where

| File | What it does |
| --- | --- |
| `app/routes/auth.py` | The routes for guests and for signed-in users, each form with its own request limit |
| `app/handlers/registrations.py` | Sign up |
| `app/handlers/sessions.py` | Log in and out |
| `app/handlers/email_verifications.py` | Ask for the link in the mail, send it again, and take it |
| `app/handlers/password_resets.py` | Ask for a link, and set a new password |
| `app/handlers/dashboard.py` | The first page after login, where the installed app opens too: replace it with yours. With `--teams` it lists the user's teams |
| `app/actions/send_verification_link.py`, `app/actions/send_password_reset_link.py`, `app/actions/reset_password.py` | What the handlers share |
| `app/models/user.py` | The `User`, with the methods that email verification needs (`MustVerifyEmail`) |

`tests/feature/` has a test file for each handler. The pages are in `resources/js/pages/`, or in `resources/views/pages/` with `--jinja`. In a template, `auth_user()` is the signed-in user or `None`.

## Add pages for members

Put their routes in `_member_routes` in `app/routes/web.py`:

```python
def _member_routes(router: Router) -> None:
    """Pages for users with a verified address. Add yours here."""
    router.get("/dashboard", dashboard.index).name("dashboard")
    router.resource("notes", notes)
```

Put the page in the frame for users, and add its link there: `AppShell` in `resources/js/components/AppShell.tsx`, or `layouts/app.html` with `--jinja`. The links are a bar at the bottom of a phone, a rail of icons on a tablet and a sidebar on a desktop. A phone shows the bar from two links on, and it has room for four.

The group has two middleware. `Authenticate()` sends a guest to `/login`, and `RequireVerifiedEmail()` sends a user who hasn't verified yet to `/verify-email`. Leave the second one out if a page doesn't need a verified address. In a handler, `require_user(User)` from `karu.auth` is the signed-in user.

## How it behaves

**Sign up.** Forms and the model store the address in lower case, so `Unique(User)` compares what is stored. Two sign-ups with one address at the same moment end in the same message, not in an error page. The new account is signed in, and the mail holds a signed link that works for an hour.

**Log in.** `attempt_throttled()` counts failed tries for one address from one network, and takes as long for an unknown address as for a wrong password. `redirect_intended(request, "/dashboard")` goes to the page that `Authenticate()` turned the visitor away from.

**Log out.** The route is a `DELETE`, so that no link or image on another site can log a user out. Keep it that way.

**Verify the address.** The link only verifies the account that is signed in. It leads to the page that the visitor wanted before they signed up, or else to the dashboard. Someone who opens it in another browser is asked to log in, and then arrives back at the link. A changed or expired link is a 403.

**Reset the password.** The page answers the same for an address without an account. Sending the mail takes time, which would tell the two apart, so use a queue driver other than `sync` in production. A few milliseconds of difference remain, and the sign-up form says when an address is taken, as most do. A link works once, for an hour, and a new one replaces it. An address gets at most one a minute, whoever asks. A changed password ends every login of the account. A user who is still logged in goes to the dashboard instead of the form, so they log out first.

The token is in the query string of the link, because Karu's request log leaves that out. Don't move it into the path, and if a proxy in front of the app logs addresses, leave out the query of `/reset-password` there.

**Refuse a form yourself.** `validate_request()` keeps what the visitor typed. When a handler raises `ValidationError` on its own, pass the values that the form should show again, such as `old_input={"email": form.email}`. Passwords are never kept.

## Before you publish the app

- **Mail:** choose a mailer, see [Mail](integrations-and-io.md#mail-karumail).
- **Queue:** the default `QUEUE_DRIVER=sync` sends a queued mail during the request, so a mail server that fails also fails the request. The new account exists then, and its user can ask for the link again. In production use another driver and run `queue:work`. `QUEUE_DRIVER=database` needs `create_queue_tables(schema)` in a migration.
- **Sessions:** they live in a cookie by default and need no table. `SESSION_DRIVER=database` needs `create_sessions_table(schema)` in a migration.
- **Address:** set `APP_URL` to the public address.

## Add it to an existing app

Commit your work first. Then, in the app's folder, make the same app twice, without and with the login, and apply the difference to yours. Use the name of your app, and add `--jinja` if it was made with it:

```bash
uv run karu new my-app --no-git --dir=../login/without
uv run karu new my-app --no-git --dir=../login/with --auth
diff -ruN -x .env ../login/without/my-app ../login/with/my-app > ../login/auth.patch
patch -p4 < ../login/auth.patch
```

`patch` names every file that you changed too much for it, and writes the part that is left to a `.rej` file beside it. Make those few changes by hand. Then delete the `login` folder and check the result:

```bash
uv run ruff check --fix . && uv run ruff format .
uv run python main.py migrate
uv run pytest
```

A React app also needs `pnpm run types:check && pnpm run build`. If the check doesn't know `flash.status`, the app is older than these types: copy `resources/js/global.d.ts` and `resources/js/components/FlashBanner.tsx` from the new app.

An app made with `--jinja` gets the `users` table with this. If yours has users already, keep your model and add the three methods `auth_email()`, `has_verified_email()` and `mark_email_as_verified()` to it.

## Password confirmation

Protect sensitive routes with `RequirePassword()` from `karu.auth`. By default a confirmation lasts three hours (`within=timedelta(hours=3)`). Guests receive `401`, browser requests without a recent confirmation redirect to the route named `password.confirm` (saving `url.intended`), and JSON requests or apps without that route receive `423 Locked`. Verify the user's password in your confirmation handler with `await confirm_password(request, password)`. In tests, use `with client.password_confirmed():`.

## Two-factor authentication (TOTP)

Implement `TwoFactorAuthenticatable` (`two_factor_credentials()` and `two_factor_account()`) on your user model and store the encrypted credentials in a `two_factor_credentials` text column (handled atomically with compare-and-swap by `ModelUsers`).

- **Setup:** call `await enable_two_factor(request)` to start a pending setup in the session, `await pending_two_factor_setup(request)` to render `setup.qr_code_svg()` and `setup.secret`, and `await confirm_two_factor(request, code)` to verify the first 6-digit TOTP code and generate eight single-use recovery codes.
- **Login challenge:** when `SessionGuard.attempt()` / `attempt_throttled()` verifies the password of a user with confirmed 2FA, it clears any active login, stores a 10-minute pending challenge, and raises `TwoFactorRequiredError` (which renders `{"two_factor": true}` for JSON requests or redirects browsers to the `two-factor.challenge` route). Use `await challenged_user(request)` and `await complete_two_factor_challenge(request, code)` to finish sign-in, or `await verify_two_factor(request, user, code)` for stateless token issuance.
- **Management & testing:** use `await regenerate_recovery_codes(request)` and `await disable_two_factor(request)`. In tests, use `generate_two_factor_credentials()` or `response.two_factor_code(client.app)`.

