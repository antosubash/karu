# karu-admin

An admin panel for [Karu](https://github.com/antosubash/karu) apps. It needs no frontend build, so it works in every app that has users, also in one made with `karu new --api`.

Admins look through the app's models and add, change, delete and restore records. Those who look after the running app also see what needs attention, such as failed jobs and late tasks, and can act on it. It is an early version, see [what it doesn't do](#what-it-doesnt-do).

## Add it to an app

A new app can have it from the start: `karu new my-app --admin`. To add it to an app you have:

```bash
uv add karu-admin
```

It has the same version as Karu and requires exactly that version, so upgrade the two together. Then turn it on:

```python
from karu_admin import AdminPackage

Options(
    packages=(AdminPackage(),),
    users=ModelUsers(User),  # as your app has it already
)
```

The panel signs people in with the app's own users, so `Options(users=...)` must be set, and `APP_KEY` too. Then create its tables and set up the first admin:

```bash
karu migrate
karu admin:setup
```

`admin:setup` prints a signed link valid for 30 minutes. Open it in a browser to create the first admin account (or sign in with an existing one) and land straight on `/admin`. Once an admin exists, `/admin/setup` closes for good and returns 404. While there is no admin yet, opening `/admin` sends you to `/admin/setup`, which shows what still needs to be done (such as running `karu migrate` or `karu admin:setup`).

You can also let someone in from the terminal at any time (which closes setup too if it was still open):

```bash
karu admin:grant ada@example.com
```

Nobody can use the panel until an admin is added. If there is no account with that address, the command asks whether to create one, then for a name and a password. Both `admin:setup` and `admin:grant` can create accounts for models that build on `orm.Model` whose other required fields are text or yes-or-no, such as `is_staff`. In an app with other models or other required fields, create the account first and sign in with it during setup or grant it with `admin:grant`. Only a yes (`y`, `yes`, `true` or `1`) creates it on the command line, so without input `admin:grant` creates nothing. Open `/admin` and sign in.

If the app also has the [page builder](https://github.com/antosubash/karu/tree/main/packages/karu-pages) or the [content studio](https://github.com/antosubash/karu/tree/main/packages/karu-content), the panel's menu links to them, and they link back. You sign in once for all. Each link is shown to everyone who is signed in there; the other side still checks who may use it.

In an app with [`Options(pwa=PWA())`](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/pwa.md), the panel is part of the installed app. Its pages are never stored on the device.

## Show your models

The panel shows the models that you list, and no others:

```python
from karu_admin import AdminPackage, Resource

AdminPackage(
    resources=(
        Resource(Note),
        Resource(User, columns=(User.name, User.email), can_view=lambda user: user.is_owner),
    )
)
```

Each gets a list that can be searched, sorted and paged through, and a page for every record. A reference to another listed model is a link. If that model has a title, the panel writes the title instead of the key, lets a form choose it by name (for up to 200 records), and a search finds the records that refer to a matching title. All of this only for users whom its `can_view` lets in.

| Option | What it sets |
| --- | --- |
| `title` | The text column that names a record, such as `Post.title`. By default `name`, `title` or `label`, if the panel shows one |
| `singular` | What one record is called, as in "New Post". By default the class name |
| `columns` | The columns of the list. By default the first six |
| `search` | The text columns that a search looks in. By default all of them, `()` for none. A search also finds a record by its key, and by the title of what it refers to, unless this is `()` |
| `label` | The heading. Write `gettext_noop("Notes")` to translate it with your app |
| `labels` | What to call the fields: `{"body": gettext_noop("Text")}`. By default made from their names (with trailing `_id` stripped on links to another listed model) |
| `name` | The slug in the address. By default the table name with `_` replaced by `-` (for example `blog_posts` becomes `blog-posts`) |
| `can_view` | Who may see the model, out of those who may use the panel: a function or an `Ability`. By default all of them. A model with `orm.TenantOwned` [needs it](#rows-of-separate-tenants) |
| `can_create` | Who may add a record. By default nobody |
| `can_edit` | Who may change a record. By default nobody. For users, see [Users are special](#users-are-special) |
| `can_delete` | Who may delete a record. By default nobody |
| `fields` | What the form asks for. By default all that the model's constructor takes |
| `choices` | Allowed values and labels for a column, as `{Post.status: (("draft", "Draft"), ("published", "Published"))}`, a mapping, or an `Enum` / `StrEnum` class |
| `rules` | What your app checks in the form, besides types and lengths |

**What is never shown:** columns marked with `info=orm.HIDDEN` and `orm.EncryptedText` columns. The panel doesn't read them from the database, sort by them or search in them. A column with a name like `password_hash`, `api_token`, `totp_seed`, `verification_code` or `encryption_key` that isn't marked is left out too, unless you list it in `columns`. Listing a hidden column stops the app at startup.

A model needs a primary key of one column, which addresses show. Records that were deleted with `orm.SoftDeletes` are left out, unless the panel may delete and restore them.

## Let admins change records

Listing a model only shows it. To let admins do more, give a rule for each action. It gets the user and the record, except for `can_create`, which gets the user:

```python
from karu_admin import AdminPackage, Resource, anyone

AdminPackage(
    resources=(
        # Anyone who may use the panel:
        Resource(Note, can_create=anyone, can_edit=anyone, can_delete=anyone),
        Resource(Post, can_delete=PostPolicy.delete),  # the app's own Ability
        Resource(User, can_delete=lambda admin, user: user.id != admin.id),
    ),
    can_operate=lambda user: user.is_owner,  # who may also delete accounts that use the panel
)
```

A rule about a record makes the panel read the whole record on its page, also the hidden columns, because the rule could ask for them. They are still not shown. The record comes without its relations. A rule that needs one can be `async` and query it.

### Add and edit

The panel makes a form from the columns that the model's constructor takes. So it doesn't ask for `created_at` or an `id` that the database chooses, and it never asks for hidden or encrypted columns. It checks types, lengths and digits, and whether a record that is referred to exists if the panel shows its model. Only fields that were changed are checked and saved, so two admins can change different fields of a record at once, and an old value that breaks a newer rule doesn't stand in the way. When a submission is invalid, the panel answers with `422` and shows the errors inline on the form rather than redirecting.

To ask for less or to check more, use `fields` and Karu's validation rules:

```python
Resource(
    Post,
    fields=(Post.title, Post.body),
    rules=(field("title", MinLen(3), Unique(Post)),),
    can_create=anyone,
    can_edit=anyone,
)
```

A rule runs when its field was filled in or changed. It sees only such fields, so it can't compare one with another. `Unique` and `Exists` need `column=` for a field with a name that Pydantic uses itself, such as `copy`.

What must hold on every change that your app makes belongs in the model. If a method with `@validates` raises a `ValueError`, the form shows its text. For a rule between fields, use a CHECK constraint, because `@validates` sees one new value at a time.

A field that is left empty on a new record gets the model's default. The form names it if it is a fixed value.

Some columns are only shown: a time of day with a zone, a type that your app defines without a `python_type`, and `sa.JSON`, which stores an empty field as JSON's `null`. Use `orm.Json` or `sa.JSON(none_as_null=True)` instead. The app doesn't start if the model's constructor needs a value that the form can't ask for, such as one of these or a hidden column.

### Files

A text column can take a file. The file is stored on a disk under a random name, and the column holds its path:

```python
from karu.validation import ImageRule
from karu_admin import Resource, Upload, anyone

Resource(
    Post,
    uploads={Post.image: Upload("posts", disk="public", rule=ImageRule(max_bytes=2_000_000))},
    can_create=anyone,
    can_edit=anyone,
)
```

Give each upload a `rule`: without one, any kind of file is taken, up to the server's `SERVER_MAX_UPLOAD_BYTES`. The form shows the path of the current file, with a box to remove it if the column may be empty. A file that is replaced or removed, or whose record is deleted, stays on the disk, because other records may use it too.

### Delete and restore

The panel deletes with `session.delete()`, so your model's events run. Cascades do too, for a model without `orm.SoftDeletes`. Before someone confirms, a page of its own says how many records go along, by your relationships' cascades and by `ON DELETE CASCADE` in the database (from tables in the same schema). The app doesn't start if a relation's cascade would remove records with `orm.SoftDeletes` for good. An `ON DELETE CASCADE` in the database can still remove such records. A model with `orm.SoftDeletes` keeps the record: the list has a tab for deleted records, which everyone sees whom `can_view` lets in, and whoever may delete one may restore it, except that [accounts are guarded](#users-are-special). The panel never removes such a record for good. If the database refuses because other records need this one, the page says so.

### Rows of separate tenants

The panel is for the people who run the app. So it shows the records of **all** tenants of a model with [`orm.TenantOwned`](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/models-and-factories.md#rows-of-separate-tenants), also if the person who looks belongs to one of them. Say who may see that with `can_view`, or the app doesn't start:

```python
from karu.validation import Unique, field
from karu_admin import AdminPackage, Resource, in_tenant

AdminPackage(
    resources=(
        Resource(Company),
        Resource(
            Invoice,
            can_view=lambda user: user.is_staff,
            can_create=lambda user: user.is_staff,
            rules=(
                field("number", in_tenant(lambda key: Unique(Invoice, where={"company_id": key}))),
            ),
        ),
    )
)
```

**Never let a customer pass such a `can_view`:** it gives all tenants or none. `can_view=anyone` is everyone who may use the panel. The same goes for a model without a tenant that has a `column_property()` which reads the rows of tenants.

- **The list** shows the tenant's column, unless `columns` leaves it out. List the tenant's own model too, such as `Company`, to see names instead of keys and to choose one from a list. The panel knows it by the `ForeignKey` of the tenant's column. Pages that are added to the panel can name tenants instead, with [`tenant_names=`](#add-your-own-pages), as those of `karu-teams` do.
- **A new record** needs its tenant, so the form always asks for it, also if `fields` leaves it out. If the form can offer records of the same tenant by name, it asks for the tenant first.
- **A saved record** keeps its tenant. The form shows it and can't change it, because the records that belong to this one would stay behind. Move them together in your app.
- **A reference** to a record that has a tenant too must stay in the same tenant. The form offers only those, and refuses the key of another one, also for a model that the panel doesn't list. The app doesn't start if a form has a reference that the panel can't check like this: a column that refers to two such models, or only a part of a key with several columns, unless the other one is the tenant. The error says what to do. If your app has two kinds of tenants, such as companies and offices, the panel can't know that a desk of an office may name a customer of a company. It refuses that one, unless the two happen to have the same key, or doesn't start if the keys have different types. Say so with `across_tenants=(Desk.customer_id,)`. Such a field takes a record of any tenant, so use it only for this, and for the parent of a model that is a tenant itself. The panel knows a reference by its `ForeignKey` or by a `relationship()`. It can't check a plain column that has a foreign key only in the database, or a model without the mixin.
- **`Unique` and `Exists`** in `rules` don't know the tenant of the record, so the app doesn't start with them. Wrap them in `in_tenant()`, which gives you its key. It takes what `field()` takes, also a function, but doesn't work in an `Upload`. Such a rule sees all rows, so name the tenant in `where`. The key is `None` for a record without a tenant, and for a new one that is a tenant itself and gets its key when it is saved. Leave `where` out only for a value that is unique among all tenants. A unique index still has the last word: the form says that another record has the value.
- **Deleting** a shared record also deletes what belongs to it in every tenant. The page says how many records that is. Give `can_delete` for such a model with care.

**What your code sees:** the panel turns the filter off only for its own queries. `can_view` and the other rules, `rules`, and your model's constructor and `@validates` methods run with the filter on. A query for the rows of tenants there raises a `TenantError`, or finds those of the signed-in user's tenant. Use `orm.all_tenants()` in them if you need more. These run with the filter off:

- your events, such as `before_create` and the listeners of `Created`, when the panel saves a record of a model with a tenant, or with a `column_property()` that reads the rows of tenants. They are part of saving. Name the record's own tenant in their queries
- your events when the panel deletes a record of any model for good, because that can also change what belongs to it in every tenant
- the rule that `in_tenant()` returns
- `find_by_id()` of your `Options(users=...)`, when the panel asks whose account a record is

For other models, your events run with the filter on when a record is created, changed or restored, or when `orm.SoftDeletes` only sets a date. What events do after the commit, and the jobs they send, always run with the filter on.

For a model without a tenant, your rules, and your events when a saved record changes, get the record without the relations that would load rows of tenants. Relations further on are left out in the same way: a post keeps its author, but the author comes without their memberships. If the panel can't leave out only a part, as with an alias, a child model, `lazy="subquery"` or `lazy="immediate"`, it leaves out the whole relation. A `column_property()` of a related or child model that reads such rows is left out too. If your code needs any of these, it can query them itself.

### Users are special

**`can_edit` on your users means control of any account it covers.** Whoever can change an email address can set it to their own, reset the password and sign in as that person. Give it only to people you would trust with every account, or leave the address out with `fields=`.

The panel protects the accounts that can use it. Only those whom `can_operate` allows may change, delete or restore someone else's account if it can enter the panel, if it is an operator, or if `admin:members` lists it. Others can't give an account that access either, such as by setting `is_staff`, or make themselves an operator. Everyone may still change their own account if `can_edit` lets them. By default nobody is an operator, so change such accounts in your app instead.

This works for every model stored in the table of `Options(users=...)`. It can't protect:

- users that aren't SQLAlchemy models, or that `ModelUsers(db=...)` reads through another database connection,
- a model that reaches the users' table through a database view, or names a PostgreSQL schema that is the default only because of `search_path`,
- other models that decide who someone is or what they may do, such as roles, teams, linked sign-ins, API tokens or `admin_members`: don't let people change those who may not have that power,
- accounts that the database itself removes or changes with `ON DELETE`, or that your model's events or your app change.

Before you run `admin:grant` for an existing account that others could change, have its owner reset the password.

## Look after the running app

Operators can change every account that the panel may edit, so choose them as you would choose owners.

Some pages are about the app itself and not its records. Nobody sees them until you say who may:

```python
AdminPackage(can_operate=lambda user: user.is_owner)
```

They also see on the first page what **needs attention**: migrations that haven't run, a cache that doesn't answer, queues whose jobs have waited for more than 5 minutes, failed jobs, scheduled tasks that failed or are late, and workflow runs that failed in the last 7 days or lost their worker halfway. A line has a link if a page of the panel says more. A part that can't be checked within 3 seconds is listed too, and its error goes to the app's error reporter. The page looks when someone opens it. To hear of a problem without opening it, have the schedule mail it:

```python
s.command("admin:check", "--mail=ops@example.com").every_five_minutes()
```

Each problem is mailed when it appears, and then once a day while it lasts. When more jobs or workflow runs fail, it is mailed again, at most once an hour. A queue, task or migration that comes back as a problem within an hour isn't new. This needs a shared cache such as Redis to remember what it mailed, and a mail server (`MAIL_MAILER=smtp`). A scheduler that is down can't tell you so: run the command from cron or your monitoring too. Without `--mail` it lists the problems and exits with 1 if there are any.

**Jobs** shows for each queue how many jobs wait, are delayed and run, and below that the 100 newest jobs that failed for good, on every queue connection that keeps them. Each has a page with its arguments and the whole traceback, and can be run again or deleted there. Values with a name like `password` or `token` are left out, as in the log, and so are those that you name in `log_secret_keys`. The arguments of Karu's own jobs aren't shown at all, because a queued mail can have a password reset link in it, and the values that a validation error quotes are left out for every job. Other errors, and the arguments of your own jobs, can still hold private data, so choose well who may look. All of them can be run again or deleted at once. One click runs at most 1,000 again, so press the button once more if some are left, or use `queue:retry all`, with `--connection=` for another than the default.

**Schedule** lists the scheduled tasks with their next run and how the last one went, which the package stores in the table `admin_task_runs`. A task without filters such as `weekdays()` is marked as late when it should have run again at least five minutes ago, for example because `schedule:work` isn't running. A task that the scheduler never ran isn't marked. A run whose process was killed says that it is still running until the task is late or runs again. **Run now** runs a task in the web process that got the click, due or not, so keep long work in a queued job. A second click within ten seconds is refused, and after that `without_overlapping()` decides, as in the schedule. Both work across processes only with a shared cache such as Redis. Tasks that share one name can't be run here.

**Workflows** is in the menu of an app that has some. It lists the runs by status. Each has a page with its arguments, its result and the history of its steps, without what the steps returned: `workflow:inspect` shows that. A run that failed or was cancelled can continue from the step that ended it, and so can one that lost its worker or its job. One that hasn't ended can be cancelled. Arguments and results can hold private data, as those of jobs do.

**Cache** lists the cache stores, and clears one as `cache:clear` does. That also deletes what isn't only there for speed: the counters that limit sign-ins, and notes that keep something from being done twice: a debounced job, a task with `on_one_server()`, and a sign-in with another service. Locks that are held stay. What is in a store isn't shown.

**Feature flags** is in the menu of an app that has some. It shows the rule of each flag in the app's code. Turning a flag on or off here is an [override](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/integrations-and-io.md#feature-flags-karufeature): every check gets that answer, also for visitors and in a `Rollout`, until someone gives the decision back to the rule. A flag with other values than true and false also becomes plain true or false for that time. Use a store that all processes share: `FEATURE_STORE=database`.

**History** lists who changed what in the panel: records that were added, changed, deleted or restored, and what was done on the pages above and on [your own](#add-your-own-pages). `admin:grant` and `admin:revoke` are in it too, as done by a command. A change of a record is saved together with its entry, or neither is. Other actions can't be saved together with theirs: if the entry fails, the action stays, and the error goes to the app's error reporter. For a workflow run the entry says what someone asked for, even if it was refused or came too late. The entry has the names of the changed fields and not their values, which could be private and would outlive the record. Operators see the entries of every model, also of those that `can_view` hides from them, and those of added pages whose `can_view` shuts them out. Changes that the app or other tools make aren't in it. It grows until you delete the oldest entries, for example with `s.command("admin:prune-history", "--days=365").daily()` in the schedule.

## Add your own pages

Your app, or another package, can put pages of its own in the panel. This one lets operators change a greeting:

```python
# greeting.py
from typing import Annotated

from karu.i18n import gettext as _
from karu.i18n import gettext_noop
from karu.routing import Router
from karu.web import Request, Response, redirect
from karu_admin import AdminPages, page, record_change
from pydantic import BaseModel, StringConstraints


class GreetingForm(BaseModel):
    greeting: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


async def index(request: Request) -> Response:
    greeting = await request.app.cache.get("greeting", "")
    return await page("greeting", {"greeting": greeting})


async def update(request: Request) -> Response:
    form = await request.validate(GreetingForm)
    await request.app.cache.put("greeting", form.greeting)
    changed = (gettext_noop("Text"),)
    await record_change("greeting", gettext_noop("Changed the greeting"), "Home", fields=changed)
    request.session.flash("admin_status", _("The greeting was saved."))
    return redirect(request.app.urls.route_path("admin.greeting.index"), status=303)


def routes(router: Router) -> None:
    router.get("/", index).name("index")
    router.post("/", update).name("update")


greeting_pages = AdminPages(name="greeting", label=gettext_noop("Greeting"), routes=routes)
```

The template goes in the app's `views/greeting.html`:

```html
{% extends "admin::layout" %}
{% block title %}{{ _("Greeting") }}{% endblock %}
{% block content %}
<form class="edit" method="post" action="{{ route_path('admin.greeting.update') }}">
  {{ csrf_field() }}
  <label for="greeting">{{ _("Text") }}</label>
  <input id="greeting" name="greeting" required value="{{ old('greeting', greeting) }}">
  {% if error("greeting") %}<p class="wrong">{{ error("greeting") }}</p>{% endif %}
  <div class="buttons"><button type="submit">{{ _("Save") }}</button></div>
</form>
{% endblock %}
```

Then give the pages to the panel:

```python
from greeting import greeting_pages

AdminPackage(pages=(greeting_pages,), can_operate=lambda user: user.is_owner)
```

| `AdminPages` | What it sets |
| --- | --- |
| `name` | The address, `/admin/<name>`. Lowercase letters, digits, `-` and `_`, starting with a letter. `-` and `_` can't be doubled or last. The names that the panel uses itself, such as `data` or `jobs`, are taken |
| `label` | What the menu calls the pages. Write `gettext_noop("Teams")` to translate it |
| `routes` | A function that registers the pages on a `Router`, with paths relative to `/admin/<name>`. It needs a page at `/`, which the menu links to. Route names start with `admin.<name>.` |
| `can_view` | Who may use them: a function or an `Ability`. By default whom `can_operate` lets in |

A mistake in these stops the app at startup.

**What protects them:** all that protects the panel's own pages. That is the sign-in, `can_enter`, the CSRF check, the content policy, no caching, and the panel's error pages. `can_view` is asked on every request, so your handlers don't ask it again. It can only narrow who gets in: `can_enter` counts first. Check in the handler what depends on a record. The app's own middleware doesn't run, and a route can't use `without()`, `stack()`, `shareable()` or a WebSocket.

**Templates** extend `admin::layout` and fill the blocks `title` and `content`. `page()` adds what the layout needs, and its values win over yours, such as `menu`. `view()` and `router.view()` show the menu on added pages too, but there your values win: don't pass one called `menu`, `added_pages`, `builder_path`, `studio_path`, `can_operate`, `has_features`, `has_workflows` or `admin_here`. A package brings its templates with `r.views("teams", folder)`, renders them as `page("teams::index", ...)`, and brings its translations with `r.translations(folder)`. The content policy allows no scripts and no styles in the page, so use these classes of the panel's stylesheet:

| For | Write |
| --- | --- |
| Heading | The `title` block is the page's `<h1>`. Use `<h2>` below it |
| Table | `<div class="scroll"><table>` with `<thead>`, and `data-label="..."` on each `<td>` for small screens. `class="text"` on a cell with long text |
| Form | `<form class="edit">` with `<label>` and fields, `<label class="check">` for a checkbox, `<p class="hint">` for help, `<p class="wrong">` for an error, `aria-invalid="true"` on a wrong field |
| Buttons | `<div class="buttons">` around them. A `<button>`, or `class="button"` on a link. `class="quiet"` and `class="danger"` on a `<button>`. `<td class="row-buttons">` for those in a table |
| Notice | `class="notice"` or `class="problem"` |
| Other | `<dl class="record">` or `<dl class="facts">` for values, with a `<div>` around each `<dt>` and `<dd>`. `<p class="empty">` when there is nothing, `<nav class="pages">` for paging |

**Messages** for the next page: `request.session.flash("admin_status", text)` for what worked, and `"admin_problem"` for what didn't. The layout shows them.

**History:** `await record_change(name, action, target, fields=...)` adds an entry to **History**. `name` is that of the `AdminPages`. `action` and the names in `fields` are shown translated. `target` says what was changed. Never pass values of fields: they could be private, and the history outlives the record. Call it in the transaction of the change, so that both are saved or neither is:

```python
async with db.session() as session:
    session.add(team)
    await record_change("teams", gettext_noop("Added a team"), team.name)
```

### Name the tenants of records

Pages for a kind of tenant can say what names one. Records of a `Resource` with that mixin then show the name, a search finds them by it, and forms offer a list of the tenants:

```python
AdminPages(
    name="companies",
    label="Companies",
    routes=company_routes,
    tenant_names={CompanyOwned: Company.name},
)
```

The mixin is a subclass of `orm.TenantOwned`, and the value is a text column of the model of the tenant. Only those who may use these pages see the names. Everyone else sees the keys, as before. A `Resource(Company)` wins over this, with its own `can_view`. With more than 200 tenants the form takes the key in a text box.

## Who may use it

| Command | What it does |
| --- | --- |
| `admin:setup` | Prints a 30-minute signed link to set up the first admin in the browser |
| `admin:grant <email>` | Lets a user in, and creates the account if needed |
| `admin:revoke <email>` | Shuts a user out from their next request on; the account stays |
| `admin:members` | Lists who was let in, and whether it still counts |
| `admin:check` | Lists what needs attention, or mails what is new with `--mail=<address>` |
| `admin:prune-history --days=365` | Deletes the entries of the history that are older |

Access belongs to one account with one address. Someone who changes their address must be let in again, and whoever takes the old address gets nothing.

Anyone can sign up with someone else's address. If your user model is a `MustVerifyEmail`, `admin:grant` asks before it lets in an account whose address was never verified. Otherwise check yourself who made the account. Run `admin:revoke` before you delete an admin's account: if your user model has no `created_at`, a new account with the same id and address would count as the old one. When you add `created_at` later, run `admin:grant` again for each admin.

One network gets 20 attempts to sign in a minute, and 5 for one account. Behind a proxy, set `TRUSTED_PROXIES`, or all visitors count as one network.

An app that already knows its admins can decide itself, with a function or an `Ability`:

```python
AdminPackage(can_enter=lambda user: user.is_staff)
```

The list of members then only counts if your function asks for it with `await is_member(user)`. The commands tell you when your function decides otherwise.

`is_member` also works as the rule of other packages. With `PagesPackage(can_edit=is_member)` or `ContentPackage(can_edit=is_member)`, whoever `admin:grant` let in may use the page builder or the content studio too.

## What it brings

- **Option `resources`:** the models to show.
- **Option `path`:** the address of the panel, `/admin` by default.
- **Option `can_enter`:** who may use it.
- **Option `can_operate`:** who may see and use the pages about the running app.
- **Option `pages`:** [your own pages](#add-your-own-pages) in the panel.
- **Option `session`:** the `StartSession` of the panel. Pass your own if the app's middleware uses `StartSession` with a store or settings of its own, or the panel and the app sign each other's users out.
- **Option `brand`:** an optional `karu.Brand` that styles the panel on its own. By default the panel inherits the app's `Options(brand=...)` — name, logo, favicon, and `--karu-*` theme tokens — while keeping its strict content policy (`img-src 'self' data:`, so serve panel logos and icons from the same origin) and mobile-first zero-script layout.
- **Routes:** everything under `path` (`/admin` by default). They have their own middleware: the app's session, protection against forged forms, a strict content policy, and no caching. The app's own middleware doesn't run on them. Default resource slugs take the model's table name with `_` replaced by `-` (for example `blog_posts` -> `blog-posts`), unless `Resource(..., name=...)` sets another slug:

  | Path (under `path`) | Route name | Page |
  | --- | --- | --- |
  | `/` | `admin.dashboard` | Overview |
  | `/setup` | `admin.setup`, `admin.setup.store` | First-run setup wizard |
  | `/login`, `/logout` | `admin.login`, `admin.login.store`, `admin.logout` | Sign in and sign out |
  | `/data/{section}` | `admin.records.index` | List records |
  | `/data/{section}/show/{record}` | `admin.records.show` | Show a record |
  | `/data/{section}/new` | `admin.changes.create`, `admin.changes.store` | Add a record |
  | `/data/{section}/edit/{record}` | `admin.changes.edit`, `admin.changes.update` | Edit a record |
  | `/data/{section}/delete/{record}` | `admin.deletions.create`, `admin.deletions.store` | Delete a record |
  | `/data/{section}/restore/{record}` | `admin.deletions.destroy` | Restore a soft-deleted record |
  | `/jobs`, `/schedule`, `/cache`, `/workflows`, `/features`, `/history` | `admin.jobs.index`, `admin.schedule.index`, `admin.caches.index`, `admin.workflows.index`, `admin.features.index`, `admin.history.index` | Operator pages |
- **Four tables:** `admin_members`, `admin_task_runs` for the last run of each scheduled task, which the scheduler writes to, `admin_changes` for the history, and `admin_setup` to keep first-run setup closed once an admin exists. `admin_changes` has the addresses of those who changed something, and grows until you run `admin:prune-history`.
- **Languages:** English and Spanish. The panel shows a language that the app has turned on, and the app can [change any text](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/localization.md#packages).
- **Files:** a stylesheet, served as a vendor asset.

## What it doesn't do

- **Logs and metrics:** The log goes to the error output of the process, or to daily files with `LOG_CHANNEL=daily`, and `/metrics` is made for a monitoring tool. Read them there.
- **Files:** it doesn't list what is in the app's file storage.
- **Choosing among very many related records:** above 200, or without a title, the form asks for the key.
- **Several records at once, and exports:** use a command of your app.
- **Removing records with `orm.SoftDeletes` for good:** it only deletes and restores them.
- **Old and new values in the history:** it only names the fields.
- **Live updates:** the pages have no scripts. Reload one to see what is new.
