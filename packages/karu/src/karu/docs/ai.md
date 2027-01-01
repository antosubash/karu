# AI Agents

`karu.ai` connects [Pydantic AI](https://pydantic.dev/docs/ai/) agents to a Karu app: the app's model and API keys, saved conversations, a streaming chat response, tracing, and a test fake. Agents stay plain `pydantic_ai.Agent` objects, so its own documentation applies to tools, structured output, and everything else about them.

Install the extra and the provider you use:

```bash
uv add 'karu[ai]' 'pydantic-ai-slim[anthropic]'
```

```dotenv
ANTHROPIC_API_KEY=...
```

Set the model via `Options(ai_model="anthropic:claude-sonnet-5-6")` or the `"ai.model"` runtime setting (e.g. via `karu.settings` or `/admin/settings`). The app refuses to start when the configured model's provider is unknown or its package is not installed. A missing key, or a model name the provider doesn't have, is only found when the first request is made.

A model on your own machine works too, for example `Options(ai_model="ollama:qwen3")` (or `"ai.model"` set to `"ollama:qwen3"`) with `OLLAMA_BASE_URL=http://localhost:11434/v1` (install `pydantic-ai-slim[openai]`).

## Agents

```python
# app/agents/support.py
from app.models import Order, User
from karu import ai, auth, db
from pydantic_ai import Agent
from sqlalchemy import select

support = Agent(
    name="support",
    capabilities=[ai.Karu()],
    instructions="You help customers with their orders. Answer briefly.",
)


@support.tool_plain
async def order_status(number: int) -> str:
    """The status of one of the user's orders."""
    user = auth.require_user(User)
    async with db.session(read_only=True) as session:
        order = await session.scalar(
            select(Order).where(Order.number == number, Order.user_id == user.id)
        )
    return "unknown order" if order is None else order.status
```

The model chooses a tool's arguments from what the visitor writes, so treat them like any other input. A tool checks itself what the signed-in user may see or change, as `order_status` does with `user_id`. Instructions to the model are not an access check.

Run it wherever a `UnitScope` is active, such as a handler, a job, or a command. In a job or a command nobody is signed in, so set the user with `auth.with_user(user)` when a tool needs one:

```python
result = await support.run("Where is order 7?")
print(result.output)
```

What `ai.Karu()` does:

- **Model.** The agent uses `Options(ai_model=...)` (a name, a Pydantic AI model, or a function of the app that returns either) or the `"ai.model"` runtime setting. An agent that names a model of its own keeps it.
- **Keys.** API keys and base URLs come from the app's environment, including `.env`. Providers that need more than a key and a URL (Azure, Bedrock, Vertex AI) read the process environment. Build such a model yourself in `Options(ai_model=...)` to configure it in code.
- **Time limit.** One request to a model may take `"ai.timeout"` seconds (default `100.0`, `0` for no limit), streaming included. A request that takes longer raises `pydantic_ai.ModelRequestTimeout`. A `request_timeout` in the agent's or a model's own settings wins. With a `FallbackModel`, set it on every model or on none; a mix raises `AIError` unless `"ai.timeout"` is `0` or the agent sets one. A run makes one request for each round of tool calls, so bound the whole run with `timeout=` when that matters. A queue worker runs one job at a time by default, so give it `--concurrency` when jobs wait for models.
- **Transactions.** When a run starts inside an open transaction, its tools run one after another, because they share one connection.
- **Tracing.** Runs, model requests, and tool calls become spans of the app's own OpenTelemetry tracer. Prompts, answers and the text of errors are left out unless you set the `"ai.trace_content"` runtime setting to `True` (or `AIConfig(trace_content=True)`), which sends them without redaction. Any other tracer gets one `ai.run` span for each run.

The agent looks these up when a run starts, so it can live at module level and be shared by several apps.

## Chat

`ai.chat()` answers a message from the browser, streams the answer, and saves the conversation:

```python
# app/handlers/chat.py
from app.agents.support import support
from karu import ai, web


async def store(request: web.Request) -> web.Response:
    return await ai.chat(request, support)
```

```python
from karu.rate import Throttle

router.post("/chat", chat.store).middleware(Throttle(20, prefix="chat"))
```

Put the route behind `Authenticate()` and a `Throttle`, because every message costs money. The prefix gives the chat a count of its own. Add the tables to your migrations:

```python
from karu import ai

MIGRATIONS = (ai.conversations_migration(),)
```

- **Format.** Request and response use the Vercel AI SDK's stream format, so `useChat` from `@ai-sdk/react` can talk to the handler. It needs the transport [below](#usechat).
- **Your own client.** Send `Accept: text/event-stream, application/json`. Without the second part, an expired session or an invalid request is answered with a redirect, as for a page. The body is JSON, and `trigger` is required. This calls a route in the `api` group behind `via(api_token)`:

  ```bash
  curl http://localhost:8000/api/chat \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -H "Accept: text/event-stream, application/json" \
    -d '{"id": "c1", "trigger": "submit-message",
         "messages": [{"id": "m1", "role": "user",
                       "parts": [{"type": "text", "text": "Where is my order?"}]}]}'
  ```

  `id` names the conversation: ASCII letters, digits and `_.:-`, up to 191 characters, and not `new`. Send only the new message, with an `id` of its own. To get the last answer again, use `"trigger": "regenerate-message"` and send the message it answered, with the same `id` and parts. A route in the `web` group also needs the CSRF token.
- **History.** The conversation is loaded from the database by the request's `id`. Only the new message is taken from the request, so a client can't rewrite the past.
- **Ownership.** A conversation belongs to the signed-in user. Another user's id gives a 404, and a guest gets a 401. Pass `scope="..."` to choose the owner yourself, for example a random value kept in a guest's session. Use a value the client can't choose. An app with several user classes has to [pass `scope=`](#several-user-classes).
- **Leaving.** When the client disconnects or presses stop, the run stops and the partial answer is saved.
- **Failures.** A run that fails is reported to the app's error reporter and is not saved, so the user can send the message again (except an approval, see below). The client sees the error text only when `APP_DEBUG` is on. What the model provider answered stays in the log even then. An answer the provider's content filter blocks is not reported or saved either, and the client is told that the model declined.
- **Two messages at once.** A message sent while another is being answered waits for its turn. With several server processes that can't be guaranteed: if another process changed the conversation in the meantime, the later answer is not saved, and the client is asked to reload.
- **Approvals.** A tool with `requires_approval=True` runs once for each approval, also with several server processes (the agent needs `output_type=[str, DeferredToolRequests]`). The approval is used up just before the tool runs, and a second request with it is asked to reload. It stays used up when the run fails, is stopped, or its process ends, because the tool may have done its work by then. `ai.messages()` shows such a call as interrupted, also while its tool still runs, the model is told that there is no result, and running the tool again takes a new approval. So let a tool that pays or sends something keep its own record, which the user and the model can check.
- **Length.** A message holding more than 32,000 characters of text, text files included, is refused with a 422 and neither sent to the model nor saved. Pass `max_message_length=` for another limit, or `None` for no limit. Images and other binary files sent inline are bounded by the request body limit.
- **Files.** A message holds its files inline, as the `data:` URLs that `useChat` makes. A file given by its address, such as `https://...`, is refused with a 422, because your server or the model provider would have to fetch it. An app that needs this, for example for files uploaded to its own storage, passes `allow_remote_files=True`. Neither the body limit nor `max_message_length` covers what is behind an address.
- **Limits.** One message may cause up to 50 model requests. Pass `usage_limits=` for other limits, for example `UsageLimits(total_tokens_limit=20_000)`. They apply to each message on its own, not to the whole conversation.

Other keyword arguments, such as `deps`, `model`, `instructions`, and `timeout`, go to the agent's run.

### Several user classes

The default owner, `ai.user_scope()`, is made of the user's id alone. In an app with several user classes, such as customers and staff, customer 1 and staff member 1 would be the same owner. Such an app has to pass a `scope=` with the class in it:

```python
from app.agents.support import support
from karu import ai, auth, web


def chat_owner() -> str:
    user = auth.require_user()
    return f"{type(user).__name__}:{auth.id()}"


async def store(request: web.Request) -> web.Response:
    return await ai.chat(request, support, scope=chat_owner())


async def history(request: web.Request) -> web.Response:
    return web.json_response(await ai.messages(request.path_value("id"), scope=chat_owner()))
```

Use `chat_owner()` in place of `ai.user_scope()` everywhere, also with `app.ai.conversations`. Conversations that were saved with another scope are not found with this one.

### useChat

`useChat` sends neither Karu's CSRF token nor the history a server with saved conversations expects, so give it a transport. Without the token every message is a `419`:

```bash
pnpm add ai @ai-sdk/react
```

```tsx
import { useChat } from "@ai-sdk/react";
import { DefaultChatTransport, type UIMessage } from "ai";

const readCookie = (name: string) =>
  decodeURIComponent(document.cookie.match(new RegExp(`(?:^|;\\s*)${name}=([^;]*)`))?.[1] ?? "");

const transport = new DefaultChatTransport({
  api: "/chat",
  headers: () => ({
    "X-XSRF-TOKEN": readCookie("XSRF-TOKEN"),
    Accept: "text/event-stream, application/json",
  }),
  // The server keeps the history, so send only the new message.
  prepareSendMessagesRequest: ({ id, messages, trigger, messageId }) => ({
    body: { id, trigger, messageId, messages: messages.slice(-1) },
  }),
});

/** A refused message arrives as Karu's JSON body; a failed run arrives as plain text. */
function errorText(error: Error): string {
  try {
    const body = JSON.parse(error.message);
    return body.errors?.messages?.[0] ?? body.message ?? error.message;
  } catch {
    return error.message;
  }
}

export default function Chat({ chat_id, messages }: { chat_id: string; messages: UIMessage[] }) {
  const chat = useChat({ id: chat_id, messages, transport });
  // chat.messages, chat.sendMessage({ text }), chat.regenerate(), chat.stop(), chat.status
  return chat.error ? <p role="alert">{errorText(chat.error)}</p> : null; // and your messages
}
```

When the server refuses a message, `chat.error.message` is the response body as a string, such as `{"message":"Too many attempts. Please wait 53 s and try again."}`, so don't show it as it is: `errorText()` above takes the sentence out. The refused message stays in `chat.messages` until the page is loaded again, and isn't sent again.

Show a saved conversation when the page loads (`await ai.messages(chat_id)` returns `list[dict[str, Any]]` — serialized `UIMessage` dicts ready for JSON or Inertia props, or `[]` when there are none):

```python
messages = await ai.messages(chat_id)  # list[dict[str, Any]] of serialized UIMessage dicts
```

## Saved conversations

`app.ai.conversations` is a Pydantic AI `ConversationStore`, so you can list, title, branch, fork, or delete conversations with its methods:

```python
from karu import ai, require_app

store = require_app().ai.conversations
mine = await store.read_records(scope=ai.user_scope(), limit=20)
await store.update(mine[0].conversation_id, title="Late order", scope=ai.user_scope())
```

To use it without `ai.chat()`, load, run, and save:

```python
from pydantic_ai.conversation import Conversation

chat = await store.load("order-7", scope="user:1") or Conversation(conversation_id="order-7")
result = await support.run("Any news?", conversation=chat)
await store.save(result, scope="user:1")
```

- `AI_CONVERSATION_STORE=database` (the default) uses `DatabaseConversationStore` on SQLite or PostgreSQL. `memory` keeps conversations in the process and is the default in tests. `Options(ai_conversation_store=...)` takes a store of your own; check it with `contract_conversation_store`. Give it a `revisions_before(before)` method when it is large, so `ai:prune` doesn't have to read every conversation.
- Conversations are stored as plain text. Delete old ones with `python main.py ai:prune --days=90`, for example from the schedule.
- Deleting a conversation also deletes its messages, except those that a fork still uses.
- `karu.ai` also exports read-friendly SQLAlchemy `orm.Model` classes `AIConversation` and `AIMessage` (matching `ai_conversations` and `ai_messages`) for querying with `db.session()` or inspecting in `karu-contrib[admin]` via `Resource(AIConversation)` and `Resource(AIMessage)`.

## Embeddings

`karu.ai` connects [Pydantic AI embeddings](https://ai.pydantic.dev/embeddings/) to the running app's model configuration, `.env` keys, timeout, tracer, and test fake.

Configure the default embedding model via `Options(ai_embedding_model="openai:text-embedding-3-small")` or the `"ai.embedding_model"` runtime setting (for example in `/admin/settings`). Like chat models, the app refuses to start when the configured provider is unknown, not installed, or does not support embeddings.

```python
from karu import ai

doc_result = await ai.embed_documents(["First document", "Second document"])
query_result = await ai.embed_query("search phrase")
```

Use `ai.embedder()` and `ai.batch_embedder()` to pass scope-backed query and batched document embedding callbacks directly to `PgVectorSearchEngine` (with optional HNSW/IVFFlat indexes and pre-filtered `.hybrid()` Reciprocal Rank Fusion):

```python
from karu import Options, ai
from karu.search import PgVectorSearchEngine, pgvector_documents_migration

MIGRATIONS = (pgvector_documents_migration(dimensions=1536, index="hnsw", metric="cosine"),)

Options(
    ai_embedding_model="openai:text-embedding-3-small",
    search_engine=lambda app: PgVectorSearchEngine(
        app,
        embedder=ai.embedder(),
        embed_documents=ai.batch_embedder(),
        dimensions=1536,
    ),
)
```

For RAG indexing of edited documents, split long content into chunks in your app action and queue a debounced re-index job (`debounce_for=5`) so rapid edits trigger a single batched embedding pass.

Pass `model=...` or `settings=...` (`EmbeddingSettings`, e.g. `{"dimensions": 512}`) to `ai.embed_documents()`, `ai.embed_query()`, `ai.embedder()`, or `ai.batch_embedder()` to override the app's default for one call.

## Durable workflows

Run multi-turn agents with human-in-the-loop tool approvals inside `karu.workflow` using `ai.run_in_workflow()` so turns, approvals, and signed resume links survive worker restarts:

```python
from karu import ai, workflow


class SupportWorkflow(workflow.Workflow):
    async def run(self, ctx: workflow.WorkflowContext, payload: dict[str, object]) -> object:
        result = await ai.run_in_workflow(
            ctx,
            support,
            str(payload["prompt"]),
            scope=str(payload["scope"]),
            include_resume_urls=True,
            on_approval_required=notify_approver,
        )
        return result.output
```

Each turn runs in its own `ctx.step()` with sequential tool execution and JSON-serialized message history. When a `requires_approval=True` tool pauses the run (`DeferredToolRequests`), `run_in_workflow()` exits the step, notifies once, and awaits `ctx.wait_for_signal()`, requiring a matching `scope` on every approval payload and verifying `run_id`, `step_id`, and `tool_call_id` when present (such as from signed resume URLs). In tests, use `client.fake_workflows()` to assert dispatch from handlers, and the real `WorkflowManager` + `MemoryWorkflowStore` + `client.fake_ai()` for end-to-end replay tests.

## Token budgets, attachments & recipes

- **Per-scope token budgets:** attach `ai.TokenBudget(limit=100_000, window=timedelta(days=1), scope=lambda: f"tenant:{tenant_id}", reserve=2_000)` to an agent's `capabilities` alongside `ai.Karu()`. Exceeding the budget raises `ai.TokenBudgetExceededError` (HTTP `429`), and completed runs dispatch `ai.AIUsageRecorded` (no prompts or secrets; importable without `karu[ai]` so packages can listen unconditionally).
- **Safe storage attachments:** load user uploads from `karu.storage` as `BinaryContent` with `await ai.storage_attachment("uploads", path, allowed_disks=("uploads",), owner_check=...)`. It enforces a disk allowlist, path normalization, `stat().size` + streaming byte caps, magic-byte media-type sniffing (blocking HTML/SVG by default), and `max_text_chars`.
- **Caching & evals:** cache deterministic LLM/embedding calls with `app.cache.remember()` using a key that includes your tenant/user `scope`, model, prompt hash, and schema version; run `pydantic-evals` datasets against `TestClient` + `RefreshDatabase` under `@pytest.mark.eval`.

## Testing

`client.fake_ai()` answers every agent that carries `ai.Karu()` and every embedding call (`ai.embed_documents()`, `ai.embed_query()`, `ai.embedder()`), including calls that name their own model:

```python
async def test_support_answers(client: TestClient) -> None:
    with client.fake_ai("Your order has shipped.") as fake:
        async with client.scope():
            result = await support.run("Where is order 7?")
        assert result.output == "Your order has shipped."
        fake.assert_prompted("support", "order 7")
```

Pass a list to give one answer for each model request in order, or a Pydantic AI model: `TestModel()` calls every tool once, and `FunctionModel(...)` lets a function decide. For embeddings, `fake_ai()` returns deterministic unit-length vectors by default (`embedding_dimensions=8`), or accepts `embeddings=` (a list of vectors, a `(inputs, input_type) -> vectors` callable, or any Pydantic AI `EmbeddingModel` such as `TestEmbeddingModel()`), with `fake.assert_embedded(...)` / `fake.assert_not_embedded(...)` / `fake.assert_nothing_embedded()`. Pydantic AI has its own HTTP client, so `fake_http()` doesn't see model requests.
