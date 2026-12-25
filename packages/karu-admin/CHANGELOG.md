# Changelog

## [Unreleased]

- An admin panel at `/admin`, with its own sign-in for the app's users.
- `admin:grant`, `admin:revoke` and `admin:members` decide who may use it. `AdminPackage(can_enter=...)` replaces them.
- `AdminPackage(resources=(Resource(Post),))` lists the app's models with search, sorting and pages, and shows each record.
- `Resource(Post, can_create=..., can_edit=...)` lets admins add and change records, in a form made from the model's columns or with `form=`.
- `Resource(Post, can_delete=...)` lets admins delete records, and restore those of models with `orm.SoftDeletes`.
