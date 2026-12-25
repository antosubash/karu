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
      <main className="mx-auto flex min-h-screen max-w-3xl flex-col px-6 py-12">
        <div className="mb-8 flex items-center justify-between gap-4">
          <div>
            <Link
              href="/"
              className="text-xs font-medium tracking-wide text-emerald-700 dark:text-emerald-400 hover:text-emerald-800 dark:hover:text-emerald-300"
            >
              <span aria-hidden="true" className="inline-block rtl:rotate-180">←</span>{" "}
              {_("Back to Welcome")}
            </Link>
            <h1 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 dark:text-white">
              {_("Chat")}
            </h1>
          </div>
          <button
            type="button"
            onClick={startOver}
            className="rounded-full border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-1 text-xs font-medium text-slate-700 dark:text-slate-300 hover:border-slate-500"
          >
            {_("New chat")}
          </button>
        </div>

        {configured ? null : (
          <div
            role="status"
            className="mb-6 rounded-2xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-900 dark:text-amber-200"
          >
            {_("No AI model is set up yet. Install a provider, for example:")}{" "}
            <code dir="ltr">uv add 'pydantic-ai-slim[anthropic]'</code>
            <br />
            {_("Then set AI_MODEL and the provider's API key in .env.")}
          </div>
        )}

        <section aria-live="polite" className="flex-1 space-y-4">
          {messages.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-200 dark:border-slate-800 p-8 text-center text-sm text-slate-600 dark:text-slate-400">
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
                      ? "ms-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-2xl bg-emerald-500/15 px-4 py-3 text-sm leading-relaxed text-emerald-950 dark:text-emerald-50"
                      : "w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/60 px-4 py-3 text-sm leading-relaxed text-slate-800 dark:text-slate-200"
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
          <p role="alert" className="mt-4 text-sm font-medium text-rose-600 dark:text-rose-400">
            {error}
          </p>
        ) : null}

        <form
          onSubmit={handleSubmit}
          className="sticky bottom-0 mt-6 flex gap-3 bg-slate-50 py-4 dark:bg-slate-950"
        >
          <label htmlFor="chat-message" className="sr-only">
            {_("Message")}
          </label>
          <input
            id="chat-message"
            value={draft}
            dir="auto"
            onChange={(e) => setDraft(e.target.value)}
            autoComplete="off"
            placeholder={_("Which notes mention shipping?")}
            className="min-w-0 flex-1 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3.5 py-2.5 text-sm text-slate-900 dark:text-white placeholder-slate-500 focus:border-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
          />
          {busy ? (
            <button
              type="button"
              onClick={stop}
              className="rounded-xl border border-slate-400 dark:border-slate-600 px-5 py-2.5 text-sm font-semibold text-slate-800 dark:text-slate-200 hover:border-slate-500 dark:hover:border-slate-400"
            >
              {_("Stop")}
            </button>
          ) : (
            <button
              type="submit"
              disabled={!configured || !draft.trim()}
              className="rounded-xl bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {_("Send")}
            </button>
          )}
        </form>
      </main>
    </>
  );
}
