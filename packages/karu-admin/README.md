# karu-admin

An admin panel for [Karu](https://github.com/antosubash/karu) apps. It needs no frontend build, so it works in every app that has users, also in one made with `karu new --api`.

It is an early version: people can be let in and sign in, and the first page shows what is running.

## Add it to an app

The package isn't on PyPI yet. Once it is, `uv add karu-admin` installs it.

```python
from karu_admin import AdminPackage

Options(
    packages=(AdminPackage(),),
    users=ModelUsers(User),  # as your app has it already
)
```

The panel signs people in with the app's own users, so `Options(users=...)` must be set, and `APP_KEY` too. Then create its table and let someone in:

```bash
karu migrate
karu admin:grant ada@example.com
```

Nobody can use the panel until you do this. If there is no account with that address, the command asks for a name and a password and creates one. It can do that for models that build on `orm.Model`. In an app with other models, create the account first. Open `/admin` and sign in.

## Who may use it

| Command | What it does |
| --- | --- |
| `admin:grant <email>` | Lets a user in, and creates the account if needed |
| `admin:revoke <email>` | Shuts a user out from their next request on; the account stays |
| `admin:members` | Lists who was let in, and whether it still counts |

Access belongs to one account with one address. Someone who changes their address must be let in again, and whoever takes the old address gets nothing.

Anyone can sign up with someone else's address. If your user model is a `MustVerifyEmail`, `admin:grant` asks before it lets in an account whose address was never verified. Otherwise check yourself who made the account. Run `admin:revoke` before you delete an admin's account: if your user model has no `created_at`, a new account with the same id and address would count as the old one. When you add `created_at` later, run `admin:grant` again for each admin.

An app that already knows its admins can decide itself, with a function or an `Ability`:

```python
AdminPackage(can_enter=lambda user: user.is_staff)
```

The list of members then only counts if your function asks for it with `await is_member(user)`. The commands tell you when your function decides otherwise.

## What it brings

- **Option `path`:** the address of the panel, `/admin` by default.
- **Option `can_enter`:** who may use it.
- **Option `session`:** the `StartSession` of the panel. Pass your own if the app's middleware uses `StartSession` with a store or settings of its own, or the panel and the app sign each other's users out.
- **Routes:** everything under `path`. They have their own middleware: the app's session, protection against forged forms, a strict content policy, and no caching. The app's own middleware doesn't run on them.
- **A table:** `admin_members`.
- **Languages:** English and Spanish. The panel shows a language that the app has turned on, and the app can [change any text](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/localization.md#packages).
- **Files:** a stylesheet, served as a vendor asset.
