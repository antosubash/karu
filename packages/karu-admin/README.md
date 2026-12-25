# karu-admin

An admin panel for [Karu](https://github.com/antosubash/karu) apps. It needs no frontend build, so it works in every app that has users, also in one made with `karu new --api`.

It is an early version: people can be let in and sign in, look through the app's models, and add, change, delete and restore records.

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

Each gets a list that can be searched, sorted and paged through, and a page for every record. A reference to another listed model is a link.

| Option | What it sets |
| --- | --- |
| `columns` | The columns of the list. By default the first six |
| `search` | The text columns that a search looks in. By default all of them, `()` for none. A search also finds a record by its key |
| `label` | The heading. Write `gettext_noop("Notes")` to translate it with your app |
| `name` | The name in the address. By default the table's |
| `can_view` | Who may see the model, out of those who may use the panel: a function or an `Ability` |
| `can_create` | Who may add a record. By default nobody |
| `can_edit` | Who may change a record. By default nobody |
| `form` | Your own Pydantic model for adding and changing records |
| `can_delete` | Who may delete a record. By default nobody |

**What is never shown:** columns marked with `info=orm.HIDDEN` and `orm.EncryptedText` columns. The panel doesn't read them from the database, sort by them or search in them. A column with a name like `password_hash` or `api_token` that isn't marked is left out too, unless you list it in `columns`. Listing a hidden column stops the app at startup.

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
        Resource(User, can_delete=lambda admin, user: admin.is_owner and user.id != admin.id),
    )
)
```

A rule about a record makes the panel read the whole record on its page, also the hidden columns, because the rule could ask for them. They are still not shown. The record comes without its relations. A rule that needs one can be `async` and query it.

### Add and edit

The panel makes a form from the columns that the model's constructor takes. So it doesn't ask for `created_at` or an `id` that the database chooses, and it never asks for hidden or encrypted columns. It checks types, lengths and digits, and whether a record that is referred to exists if the panel shows its model. Only fields that were changed are checked and saved, so two admins can change different fields of a record at once, and an old value that breaks a newer rule doesn't stand in the way.

To check more, or to ask for fewer fields, write the form yourself. Its fields have the names of the model's columns:

```python
class PostForm(BaseModel):
    title: Annotated[str, StringConstraints(min_length=3, max_length=120)]
    body: str = ""

    @classmethod
    def rules(cls) -> list[FieldRule]:
        return [field("title", Custom(no_shouting))]


Resource(Post, form=PostForm, can_create=anyone, can_edit=anyone)
```

The app doesn't start if the form has other fields, or lacks one that the constructor needs. Your form gets real values, such as a list for a JSON column, a `Decimal` or an `Enum`. A date with a time is in UTC, and has its zone if the column has one. The form always gets every field, because one of its rules may compare two of them. An empty field gets the form's default. What the form returns is saved, also in fields that nobody touched, except for the primary key, which stays as it is. Who may save is up to `can_create` and `can_edit`, so the form can't have an `authorize()`. Code that must run on every change belongs in the model's events.

### Delete and restore

The panel deletes with `session.delete()`, so your model's events run. Cascades do too, for a model without `orm.SoftDeletes`. The app doesn't start if a relation's cascade would remove records with `orm.SoftDeletes` for good. An `ON DELETE CASCADE` in the database isn't checked. A model with `orm.SoftDeletes` keeps the record: the list has a tab for deleted records, which everyone sees whom `can_view` lets in, and whoever may delete one may restore it. The panel never removes such a record for good. If the database refuses because other records need this one, the page says so.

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

- **Option `resources`:** the models to show.
- **Option `path`:** the address of the panel, `/admin` by default.
- **Option `can_enter`:** who may use it.
- **Option `session`:** the `StartSession` of the panel. Pass your own if the app's middleware uses `StartSession` with a store or settings of its own, or the panel and the app sign each other's users out.
- **Routes:** everything under `path`. They have their own middleware: the app's session, protection against forged forms, a strict content policy, and no caching. The app's own middleware doesn't run on them.
- **A table:** `admin_members`.
- **Languages:** English and Spanish. The panel shows a language that the app has turned on, and the app can [change any text](https://github.com/antosubash/karu/blob/main/packages/karu/src/karu/docs/localization.md#packages).
- **Files:** a stylesheet, served as a vendor asset.
