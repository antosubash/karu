# karu-teams

Teams, roles and permissions for [Karu](https://github.com/antosubash/karu) apps. Define roles in your code, give them to users, and ask in one line whether someone may do something. The same line works in your handlers, in the [admin panel](https://github.com/antosubash/karu/tree/main/packages/karu-admin) and in the [page builder](https://github.com/antosubash/karu/tree/main/packages/karu-pages).

You can use only the roles, or also [teams](#teams): groups of users that keep their records apart from other groups, with roles of their own inside each team.

## Add it to an app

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

`Role(name, *permissions, label=None, description=None)` is a name and what it lets people do. `label` is what people read instead of the name. `description` is a sentence that people read where they choose the role, in the invite and member forms and in the admin panel. Say there what your own permissions let someone do, as the package can't know that. Like the label, it is translated if your catalogs have it. Names have up to 64 letters, digits, `_`, `.`, `:` and `-`, and begin with a letter or digit. You choose the names of the permissions: they mean nothing until your code asks for one. Two roles with the same name stop the app at startup.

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

Anyone can sign up with someone else's address. If your user model is a `MustVerifyEmail`, `teams:grant` and the [pages in the admin panel](#in-the-admin-panel) ask before they give a role to an account whose address was never verified. Otherwise check yourself who made the account.

A role belongs to one account and stays when its address changes. The table keeps the user's id and the `created_at` of the account, because SQLite can give the id of a deleted user to the next one who signs up, if the table of the users was made before Karu 0.0.8. The new account doesn't get the role.

The role of a deleted account stays in the table until you take it away. `teams:roles` lists it with the address that the account had when the role was given, and `teams:revoke` takes that address. If a new account has the same address and the role too, it loses it as well, so give it again. The address is only for you to read: whoever signs up with it later doesn't get the role. It is personal data, so take the roles away when you delete an account.

**This needs a `created_at` on your user model,** as `orm.Timestamps` gives it. Without one, only the id tells accounts apart. If your database can use an id again, as SQLite does, take the roles away before you delete an account. When you add `created_at` later, fill it for the accounts you have and grant every role again.

If the model has a `created_at` and it is empty for an account, that account has no roles, and `teams:grant` and `grant_role` refuse to give it one. Fill `created_at` first. `timestamps_tz()` allows empty values, so look at accounts that were imported or written with plain SQL.

Only users from `Options(users=...)` have roles. Others who sign in, such as customers from another table, have none, even if their id is the same as that of a user.

## Teams

A team is a group of users with records that no other team sees. A user can be in many teams, with one role in each. Say which roles there are, beside the roles for the whole app or without them:

```python
TeamsPackage(
    team_roles=(
        Role("admin", "projects:edit", "members:manage", label="Admin"),
        Role("member", "projects:edit", label="Member"),
        Role("viewer", label="Viewer", description="Can read the projects."),
    ),
)
```

Every team also has at least one **owner**, who may do everything in it. You can't define that role yourself.

**The two kinds of roles never mix.** `can()` asks for roles in the whole app, and `team_can()` for those in the current team. Anyone who may create a team owns it, and that must not give them rights over your app. So never use `team_can()` for the admin panel.

### Keep the records of teams apart

Give every model whose records belong to a team the mixin `TeamOwned`:

```python
from karu_teams import TeamOwned


class Project(TeamOwned, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
```

It adds the column `team_id`. Your migration makes it, with the foreign key and an index:

```python
t.ulid("team_id").constrained("teams").index()
```

`make:model Project name:string --team -m` writes the model and the migration with both.

Then put the team in the address, and `InTeam()` after `Authenticate()`:

```python
from karu_teams import InTeam, team_can

team = router.prefix("/teams/{team}").middleware(Authenticate(), InTeam())
team.get("/projects", projects.index)
team.post("/projects", projects.store)
```

```python
async def store(request: Request) -> Response:
    await authorize(team_can("projects:edit"))  # 403 for a viewer
    form = await request.validate(ProjectForm)
    async with db.session() as session:
        session.add(Project(name=form.name))  # belongs to the team in the address
    ...


async def index(request: Request) -> Response:
    async with db.session(read_only=True) as session:
        found = await session.scalars(select(Project))  # only those of this team
    ...
```

- `InTeam()` looks for the team with the slug in the address, and for the signed-in user in it. Anyone else gets a 404, as for a team that doesn't exist. It only checks that they are a member, so ask for permissions with `team_can()`.
- **Queries, changes and new records** are limited to the current team. Without one they raise an error and don't return the records of everybody. This is Karu's `orm.TenantOwned`: [Rows of separate tenants](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/models-and-factories.md#rows-of-separate-tenants) lists what it covers and what it refuses.
- `current_team()` returns the team, with its `id`, `name` and `slug`.
- Check every id that a form sends with `Exists(Project, "id")`. A foreign key alone accepts the record of another team.

**What isn't kept apart:** raw SQL, `db.table()`, search results, files, cache entries, broadcast channels, and models without the mixin. Put `current_team().id` in their conditions, paths, keys and names. In the check of a broadcast channel, ask `await is_member(team, user)`.

Let a test find the models that you forgot. It fails for a model that has a `team_id`, or refers to a team or to a record of one, and isn't `TeamOwned`:

```python
from karu_teams.testing import contract_team_models


def test_records_of_teams_are_kept_apart() -> None:
    contract_team_models(Base)
```

### Work for a team without a request

Jobs, commands, WebSockets and tests have no address to take the team from. A job also doesn't get the team of the request that sent it. Send the id along, and name the team:

```python
async with as_team(team_id):
    ...

with all_teams():  # reads across all teams, such as for a report
    async with db.session(read_only=True) as session:
        ...
```

Neither asks who is signed in.

### Create teams and manage members

```python
from karu_teams import add_member, change_role, create_team, remove_member

team = await create_team(user, "Acme")  # this user owns it
await add_member(team, other, "member", by=user)  # False if they were in it already
await change_role(team, other, "admin", by=user)
await remove_member(team, other, by=user)
```

| Function | What it does |
| --- | --- |
| `create_team(user, name)` | Makes a team. Its `slug` ends with random letters, so it tells nobody that another team has the same name |
| `rename_team(team, name, by=)` | Changes the name, and returns `False` if it was that already. The slug stays, so links keep working |
| `delete_team(team, by=)` | Deletes it, its members and its invitations, and closes the WebSockets of the members. If your records still belong to it, it raises a `TeamInUseError` and deletes nothing, unless your foreign keys cascade |
| `teams_of(user)` | The teams of a user, each with their role |
| `members_of(team)` | The users in a team, each with their role. It looks up every user, so don't call it in each request of a large team |
| `is_member(team, user)`, `team_role(team, user)` | Whether someone is in it, and with which role |
| `add_member(team, user, role, by=)` | Adds a user |
| `change_role(team, user, role, by=)`, `remove_member(team, user, by=)` | Change and remove a member. `change_role` returns `False` if they had the role already |
| `leave_team(team, user)` | Removes the user themselves |
| `assignable_roles(team, by)` | The roles that this user may give to others, for a form |

**Pass `by=auth.user()` whenever a person asks for the change.** Then it raises a `ForbiddenError` unless that person's role has the permission `members:manage`. Nobody can give a role with more rights than their own, or change or remove someone who has more rights. Only an owner can make or change an owner, and rename or delete the team. The other functions, and these without `by=`, check nothing, so ask first.

The last owner can't leave, be removed or get another role: that raises a `LastOwnerError`. An owner whose account is deleted doesn't count. If a team has no other owner, make someone else one before you delete the account.

A change counts from the next check on. It also closes the WebSockets of that user, who then connects again and is checked again. A response that is still being sent, such as an `event_stream()`, goes on: ask `is_member()` in its loop. If that fails, for example because Redis is down, the call raises an error, but the change is saved. Inside `db.transaction()`, the end of its block raises it. Then call `broadcast.disconnect_user(user)` yourself. For `delete_team()`, ask for the members before.

As with roles, a membership belongs to one account. Read [whose role it is](#whose-role-it-is), which is true for members too.

### Invite people

An invitation is a mail with a link. Whoever gets it signs in, or signs up, with the address that it was sent to, and joins the team with the role that you chose:

```python
from karu_teams import invite

await invite(team, "sam@example.com", "member", by=user)
```

Someone who isn't signed in sees which team invites them and which address to use, with buttons to log in or sign up. These lead to your app's `login` and `register` routes and flash the address as old input, so that a form that reads `old("email")` has it already. A React page gets it as a prop from your handler: `request.session.old("email", "")`.

| Function | What it does |
| --- | --- |
| `invite(team, email, role, by=)` | Mails a link that works for 7 days. An earlier invitation of this address to the team is replaced, and its link stops working |
| `resend_invitation(team, invitation_id, by=)` | Mails a new link for another 7 days. The old one stops working, and `by` counts as the sender from then on |
| `cancel_invitation(team, invitation_id, by=)` | Deletes an invitation |
| `invitations_of(team)` | Those that nobody answered yet, also expired ones. An `Invitation` has `id`, `team`, `email`, `role`, `expires_at`, `is_expired` and `inviter` |
| `find_invitation(token)` | The invitation of a link, or `None` if it was answered or cancelled, has expired, or your code no longer has its role |
| `accept_invitation(token, user)` | Puts this user into the team and returns it. Someone who is in it already keeps their role |
| `decline_invitation(token, user)` | Deletes the invitation |

The first three need `by=`. As with `change_role`, this user must have the permission `members:manage` in the team, and nobody can invite someone to a role with more rights than their own. Nor can they replace, resend or cancel an open invitation to such a role. Otherwise it raises a `ForbiddenError`.

The link goes to `/join?token=...` under `APP_URL`, which is [one of the pages](#pages-for-members) of this package.

**A page of your own:** choose its address with `TeamsPackage(invitation_url="/welcome?invitation={token}")`. Then the package leaves `/join` out. The token must come after a `?` or `#`, because Karu logs the path of a request and not its query. A server in front of your app may log both. Put `Authenticate()` on both routes:

```python
from karu import auth
from karu.view import view
from karu.web import NotFoundError, Request, Response, redirect
from karu_teams import InvitationError, accept_invitation, find_invitation


async def show(request: Request) -> Response:
    token = request.query_params.get("invitation", "")
    if (invitation := await find_invitation(token)) is None:
        raise NotFoundError()
    return view("invitations/show", {"invitation": invitation, "token": token})


async def store(request: Request) -> Response:
    form = await request.form()
    try:
        team = await accept_invitation(str(form.get("token", "")), auth.user())
    except InvitationError as exc:
        raise NotFoundError() from exc
    return redirect(f"/teams/{team.slug}/projects", status=303)
```

Accept only in a `POST`, never when the link is opened: some mail servers open every link to check it.

- **Who can answer:** only an account with the invited address. Upper and lower case are the same. If your user model is a `MustVerifyEmail`, the address must be verified to accept. Anyone else gets a `ForbiddenError`.
- **Errors to show in your forms:** `invite` raises a `ValueError` for text that is no address. Catch it even if you check with the rule `Email()` first, which lets a few odd characters pass. It raises an `AlreadyMemberError` for the address of someone in the team. For any other address, the result is the same with and without an account. An `invitation_id` that isn't one of this team raises a `LookupError`.
- **Limits:** one person can send 20 invitations in an hour, and one team 50. This counts those that are sent again, and attempts for someone who is in the team already. Then `invite` and `resend_invitation` raise a `TooManyAttemptsError`, which is a 429 page if you don't catch it.
- **When someone loses rights:** if you remove a member or give them another role, or they leave, the open invitations that they sent and couldn't send any more are deleted. Removing someone also deletes an open invitation to their own address.
- **The mail** goes out after the transaction, through your app's queue, in the language of the request that sends it. If it fails, the error is in your app's log, or the job is among the failed jobs if a queue worker sends it. Either way you can send the invitation again. The mail doesn't say who sent it. To change its HTML, run `karu vendor:publish --namespace=teams`. English and Spanish are included.
- **Old invitations** stay in the list until you cancel them. `teams:prune-invitations` deletes those that expired more than 30 days ago, or as many as you say with `--days=`. They hold addresses of people who may not know your app, so run it every day: `s.command("teams:prune-invitations").daily()` in the schedule.

**What isn't checked:** `invitations_of` and `find_invitation` don't ask who is signed in. Whoever has a link can see whom it is for. Without `MustVerifyEmail`, someone who got the link from the invited person can sign up with that address and join. The functions don't check either whether the person who invites has verified their own address. The [pages](#pages-for-members) do, so ask that on a page of your own too if strangers can sign up and make teams. If you delete an account, the invitations that it sent still work: call `remove_member` or `leave_team` before. The database has only a hash of the token, but a queued mail is stored with its link, so protect the tables of your queue like passwords.

## Pages for members

An app with `team_roles` gets the pages where members use their teams. They are plain HTML that works without JavaScript, so they are the same in an app with templates and in a React app, where they load as full pages. They have your [brand](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/theming.md), light and dark mode, and texts in English and Spanish.

| Address | Route | What people do there |
| --- | --- | --- |
| `/teams` | `teams.index` | See their teams, with their role in each |
| `/teams/new` | `teams.create` | Make a team |
| `/teams/{team}/members` | `teams.members.index` | See the members and, with `members:manage`, the open invitations, to send them again or cancel them |
| `/teams/{team}/members/edit?user=` | `teams.members.edit` | Give a member another role, or remove them |
| `/teams/{team}/invitations/new` | `teams.invitations.create` | Invite an address |
| `/teams/{team}/settings` | `teams.settings.edit` | Rename the team |
| `/teams/{team}/settings/leave` | `teams.departures.create` | Leave the team |
| `/teams/{team}/settings/delete` | `teams.deletions.create` | Delete the team |
| `/join?token=` | `teams.join.show` | Join a team, or decline |

Link to them with a plain `<a href>`, also in React. An Inertia `<Link>` works too, but needs one more request.

**Your own pages can be in the same place.** Below `/teams/{team}/`, only `members`, `invitations` and `settings` are taken, so `/teams/{team}/projects` is yours. The names of the routes that the package adds begin with `teams.`: the ones above, the forms behind them such as `teams.store`, and `teams.join.sign_out`. An address or a name that your app has too stops the app at startup. The word "teams" in the addresses is fixed.

### Choose what they do

```python
TeamsPackage(
    roles=(Role("staff", "teams:create"),),
    team_roles=(...),
    home="/teams/{team}/projects",
    can_create=can("teams:create"),
)
```

| Option | Default | What it says |
| --- | --- | --- |
| `home` | `"/teams/{team}/members"` | Where people go who made, chose or joined a team. It is a path of your app |
| `links` | `()` | Your app's links for the menu at the top of these pages, each a label and a path, such as `(("Notifications", "/notifications"),)`. Signed-in people see them. Mark a label with `gettext_noop()` to have it translated |
| `home_label` | `"Overview"` | What the tab to `home` is called on a team's pages, when `home` is a page of yours |
| `can_create` | `is_verified` | Who may make a team: a function that gets the user, or an `Ability` such as `can(...)`. By default everyone who is signed in, and if your user model is a `MustVerifyEmail`, only with a verified address. `no_one` from `karu_teams` switches it off |
| `session` | `StartSession()` | The same as in your own middleware, if yours has a store of its own |
| `pages` | `True` | `False` leaves all of these pages out. Then set `invitation_url` to a page of your own |

### Who may do what

Every form is checked again when it is sent, whatever its page showed:

- **Members** see the names and email addresses of all members, and can leave. The name is the `name` of your user model, if it has one.
- **With `members:manage`** they can also invite, change and remove people, within the limits of [`by=`](#create-teams-and-manage-members). Someone who never verified their address can't invite if your user model is a `MustVerifyEmail`.
- **Only owners** can rename and delete a team. No permission gives that to another role, not even `"*"`.
- **Everyone else** gets a 404, as for a team that doesn't exist. Guests go to the login.

### From the mail into the team

A guest who opens an invitation goes to the route with the name `login`, or to `/login` if there is none, and comes back after `redirect_intended()`. Someone who signs up with an address that must be verified goes to the route `verification.notice`, if your app has it. The app that `karu new --auth` makes leads back from there too, once the link in the verification mail is opened in the same browser. If you wrote your own sign-up, or made the app with an older version of Karu, end the sign-up and the verification with `redirect_intended(request, "/dashboard")`. Otherwise people have to open the invitation again.

If the account has another address than the invited one, the page says which address the invitation is for, and offers to sign out and come back.

The page is never cached and sends no `Referer`, so the token reaches no other site. The session of the visitor holds the address with the token until they are logged in, have verified their address, and open another page.

### Show the current team in your layout

`teams_of(user)` has what a menu needs. Share it with your templates in a middleware, after the one that finds the user:

```python
from karu.auth import user
from karu.middleware import Next
from karu.view import share
from karu.web import Request, Response
from karu_teams import teams_of


class ShareTeams:
    async def handle(self, request: Request, next: Next) -> Response:
        share("my_teams", await teams_of(user()))
        return await next(request)
```

```jinja
<nav aria-label="{{ _('Your teams') }}">
  {% for one in my_teams %}
  <a href="/teams/{{ one.team.slug }}/projects"{% if team is defined and team.id == one.team.id %} aria-current="true"{% endif %}>{{ one.team.name }}</a>
  {% endfor %}
</nav>
```

Pass `"team": current_team()` to the views of your pages in a team. It is one query for each request, so put the middleware only on routes whose pages show the menu. In a React app, share plain data instead, with `inertia.share_request("my_teams", [{"name": one.team.name, "slug": one.team.slug} for one in mine])`.

### In your own layout

Copy the templates into your app, and keep only those that you change:

```bash
karu vendor:publish --namespace=teams
```

They are in `resources/views/vendor/teams/` then. The header of the pages links to "Teams", and to your app's routes `dashboard` and `logout` if it has them by these names (`logout` as a `DELETE` or `POST` route). A route whose path needs a value, such as `/{locale}/logout`, gets no link. To show your own menu instead, change only `_menu.html`. To put all pages into your layout, change only `layout.html`. This works with the layout that `karu new --jinja` makes:

```jinja
{% extends "layouts/base.html" %}
{% block head %}
{{ head().title(self.title()|striptags).render() }}
<link rel="stylesheet" href="{{ vendor_asset('teams', 'teams.css') }}">
{% endblock %}
{% block content %}<div class="teams-page">{% block page %}{% endblock %}</div>{% endblock %}
```

The pages flash their messages as `status` and `error`, which that layout shows already. They have middleware of their own, and not that of your app, so your layout can't use what your middleware shares. They pass `my_teams`, and `team` on the pages of a team, so the menu above works in both. The style sheet is copied to `public/vendor/teams/`. Delete that copy too if you don't change it.

## In the admin panel

If your app has the [admin panel](https://github.com/antosubash/karu/tree/main/packages/karu-admin), the package has pages for it. Installing `karu-teams` doesn't install the panel, so run `uv add karu-admin` first. Then give it the pages:

```python
from karu_admin import AdminPackage
from karu_teams import can
from karu_teams.admin import teams_pages

AdminPackage(pages=teams_pages(), can_operate=can("app:operate"))
```

To add pages of your own too, write `pages=(*teams_pages(), my_pages)`. The menu gets two entries:

- **Teams** lists all teams, the newest first, and searches their names and slugs. On the page of a team you can rename or delete it, add someone who has an account by their email address, give a member another role, and remove a member. You don't have to be in the team, and `members:manage` isn't asked for. The last owner stays, and a team with records that your foreign keys protect isn't deleted: the page says why. Members whose account was deleted are listed too, so that you can remove them.
- **People and roles** lists who has which role in the whole app, as `teams:roles` does, also roles that no longer count. You can give a role to an account by its email address, and take one away.

An app that uses only one of the two leaves the other out: `teams_pages(teams=False)` or `teams_pages(roles=False)`.

**Only operators see these pages,** those whom `can_operate` of the panel lets in. By default that is nobody. Whoever can give roles can give themselves every permission, so choose operators as you would choose owners.

If your user model is a `MustVerifyEmail` and the address of an account was never verified, the pages ask you to confirm it, as `teams:grant` does. [Otherwise](#whose-role-it-is) check yourself who made the account. Before you take away a role of your own, the page warns you that it may shut you out. It doesn't refuse, so make sure that someone else can operate the panel, or that you can run `teams:grant`.

**Records of teams.** List a `TeamOwned` model with `Resource(Project, can_view=...)` and the panel shows the name of each record's team, finds records by it, and offers a list of teams in the form. That is for those who see the pages about teams. With `teams_pages(teams=False)`, or for someone whom `can_operate` refuses, the column shows the id. With more than 200 teams the form takes the id in a text box, and the page of a team shows it. If you also list `Resource(Team)`, its `can_view` decides instead of all this, and by default it lets in everyone in the panel.

Each change is saved together with an entry in the panel's **History**. For members and roles, the entry has the email address of the person. If the account is gone or has nothing in `created_at`, it has the id of the member, or the address that is stored with the role. It stays there until you run `admin:prune-history`.

## What it brings

- **Options `roles` and `team_roles`:** the roles in the app and inside a team. With either, the app needs `Options(users=...)` and doesn't start without it.
- **Option `invitation_url`:** the page that the mail of an invitation links to.
- **[Pages for members](#pages-for-members)** at `/teams` and `/join`, with one style sheet and the options `pages`, `home`, `can_create` and `session`. An app without `team_roles` doesn't get them.
- **Four tables:** `teams_roles` has the user's id, the role, the address and age of the account, and when the role was given. `teams` has the teams, and `teams_members` who is in them. `teams_invitations` has the invitations that nobody answered yet, with the invited address.
- **Four commands:** `teams:grant`, `teams:revoke`, `teams:roles` and `teams:prune-invitations`.
- **One mail,** for an invitation.
- **Pages for the admin panel,** if you [add them](#in-the-admin-panel). They have their texts in English and Spanish.
- **No other routes or pages, and no settings in the environment.**

## What it doesn't do

- **Teams inside teams, or roles that a team defines itself.**
- **A database for each team:** the records of all teams share their tables.
- **Roles made in the browser:** roles and their permissions are code, so that a review sees them change.
- **Permissions for one user:** give the user a role that has it.
- **Rights to one record,** such as "the author of this post": write a policy with `Ability`, which can ask `can()` too.
