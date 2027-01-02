---
name: ai-agents
description: Build Pydantic AI agents with ai.Karu(), streaming chat endpoints (ai.chat() + Vercel AI SDK useChat), saved conversations, and AI tests in Karu apps.
---

# AI Agents (`karu.ai`)

Locate the bundled guide for full details:

```bash
uv run python main.py docs:search "ai.chat"
uv run python -c "from karu.docs import read_doc; print(read_doc('ai.md'))"
```

Read `ai.md` in `karu.docs`. Requires `karu[ai]` plus a model provider extra (e.g. `uv add 'karu[ai]' 'pydantic-ai-slim[anthropic]'`).

## Setup & Configuration

- Set `AI_MODEL` (for example `anthropic:claude-sonnet-5-6` or local `ollama:qwen3` with `OLLAMA_BASE_URL=http://localhost:11434/v1`) and the provider's API key in `.env`, or pass `Options(ai_model=...)`.
- For saved conversations (`AI_CONVERSATION_STORE=database`, default outside tests), add `karu.ai.conversations_migration()` (or `create_conversation_tables(schema)`) to `MIGRATIONS` and run `uv run python main.py migrate`.
- Env vars: `AI_MODEL`, `AI_CONVERSATION_STORE` (`database` / `memory`), `AI_TRACE_CONTENT` (`false`), `AI_TIMEOUT` (`100.0` seconds per model request; `0` for no limit).

## Defining Agents (`app/agents/<name>.py`)

Keep agents as plain module-level `pydantic_ai.Agent` instances equipped with `capabilities=[ai.Karu()]`:

```python
from karu import ai, auth, db
from pydantic_ai import Agent
from sqlalchemy import select

from app.models import Order, User

support = Agent(
    name="support",
    capabilities=[ai.Karu()],
    instructions="You help customers with their orders. Answer briefly.",
)


@support.tool_plain
async def order_status(number: int) -> str:
    """Return the status of one of the user's orders."""
    user = auth.require_user(User)
    async with db.session(read_only=True) as session:
        order = await session.scalar(
            select(Order).where(Order.number == number, Order.user_id == user.id)
        )
    return "unknown order" if order is None else order.status
```

- `ai.Karu()` resolves `AI_MODEL`, `.env` provider keys, `AI_TIMEOUT`, and per-`App` OpenTelemetry spans at run time, so one agent can be shared safely across apps and parallel tests.
- When combining `@agent.tool` with `capabilities=[ai.Karu(), ...]`, explicitly annotate the agent as `Agent[None, Output]` (or use `@agent.tool_plain`) so `ty` infers the dependency type cleanly.
- The model chooses a tool's arguments from what the visitor writes: check in every tool what `auth.require_user(User)` may see or change. Instructions are not an access check. In a job or command, set the user with `with auth.with_user(user):`.
- Run inside any active `UnitScope` (handler, job, command, or `app.scope()`): `result = await support.run("Where is order 7?")`.
- If a run starts inside an open DB transaction, its tools execute sequentially on that connection.

## Streaming Chat (`ai.chat()`) & `useChat`

```python
from karu import ai, web
from karu.rate import Throttle

from app.agents.support import support


async def store(request: web.Request) -> web.Response:
    return await ai.chat(request, support)
```

- Always protect chat routes behind `Authenticate()` and `Throttle(20, prefix="chat")`.
- Conversations are scoped to the signed-in user (`ai.user_scope()`): guests get `401` and another user's conversation ID gets `404`. Pass `scope=...` for custom ownership (never a client-chosen value). `ai.user_scope()` holds only the user's id, so an app with several user classes has to pass a scope with the class in it, such as `scope=f"{type(user).__name__}:{auth.id()}"`, to every call.
- Server keeps history: `ai.chat()` loads prior messages by conversation `id` and appends only the new message (default max 32,000 chars, `max_message_length=`; default 50 model requests per message, `usage_limits=`).
- Files in a message are sent inline (`data:` URLs, as `useChat` does). One given by its address gets a `422` unless you pass `allow_remote_files=True`.
- An approval of a `requires_approval=True` tool counts for one run, even one that fails or is stopped. The user has to approve again to repeat it, so keep a record of what such a tool did.
- Load saved history for initial page renders with `messages = await ai.messages(chat_id)`.
- On React frontends (`@ai-sdk/react`), configure `DefaultChatTransport` to send `"X-XSRF-TOKEN"` (from the `XSRF-TOKEN` cookie), `"Accept": "text/event-stream, application/json"`, and `messages.slice(-1)` (see `ai.md#usechat`). `chat.error.message` is the raw JSON body of a refused message, such as a `429`: show `errorText(chat.error)` from that section, never the message itself.

## Embeddings (`ai.embed_documents()`, `ai.embed_query()`, `ai.embedder()`)

- Configure via `Options(ai_embedding_model="openai:text-embedding-3-small")` or the `"ai.embedding_model"` runtime setting.
- Embed batches with `await ai.embed_documents(["doc 1", "doc 2"])` and search queries with `await ai.embed_query("phrase")`, or wire `PgVectorSearchEngine(app, embedder=ai.embedder())`.

## Saved Conversations, Pruning & Testing

- Access the Pydantic AI `ConversationStore` via `require_app().ai.conversations` (`read_records`, `load`, `save`, `update`, `delete`).
- Schedule cleanup of old conversations: `s.command("ai:prune", "--days=90").daily()`.
- Test agents, chat endpoints, and embeddings with `client.fake_ai(...)` (accepts a string, a list of replies, `TestModel()`, or `FunctionModel(...)`; embeddings default to deterministic unit vectors and support `embeddings=`, `embedding_dimensions=`, and `fake.assert_embedded(...)`):

```python
async def test_chat_streams_reply(client: TestClient) -> None:
    with client.fake_ai("Your order shipped.") as fake:
        message = {
            "id": "m1",
            "role": "user",
            "parts": [{"type": "text", "text": "Where is my order?"}],
        }
        body = {"id": "c1", "trigger": "submit-message", "messages": [message]}
        res = await client.post_json("/chat", body)
        assert "Your order shipped." in res.chat_text()
        fake.assert_prompted("support")
```
