# One complete module

Posts that a user writes and may publish later. These commands made the files, except the action, which has no generator. Then they were filled in:

```bash
uv run python main.py make:model Post author:User title body:text 'published_at?' -m -f
uv run python main.py make:policy Post
uv run python main.py make:seeder PostSeeder
uv run python main.py make:handler Posts
uv run python main.py make:handler PublishedPosts
uv run python main.py make:handler ApiPosts
uv run python main.py make:job MailAuthor
uv run python main.py make:listener QueuePostMail --event=PostPublished
uv run python main.py make:notification PostIsOnline
uv run python main.py make:command PublishDrafts
uv run python main.py make:test Posts
uv run python main.py make:test PublishedPosts
uv run python main.py make:test ApiPosts
```

Publishing has no page of its own, so `resources/js/pages/PublishedPosts`, which `make:handler` wrote, was deleted.

The example is for an app with React pages and the `User` model that such an app starts with. An app made with `--api` or `--jinja` has no users until you add that model.

- [Data](#data): migration, model, factory, seeder, policy
- [Requests](#requests): handlers, routes, page or template
- [Work outside the request](#work-outside-the-request): action, event, listener, job, notification, command
- [Tests](#tests)

## Data

`app/database/migrations/m<time>_create_posts.py`

```python
"""Create the posts table."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define(t: Blueprint) -> None:
    t.id()
    t.foreign_id("author_id").index().constrained("users", on_delete="restrict")
    t.string("title", 200)
    t.text("body")
    t.timestamp_tz("published_at").nullable().index()
    t.timestamps_tz()


async def up(schema: Schema) -> None:
    """Create the posts table."""
    await schema.create("posts", _define)


MIGRATION = Migration(name="m<time>_create_posts", up=up)
```

`app/models/post.py`

```python
"""The post model."""

from __future__ import annotations

from datetime import datetime
from typing import Self

from karu import orm
from sqlalchemy import ForeignKey, Select, String, select
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.user import User


class Post(orm.Timestamps, Base):
    """An article that a user writes, and may publish later."""

    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str]
    published_at: Mapped[datetime | None] = mapped_column(default=None)
    author: Mapped[User] = relationship(init=False)

    @classmethod
    def published(cls) -> Select[Self]:
        """The posts that everyone may read. Drafts are only for their author."""
        return select(cls).where(cls.published_at.is_not(None))
```

`app/models/post_policy.py`

```python
"""Who may do what with a post. A guest never may."""

from __future__ import annotations

from karu import auth

from app.models.post import Post
from app.models.user import User


def _is_author(user: User, post: Post) -> bool:
    return post.author_id == user.id


class PostPolicy:
    """Check one with ``await auth.authorize(PostPolicy.update, post)``."""

    update = auth.Ability(_is_author, user_type=User, name="post.update")
    delete = auth.Ability(_is_author, user_type=User, name="post.delete")
```

`app/database/factories/post_factory.py`

```python
"""Posts for tests and seeders."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from karu.factory import Factory

from app.models.post import Post

if TYPE_CHECKING:
    from faker import Faker


class PostFactory(Factory[Post]):
    """``await PostFactory().create(author_id=user.id)`` saves one draft."""

    model = Post

    def definition(self, fake: Faker) -> dict[str, Any]:
        return {"title": fake.sentence(nb_words=4), "body": fake.paragraph()}
```

`app/database/seeders/post_seeder.py`

```python
"""The `posts` seeder."""

from __future__ import annotations

from karu.db import DB
from karu.seed import seeder

from app.database.factories.post_factory import PostFactory
from app.database.factories.user_factory import UserFactory


async def _run(db: DB) -> None:
    author = await UserFactory().create(db=db)
    await PostFactory().count(10).create_many({"author_id": author.id}, db=db)


PostSeeder = seeder("posts", _run)
```

## Requests

`app/handlers/posts.py`

```python
"""The posts resource, routed in app/routes/web.py."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from karu import auth, db, inertia, orm
from karu.i18n import gettext as _
from karu.validation import validate_request
from karu.web import Request, Response, redirect
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models import Post, User
from app.models.post_policy import PostPolicy


class PostList(BaseModel):
    """Which posts to list, from the query string."""

    page: Annotated[int, Field(ge=1)] = 1


class PostForm(BaseModel):
    """What a visitor may send to write or change a post."""

    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    body: Annotated[str, StringConstraints(min_length=1)]


class PostItem(BaseModel):
    """What the browser gets to see of a post."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    published_at: datetime | None


async def index(request: Request) -> Response:
    """List the newest published posts."""
    wanted = await validate_request(request, PostList)
    query = Post.published().order_by(Post.published_at.desc(), Post.id.desc())
    async with db.session(read_only=True) as session:
        posts = await orm.simple_paginate(session, query, page=wanted.page, per_page=20)
    props = {"posts": posts.map(PostItem.model_validate)}
    return await inertia.render("Posts/Index", props, request=request)


async def store(request: Request) -> Response:
    """Save a draft of the signed-in user."""
    user = auth.require_user(User)
    form = await validate_request(request, PostForm)
    async with db.session() as session:
        session.add(Post(author_id=user.id, title=form.title, body=form.body))
    inertia.flash("status", _("Post saved."), request=request)
    return redirect("/posts", status=303)


async def update(request: Request) -> Response:
    """Change a post."""
    async with db.session() as session:
        post = await orm.from_route(session, Post, request)
        await auth.authorize(PostPolicy.update, post)
        form = await validate_request(request, PostForm)
        post.title, post.body = form.title, form.body
    return redirect("/posts", status=303)


async def destroy(request: Request) -> Response:
    """Delete a post."""
    async with db.session() as session:
        post = await orm.from_route(session, Post, request)
        await auth.authorize(PostPolicy.delete, post)
        await session.delete(post)
    return redirect("/posts", status=303)
```

`app/handlers/published_posts.py`

```python
"""Publishing a post: a resource of its own, not one more verb on `posts`."""

from __future__ import annotations

from karu import auth, db, orm
from karu.web import Request, Response, redirect

from app.actions.publish_post import publish_post
from app.models import Post
from app.models.post_policy import PostPolicy


async def store(request: Request) -> Response:
    """Publish the post."""
    async with db.session(read_only=True) as session:
        post = await orm.from_route(session, Post, request)
    await auth.authorize(PostPolicy.update, post)
    await publish_post(post.id)
    return redirect("/posts", status=303)
```

`app/handlers/api_posts.py`

```python
"""The posts resource in JSON, routed in app/routes/api.py."""

from __future__ import annotations

from karu import db, orm
from karu.openapi import openapi
from karu.web import Request, Response, json_response

from app.handlers.posts import PostItem
from app.models import Post


@openapi(response=PostItem)
async def show(request: Request) -> Response:
    """Show one published post. A draft is a 404, like a post that isn't there."""
    async with db.session(read_only=True) as session:
        post = await orm.from_route(session, Post.published(), request)
    return json_response(PostItem.model_validate(post))
```

In `app/routes/web.py`, inside the group that has the session middleware (`Authenticate` is in `karu.auth`):

```python
def _web_routes(router: Router) -> None:
    router.fallback(not_found.show)  # in the group, so it has the session and language
    router.get("/", welcome.index).name("home")
    router.post("/greetings", greetings.store).name("greetings.store")
    router.resource("posts", posts, only=["index"])
    router.middleware(Authenticate()).group(_member_routes)


def _member_routes(router: Router) -> None:
    router.resource("posts", posts, only=["store", "update", "destroy"])
    router.resource("posts.published", published_posts, only=["store"])
```

In `app/routes/api.py`, where the name keeps it apart from the pages:

```python
    router.get("/posts/{post}", api_posts.show).name("api.posts.show")
```

`only=[...]` makes a missing or misspelled handler an error. Without it that route is left out.

`resources/js/pages/Posts/Index.tsx`

For a signed-in user's form, `useKeptForm("posts.create", …)` from `resources/js/hooks/useKeptForm.ts` in place of `useForm` keeps what was typed when the session ends before it is sent.

```tsx
import { useForm } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

type Post = { id: number; title: string; published_at: string | null };
type Props = { posts: { items: Post[] } };

export default function Index({ posts }: Props) {
  const { _ } = useI18n();
  const form = useForm({ title: "", body: "" });

  return (
    <main>
      <h1>{_("Posts")}</h1>
      <ul>
        {posts.items.map((post) => (
          <li key={post.id}>{post.title}</li>
        ))}
      </ul>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/posts", { onSuccess: () => form.reset() });
        }}
      >
        <label>
          {_("Title")}
          <input
            value={form.data.title}
            onChange={(e) => form.setData("title", e.target.value)}
            aria-invalid={Boolean(form.errors.title)}
            aria-describedby="title-error"
          />
        </label>
        {form.errors.title && (
          <p id="title-error" role="alert">
            {form.errors.title.join(" ")}
          </p>
        )}
        <label>
          {_("Text")}
          <textarea
            value={form.data.body}
            onChange={(e) => form.setData("body", e.target.value)}
            aria-invalid={Boolean(form.errors.body)}
            aria-describedby="body-error"
          />
        </label>
        {form.errors.body && (
          <p id="body-error" role="alert">
            {form.errors.body.join(" ")}
          </p>
        )}
        <button disabled={form.processing}>{_("Save")}</button>
      </form>
    </main>
  );
}
```

In an app that renders its pages on the server, `index` ends with `return view("pages/posts/index", {"posts": ...})` from `karu.view` instead, and the template extends `layouts/base.html`. A form there has `{{ csrf_field() }}`.

## Work outside the request

`app/actions/publish_post.py`

```python
"""Publishing a post, from a page, a job or a command."""

from __future__ import annotations

from karu import db, event
from karu.dates import now

from app.events.post_published import PostPublished
from app.models import Post


async def publish_post(post_id: int) -> None:
    """Publish the post once, and tell the app about it after the commit."""
    async with db.session() as session:
        post = await session.get_one(Post, post_id, with_for_update=True)
        if post.published_at is not None:
            return
        post.published_at = now()
    await event.dispatch(PostPublished(post_id=post_id))
```

`app/events/post_published.py`

```python
"""A post was published."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PostPublished:
    """Sent once for each post, after it is saved."""

    post_id: int
```

`app/listeners/queue_post_mail.py`

```python
"""Mails the author of a published post."""

from __future__ import annotations

from karu import require_app

from app.events.post_published import PostPublished
from app.jobs.mail_author import MailAuthor


async def queue_post_mail(event: PostPublished) -> None:
    """Leave the slow work to a queue worker."""
    await require_app().queue.dispatch(MailAuthor(post_id=event.post_id))
```

`app/jobs/mail_author.py`

```python
"""Tells an author that a post is online."""

from __future__ import annotations

from dataclasses import dataclass

from karu import db, notification
from karu.queue import job
from sqlalchemy.orm import selectinload

from app.models import Post
from app.notifications.post_is_online import PostIsOnline


@job(tries=3, backoff=(1.0, 10.0))
@dataclass(slots=True)
class MailAuthor:
    """Takes an id, not a model: the post may be gone before a worker runs this."""

    post_id: int

    async def handle(self) -> None:
        async with db.session(read_only=True) as session:
            post = await session.get(Post, self.post_id, options=[selectinload(Post.author)])
        if post is not None:
            await notification.send(post.author, PostIsOnline(title=post.title))
```

`app/notifications/post_is_online.py`

```python
"""Tells an author that a post is online."""

from __future__ import annotations

from dataclasses import dataclass

from karu.i18n import gettext as _
from karu.mail import Email
from karu.notification import Notification

from app.models import User


@dataclass(frozen=True, slots=True)
class PostIsOnline(Notification):
    """Sent by mail."""

    title: str

    def via(self, notifiable: User) -> tuple[str, ...]:
        del notifiable
        return ("mail",)

    def to_mail(self, notifiable: User) -> Email:
        text = _("Hello {name}, “{title}” is online.", name=notifiable.name, title=self.title)
        return Email().subject(_("Your post is online")).text(text)
```

`app/commands/publish_drafts.py`

```python
"""The `posts:publish-drafts` console command."""

from __future__ import annotations

import click
from karu import db
from karu.console import ConsoleContext
from sqlalchemy import select

from app.actions.publish_post import publish_post
from app.models import Post


class PublishDrafts:
    """Publish the oldest drafts."""

    name = "posts:publish-drafts"
    description = "Publish the oldest drafts."
    params = (click.Option(["--limit"], type=int, default=10, show_default=True),)

    async def handle(self, c: ConsoleContext) -> int:
        query = select(Post.id).where(Post.published_at.is_(None)).order_by(Post.id)
        async with db.session(read_only=True) as session:
            post_ids = (await session.scalars(query.limit(c.params["limit"]))).all()
        for post_id in post_ids:
            await publish_post(post_id)
        c.info(f"Published {len(post_ids)} posts.")
        return 0
```

## Tests

`tests/feature/test_posts.py`

```python
"""Feature tests for the posts resource."""

from __future__ import annotations

from karu.dates import now
from karu.testing import TestClient

from app.database.factories.post_factory import PostFactory
from app.database.factories.user_factory import UserFactory


async def test_anyone_can_list_published_posts(client: TestClient) -> None:
    async with client.refresh_database():
        author = await UserFactory().create()
        await PostFactory().create(author_id=author.id, title="Hello", published_at=now())
        await PostFactory().create(author_id=author.id, title="A draft")
        page = (await client.get("/posts")).assert_ok().assert_inertia("Posts/Index")
        assert [post["title"] for post in page.props["posts"]["items"]] == ["Hello"]


async def test_a_member_can_write_a_post_with_a_title(client: TestClient) -> None:
    async with client.refresh_database():
        client.acting_as(await UserFactory().create())
        with client.without_csrf():
            refused = await client.post_json("/posts", {"title": " ", "body": "Text"})
            saved = await client.post("/posts", data={"title": "Hello", "body": "Text"})
        refused.assert_validation_errors(["title"])
        saved.assert_status(303)


async def test_only_the_author_can_change_or_delete_a_post(client: TestClient) -> None:
    async with client.refresh_database():
        author, other = await UserFactory().count(2).create_many()
        post = await PostFactory().create(author_id=author.id)
        new = {"title": "New", "body": "Text"}
        with client.without_csrf():
            client.acting_as(other)
            (await client.put(f"/posts/{post.id}", data=new)).assert_forbidden()
            (await client.delete(f"/posts/{post.id}")).assert_forbidden()
            client.acting_as(author)
            (await client.put(f"/posts/{post.id}", data=new)).assert_status(303)
            (await client.delete(f"/posts/{post.id}")).assert_status(303)
```

`tests/feature/test_published_posts.py`

```python
"""Feature tests for publishing posts."""

from __future__ import annotations

from karu.testing import TestClient

from app.database.factories.post_factory import PostFactory
from app.database.factories.user_factory import UserFactory
from app.jobs.mail_author import MailAuthor
from app.notifications.post_is_online import PostIsOnline


async def test_publishing_queues_a_mail_to_the_author(client: TestClient) -> None:
    async with client.refresh_database():
        author = await UserFactory().create()
        post = await PostFactory().create(author_id=author.id)
        client.acting_as(author)
        with client.fake_queue() as queue, client.without_csrf():
            (await client.post(f"/posts/{post.id}/published")).assert_status(303)
            queue.assert_pushed(MailAuthor, lambda job: job.post_id == post.id)


async def test_the_author_gets_the_mail(client: TestClient) -> None:
    async with client.refresh_database():
        author = await UserFactory().create()
        post = await PostFactory().create(author_id=author.id)
        with client.fake_notifications() as sent:
            await MailAuthor(post_id=post.id).handle()
            assert sent.sent(PostIsOnline)


async def test_the_command_publishes_drafts(client: TestClient) -> None:
    async with client.refresh_database():
        author = await UserFactory().create()
        await PostFactory().create(author_id=author.id)
        result = await client.command().run("posts:publish-drafts", "--limit=5")
        assert "Published 1 posts." in result.output
```

`tests/feature/test_api_posts.py`

```python
"""Feature tests for the posts resource in JSON."""

from __future__ import annotations

from karu.dates import now
from karu.testing import TestClient

from app.database.factories.post_factory import PostFactory
from app.database.factories.user_factory import UserFactory


async def test_shows_only_what_a_reader_may_see(client: TestClient) -> None:
    async with client.refresh_database():
        author = await UserFactory().create()
        draft = await PostFactory().create(author_id=author.id)
        post = await PostFactory().create(author_id=author.id, published_at=now())
        shown = await client.get(f"/api/posts/{post.id}")
        assert shown.assert_ok().json().keys() == {"id", "title", "published_at"}
        (await client.get(f"/api/posts/{draft.id}")).assert_not_found()
```
