import type { FormEvent } from "react";
import { useEffect, useRef, useState } from "react";
import { Head, Link, router, useRemember } from "@inertiajs/react";

import type { ChatMessage } from "../hooks/useChat";
import { messageText, useChat } from "../hooks/useChat";
import { useI18n } from "../hooks/useI18n";

type ChatProps = {
  chat_id: string;
  messages: ChatMessage[];
  configured: boolean;
  csrf_token: string;
};

export default function Chat(props: ChatProps) {
  // A new key gives a new conversation fresh state.
  return <Conversation key={props.chat_id} {...props} />;
}

function Conversation({
  chat_id,
  messages: saved,
  configured,
  csrf_token,
}: ChatProps) {
  const { _ } = useI18n();
  const { messages, busy, error, send, stop } = useChat("/chat", chat_id, saved);
  const [draft, setDraft] = useState("");
  // Kept in the browser's history entry, whose saved props don't have the messages sent since.
  const [outdated, setOutdated] = useRemember(false, `chat:${chat_id}`);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  useEffect(() => {
    if (outdated) {
      router.reload({ only: ["chat_id", "messages"] });
    }
    // Only when the page is shown again, not after each message.
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (text && !busy) {
      setDraft("");
      setOutdated(true);
      if (!(await send(text))) {
        setDraft((typed) => typed || text);
      }
    }
  }

  function startOver() {
    router.post("/conversations", {}, { headers: { "X-CSRF-TOKEN": csrf_token } });
  }

  return (
    <>
      <Head title={`${_("Chat")} — Karu`} />
      <main className="mx-auto flex min-h-dvh max-w-3xl flex-col px-4 pt-[max(1.5rem,env(safe-area-inset-top))] sm:px-6 sm:pt-[max(3rem,env(safe-area-inset-top))]">
        <div className="mb-6 flex flex-wrap items-center justify-between gap-3 sm:mb-8">
          <div>
            <Link
              href="/"
              className="inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent hover:opacity-80"
            >
              <span aria-hidden="true" className="inline-block rtl:rotate-180">←</span>{" "}
              {_("Back to Welcome")}
            </Link>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
              {_("Chat")}
            </h1>
          </div>
          <button
            type="button"
            onClick={startOver}
            className="inline-flex min-h-11 items-center rounded-lg border border-field-border bg-surface px-4 text-sm font-medium text-ink transition hover:border-accent/60"
          >
            {_("New chat")}
          </button>
        </div>

        {configured ? null : (
          <div
            role="status"
            className="mb-6 rounded-xl border border-border bg-surface-subtle px-4 py-3 text-sm text-ink"
          >
            {_("No AI model is set up yet. Install a provider, for example:")}{" "}
            <code dir="ltr" className="font-mono">uv add 'pydantic-ai-slim[anthropic]'</code>
            <br />
            {_("Then set AI_MODEL and the provider's API key in .env.")}
          </div>
        )}

        <section aria-live="polite" className="flex-1 space-y-4">
          {messages.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border p-8 text-center text-sm text-ink-muted">
              {_("Ask something about your notes.")}
            </div>
          ) : (
            messages.map((message, index) => {
              const text = messageText(message);
              const writing = busy && index === messages.length - 1;
              if (!text && !writing) {
                return null;
              }
              return (
                <article
                  key={message.id}
                  data-role={message.role}
                  dir="auto" // the writer's own language, whatever the page's is
                  className={
                    message.role === "user"
                      ? "ms-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-xl bg-accent-surface px-4 py-3 text-sm leading-relaxed text-ink"
                      : "w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-xl border border-border bg-surface px-4 py-3 text-sm leading-relaxed text-ink"
                  }
                >
                  {text || _("Thinking…")}
                </article>
              );
            })
          )}
          <div ref={end} />
        </section>

        {error ? (
          <p role="alert" className="mt-4 text-sm font-medium text-danger">
            {error}
          </p>
        ) : null}

        <form
          onSubmit={handleSubmit}
          className="sticky bottom-0 mt-6 flex gap-2 bg-bg pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:gap-3"
        >
          <label htmlFor="chat-message" className="sr-only">
            {_("Message")}
          </label>
          <input
            id="chat-message"
            value={draft}
            dir="auto"
            enterKeyHint="send"
            onChange={(e) => setDraft(e.target.value)}
            autoComplete="off"
            placeholder={_("Which notes mention shipping?")}
            className="min-h-11 min-w-0 flex-1 rounded-lg border border-field-border bg-surface px-3.5 py-2.5 text-base text-ink placeholder-ink-muted"
          />
          {busy ? (
            <button
              type="button"
              onClick={stop}
              className="min-h-11 rounded-lg border border-field-border bg-surface px-4 py-2.5 text-sm font-semibold text-ink hover:border-accent/60 sm:px-5"
            >
              {_("Stop")}
            </button>
          ) : (
            <button
              type="submit"
              disabled={!configured || !draft.trim()}
              className="min-h-11 rounded-lg bg-accent px-4 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-60 sm:px-5"
            >
              {_("Send")}
            </button>
          )}
        </form>
      </main>
    </>
  );
}
