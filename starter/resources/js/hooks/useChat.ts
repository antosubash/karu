import { useCallback, useEffect, useRef, useState } from "react";

import { readXsrfToken } from "../lib/xsrf";
import type { I18n } from "./useI18n";
import { useI18n } from "./useI18n";

type MessagePart = { type: string; text?: string };

export type ChatMessage = {
  id: string;
  role: "user" | "assistant" | "system";
  parts: MessagePart[];
};

type StreamEvent = { type: string; delta?: string; errorText?: string };

/** A random id. `crypto.randomUUID` is missing on plain HTTP, except on localhost. */
function newId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function messageText(message: ChatMessage): string {
  return message.parts
    .filter((part) => part.type === "text" && part.text)
    .map((part) => part.text)
    .join("\n\n");
}

function failureText(status: number, _: I18n["_"]): string {
  if (status === 401) {
    return _("You are signed out. Sign in and try again.");
  }
  if (status === 419) {
    return _("This page has expired. Reload it and try again.");
  }
  if (status === 429) {
    return _("Too many messages. Wait a minute and try again.");
  }
  return _("The message could not be sent. Please try again.");
}

/** Yield the events of a `text/event-stream` body, whatever way the network splits it. */
async function* readEvents(
  body: ReadableStream<Uint8Array>,
): AsyncGenerator<StreamEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      return;
    }
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      if (frame.startsWith("data: ") && frame !== "data: [DONE]") {
        yield JSON.parse(frame.slice(6)) as StreamEvent;
      }
    }
  }
}

/** Apply one stream event to the parts of the answer being written. */
function addEvent(parts: MessagePart[], event: StreamEvent): MessagePart[] {
  if (event.type === "text-start") {
    return [...parts, { type: "text", text: "" }];
  }
  if (event.type === "text-delta") {
    const last = parts[parts.length - 1];
    return [
      ...parts.slice(0, -1),
      { ...last, text: (last.text ?? "") + (event.delta ?? "") },
    ];
  }
  return parts;
}

/**
 * Talk to a handler that returns `karu.ai.chat()`.
 *
 * The stream is the Vercel AI SDK's format, so an app that needs more, such as tool approvals or
 * attachments, can use `useChat` from `@ai-sdk/react` with the same handler and the transport in
 * Karu's AI guide.
 */
export function useChat(url: string, chatId: string, initial: ChatMessage[]) {
  const { _ } = useI18n();
  const [messages, setMessages] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);

  // The page can load the saved conversation again; an answer being written wins over it.
  useEffect(() => {
    if (request.current === null) {
      setMessages(initial);
    }
  }, [initial]);

  // Leaving the page or starting another conversation stops the answer; the server saves it.
  useEffect(() => () => request.current?.abort(), [chatId]);

  const send = useCallback(
    async (text: string): Promise<boolean> => {
      const controller = new AbortController();
      request.current = controller;
      const question: ChatMessage = {
        id: newId(),
        role: "user",
        parts: [{ type: "text", text }],
      };
      const answerId = newId();
      setMessages((all) => [
        ...all,
        question,
        { id: answerId, role: "assistant", parts: [] },
      ]);
      // Nothing is saved when an answer fails, so the question goes too, to be sent again.
      const fail = (reason: string): false => {
        setError(reason);
        setMessages((all) =>
          all.filter(({ id }) => id !== question.id && id !== answerId),
        );
        return false;
      };
      let answered = false;
      setBusy(true);
      setError(null);
      try {
        const xsrf = readXsrfToken();
        const response = await fetch(url, {
          method: "POST",
          credentials: "same-origin",
          signal: controller.signal,
          headers: {
            "Content-Type": "application/json",
            // JSON too, so that Karu answers a failure with its status instead of a redirect.
            Accept: "text/event-stream, application/json",
            ...(xsrf ? { "X-XSRF-TOKEN": xsrf } : {}),
          },
          // The server keeps the history, so only the new message is sent.
          body: JSON.stringify({
            id: chatId,
            trigger: "submit-message",
            messages: [question],
          }),
        });
        answered = true;
        const streams = response.headers
          .get("Content-Type")
          ?.startsWith("text/event-stream");
        if (!response.ok || !response.body || !streams) {
          // A refused message says why, such as being too long.
          const reason =
            response.status === 422
              ? await response.json().then(
                  (body) => body?.errors?.messages?.[0] as string | undefined,
                  () => undefined,
                )
              : undefined;
          return fail(reason ?? failureText(response.status, _));
        }
        let finished = false;
        for await (const event of readEvents(response.body)) {
          if (event.type === "error") {
            return fail(event.errorText ?? failureText(500, _));
          }
          finished ||= event.type === "finish";
          setMessages((all) =>
            all.map((message) =>
              message.id === answerId
                ? { ...message, parts: addEvent(message.parts, event) }
                : message,
            ),
          );
        }
        if (!finished) {
          setError(_("The answer was cut off."));
        }
        return true;
      } catch {
        if (!answered && !controller.signal.aborted) {
          return fail(_("The server could not be reached. Please try again."));
        }
        // The server saves an answer that was stopped or cut off.
        if (!controller.signal.aborted) {
          setError(_("The connection was lost. Reload the page to see what was saved."));
        }
        return true;
      } finally {
        if (request.current === controller) {
          request.current = null;
          setBusy(false);
        }
      }
    },
    [url, chatId, _],
  );

  const stop = useCallback(() => request.current?.abort(), []);

  return { messages, busy, error, send, stop };
}
