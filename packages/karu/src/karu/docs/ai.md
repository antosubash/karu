# AI Agents

`karu.ai` connects [Pydantic AI](https://pydantic.dev/docs/ai/) agents to a Karu app: the app's model and API keys, saved conversations, a streaming chat response, tracing, and a test fake. Agents stay plain `pydantic_ai.Agent` objects, so its own documentation applies to tools, structured output, and everything else about them.

Install the extra and the provider you use:

```bash
uv add 'karu[ai]' 'pydantic-ai-slim[anthropic]'
```

```dotenv
AI_MODEL=anthropic:claude-sonnet-5-6
ANTHROPIC_API_KEY=...
```

A model on your own machine works too, for example `AI_MODEL=ollama:qwen3` with `OLLAMA_BASE_URL=http://localhost:11434/v1` (install `pydantic-ai-slim[openai]`).

## Agents

```python
# app/agents/support.py
from app.models import Order
from karu import ai, db
from pydantic_ai import Agent
from sqlalchemy import select

support = Agent(
    name="support",
    capabilities=[ai.Karu()],
    instructions="You help customers with their orders. Answer briefly.",
)


@support.tool_plain
async def order_status(number: int) -> str:
    """The status of an order."""
    async with db.session(read_only=True) as session:
        order = await session.scalar(select(Order).where(Order.number == number))
    return "unknown order" if order is None else order.status
```

Run it wherever a `UnitScope` is active, such as a handler, a job, or a command:

```python
result = await support.run("Where is order 7?")
print(result.output)
```

What `ai.Karu()` does:

- **Model.** The agent uses `AI_MODEL`, or `Options(ai_model=...)`, which takes a name, a Pydantic AI model, or a function of the app that returns either. An agent that names a model of its own keeps it.
- **Keys.** API keys and base URLs come from the app's environment, including `.env`. Providers that need more than a key and a URL (Azure, Bedrock, Vertex AI) read the process environment. Build such a model yourself in `Options(ai_model=...)` to configure it in code.
- **Transactions.** When a run starts inside an open transaction, its tools run one after another, because they share one connection.
- **Tracing.** Runs, model requests, and tool calls become spans of the app's own OpenTelemetry tracer. Prompts and answers are left out unless you set `AI_TRACE_CONTENT=true`. Any other tracer gets one `ai.run` span for each run.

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
router.post("/chat", chat.store).middleware(Throttle(20, prefix="chat"))
```

Put the route behind `Authenticate()` and a `Throttle`, because every message costs money. The prefix gives the chat a count of its own. Add the tables to your migrations:

```python
from karu import ai

MIGRATIONS = (ai.conversations_migration(),)
```

- **Format.** Request and response use the Vercel AI SDK's stream format. `useChat` from `@ai-sdk/react` works as it is, and the starter app has a small hook without that dependency in `resources/js/hooks/useChat.ts`.
- **Your own client.** Send `Accept: text/event-stream, application/json`. Without the second part, an expired session or an invalid request is answered with a redirect, as for a page.
- **History.** The conversation is loaded from the database by the request's `id`. Only the new message is taken from the request, so a client can't rewrite the past.
- **Ownership.** A conversation belongs to the signed-in user. Another user's id gives a 404, and a guest gets a 401. Pass `scope="..."` to choose the owner yourself, for example a random value kept in a guest's session. Use a value the client can't choose.
- **Leaving.** When the client disconnects or presses stop, the run stops and the partial answer is saved.
- **Failures.** A run that fails is reported to the app's error reporter and is not saved, so the user can send the message again. The client sees the error text only when `APP_DEBUG` is on. An answer the provider's content filter blocks is not reported or saved either, and the client is told that the model declined.
- **Two messages at once.** A message sent while another is being answered waits for its turn. With several server processes that can't be guaranteed: if another process changed the conversation in the meantime, the later answer is not saved, and the client is asked to reload.
- **Limits.** One message may cause up to 50 model requests. Pass `usage_limits=` for other limits, for example `UsageLimits(total_tokens_limit=20_000)`. They apply to each message on its own, not to the whole conversation.

Other keyword arguments, such as `deps`, `model`, `instructions`, and `timeout`, go to the agent's run.

Show a saved conversation when the page loads:

```python
messages = await ai.messages(chat_id)  # UIMessage objects, [] when there are none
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

## Testing

`client.fake_ai()` answers every agent that carries `ai.Karu()`, including agents that name their own model:

```python
async def test_support_answers(client: TestClient) -> None:
    with client.fake_ai("Your order has shipped.") as fake:
        async with client.scope():
            result = await support.run("Where is order 7?")
        assert result.output == "Your order has shipped."
        fake.assert_prompted("support", "order 7")
```

Pass a list to give one answer for each model request in order, or a Pydantic AI model: `TestModel()` calls every tool once, and `FunctionModel(...)` lets a function decide. Pydantic AI has its own HTTP client, so `fake_http()` doesn't see model requests.
