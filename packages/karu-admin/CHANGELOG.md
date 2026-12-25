# Changelog

## [Unreleased]

- An admin panel at `/admin`, with its own sign-in for the app's users.
- `admin:grant`, `admin:revoke` and `admin:members` decide who may use it. `AdminPackage(can_enter=...)` replaces them.
- `AdminPackage(resources=(Resource(Post),))` lists the app's models with search, sorting and pages, and shows each record.
- `Resource(Post, can_create=..., can_edit=...)` lets admins add and change records, in a form made from the model's columns.
- `Resource(Post, fields=..., rules=..., labels=...)` chooses what the form asks for, what the app checks in it, and what the fields are called.
- `AdminPackage(can_operate=...)` shows the failed jobs to whom you choose, who can run them again or delete them. They also see the scheduled tasks and how the last run of each went, and can run one now. Run `migrate` for the new table. They can clear a cache store. In an app with workflows they see every run with its history, and can cancel it, or continue one that failed, was cancelled or lost its worker or job. In an app with feature flags they can turn those on or off for everyone, and give the decision back to the app.
- **History** shows those same people who changed what in the panel. `admin:prune-history` deletes old entries. Run `migrate` for its table.
- The first page shows those same people what needs attention, such as failed jobs, queues that no worker reads, late tasks and migrations that haven't run. `admin:check` lists the same in a terminal, or mails what is new.
- `Resource(Post, can_delete=...)` lets admins delete records, and restore those of models with `orm.SoftDeletes`.
