# karu-teams

Roles and permissions for [Karu](https://github.com/antosubash/karu) apps. Define roles in your code, give them to users, and ask in one line whether someone may do something. The same line works in your handlers, in the [admin panel](https://github.com/antosubash/karu/tree/main/packages/karu-admin) and in the [page builder](https://github.com/antosubash/karu/tree/main/packages/karu-pages).

A role counts in the whole app. Teams with roles of their own are planned, see [what it doesn't do](#what-it-doesnt-do).

## Add it to an app

> This package is not on PyPI yet. The changelog will say which release has it.

```bash
uv add karu-teams
```

It has the same version as Karu and requires exactly that version, so upgrade the two together. Then define your roles:

```python
from karu_teams import Role, TeamsPackage

Options(
    packages=(
        TeamsPackage(
            roles=(
                Role("staff", "app:operate", "orders:refund", label="Staff"),
                Role("editor", "pages:edit"),
                Role("owner", "*"),
            )
        ),
    ),
    users=ModelUsers(User),  # as your app has it already
)
```

Create the table, and give someone the first role:

```bash
karu migrate
karu teams:grant ada@example.com owner
```

Nobody has a role until you give it to them, and the account must exist already.

## Define roles

`Role(name, *permissions, label=None)` is a name and what it lets people do. `label` is what people read instead of the name. Names have up to 64 letters, digits, `_`, `.`, `:` and `-`, and begin with a letter or digit. You choose the names of the permissions: they mean nothing until your code asks for one. Two roles with the same name stop the app at startup.

`"*"` is every permission. It isn't a pattern, so there is no `"orders:*"`.

**Every permission that you ask for must be named in a role.** Asking for one that no role names raises an error for someone who is signed in, because it may be a typo, and a typo that quietly means "no" is hard to find. A guest gets a plain "no", so test a permission with a signed-in user. `"*"` doesn't name anything. For something that only owners may do, write both:

```python
Role("owner", "*", "app:close")
```

Members of a `StrEnum` work as names of roles and permissions, so your editor and type checker find typos too:

```python
class Permission(StrEnum):
    REFUND = "orders:refund"
```

## Ask who may do something

`can("orders:refund")` is an `Ability`, as your own policies are. It allows users with at least one role that has the permission. Use it in a handler:

```python
from karu.auth import authorize
from karu_teams import can


async def store(request: Request) -> Response:
    await authorize(can("orders:refund"))  # 403 for everyone else
    ...
```

`await allows(can("orders:refund"))` answers with true or false instead. Put `Authenticate` on the route, so that visitors are asked to sign in.

Other packages take it as a rule:

```python
AdminPackage(can_operate=can("app:operate"))
PagesPackage(can_edit=can("pages:edit"))
```

It can be `can_enter` of the admin panel too. Then `teams:grant` lets people in, and `admin:grant` alone doesn't.

You can keep the result of `can()` in a constant. It looks up the roles of the running app each time it is asked, and who has them in the database. So a change counts from the next check on, also in the same request.

It doesn't look up whether the account still exists. A request loads its user anew, but a WebSocket or a job can keep one in memory for long, and a user deleted meanwhile keeps the roles there. Take the roles away before you delete an account, or load the user again before each check.

**API tokens:** a token that acts for a user has the roles of that user, whatever its scopes are. A token of no user has no roles. To limit what a token may do, add `RequireTokenScopes` to the route: then the scopes and the roles must both allow it.

```python
router.middleware(via(api_token), RequireTokenScopes("orders")).post("/refunds", refunds.store)
```

## Give and take roles

| Command | What it does |
| --- | --- |
| `teams:grant <email> <role>` | Gives a user a role |
| `teams:revoke <email> <role>` | Takes it away; the account stays. Works for a deleted account too |
| `teams:roles` | Lists who has which role, and whether it still counts |

Your code can do the same:

```python
from karu_teams import grant_role, revoke_role, roles_of

await grant_role(user, "staff")
await revoke_role(user, "staff")  # False if they didn't have it
await roles_of(user)  # (Role("staff", ...),)
```

They don't ask who is signed in, so check that first. Whoever can give roles can give themselves every permission. The name of a role that the app doesn't have raises an error. Giving a role twice changes nothing but the time and the address that are stored with it.

A role that you remove from your code gives nothing any more. It stays in the table, `teams:roles` says so, and `teams:revoke` can still remove it. If you add a role with that name again, those people have it again.

### Whose role it is

Anyone can sign up with someone else's address. If your user model is a `MustVerifyEmail`, `teams:grant` asks before it gives a role to an account whose address was never verified. Otherwise check yourself who made the account.

A role belongs to one account and stays when its address changes. The table keeps the user's id and the `created_at` of the account, because SQLite can give the id of a deleted user to the next one who signs up. The new account doesn't get the role.

The role of a deleted account stays in the table until you take it away. `teams:roles` lists it with the address that the account had when the role was given, and `teams:revoke` takes that address. If a new account has the same address and the role too, it loses it as well, so give it again. The address is only for you to read: whoever signs up with it later doesn't get the role. It is personal data, so take the roles away when you delete an account.

**This needs a `created_at` on your user model,** as `orm.Timestamps` gives it. Without one, only the id tells accounts apart. If your database can use an id again, as SQLite does, take the roles away before you delete an account. When you add `created_at` later, fill it for the accounts you have and grant every role again.

If the model has a `created_at` and it is empty for an account, that account has no roles, and `teams:grant` and `grant_role` refuse to give it one. Fill `created_at` first. `timestamps_tz()` allows empty values, so look at accounts that were imported or written with plain SQL.

Only users from `Options(users=...)` have roles. Others who sign in, such as customers from another table, have none, even if their id is the same as that of a user.

## What it brings

- **Option `roles`:** the roles of the app. With roles, the app needs `Options(users=...)` and doesn't start without it.
- **One table:** `teams_roles`, with the user's id, the role, the address and age of the account, and when the role was given.
- **Three commands:** `teams:grant`, `teams:revoke` and `teams:roles`.
- **No routes, pages or settings.**

## What it doesn't do

- **Teams:** groups of users with roles of their own are planned. A role from `TeamsPackage(roles=...)` will never count as a role in a team, or the other way round, so a role named `owner` here has nothing to do with the owner of a team.
- **Roles made in the browser:** roles and their permissions are code, so that a review sees them change.
- **Permissions for one user:** give the user a role that has it.
- **Rights to one record,** such as "the author of this post": write a policy with `Ability`, which can ask `can()` too.
- **Pages to manage roles:** use the commands, or call `grant_role` from your own page.
