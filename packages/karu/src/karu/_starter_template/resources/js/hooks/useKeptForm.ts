import { useEffect, useRef, useState } from "react";
import { router, useForm, usePage } from "@inertiajs/react";
import type { FormDataType } from "@inertiajs/core";

/**
 * `useForm` for a signed-in user's form whose text survives an expired session.
 *
 * What was typed is put in the tab's `sessionStorage` when it is sent. If the answer is the login
 * page, it stays there, and the form has it again after the same user logs in. Otherwise it is
 * removed at once. Passwords and other secrets are never kept.
 */

type UserId = number | string;
type Kept = { user: UserId; sent: boolean; data: Record<string, unknown> };

const PREFIX = "karu:form:";
const SECRET =
  /password|passwd|secret|token|api_?key|card|cvc|cvv|iban|otp|one_?time|(^|_)pin($|_)|^code$/i;

function read(key: string): Kept | null {
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? "null") as Kept | null;
  } catch {
    return null;
  }
}

function write(key: string, kept: Kept | null): void {
  try {
    if (kept) sessionStorage.setItem(key, JSON.stringify(kept));
    else sessionStorage.removeItem(key);
  } catch {
    // The browser has no room, or keeps nothing: the form works without.
  }
}

function keys(): string[] {
  try {
    return Object.keys(sessionStorage).filter((key) => key.startsWith(PREFIX));
  } catch {
    return [];
  }
}

/** Remove everything that was kept, as when the user logs out. */
export function forgetKeptForms(): void {
  for (const key of keys()) write(key, null);
}

/** The values without secrets and files. */
function safe(value: unknown, except: readonly string[]): unknown {
  if (Array.isArray(value)) return value.map((item) => safe(item, except));
  if (value === null || typeof value !== "object") return value;
  if (Object.getPrototypeOf(value) !== Object.prototype) return undefined; // a File, say
  return Object.fromEntries(
    Object.entries(value)
      .filter(([name]) => !SECRET.test(name) && !except.includes(name))
      .map(([name, item]) => [name, safe(item, except)]),
  );
}

let watching = false;

/** See what the server answered to the forms that were sent. */
function watch(): void {
  if (watching) return;
  watching = true;
  const answered = (event: { detail: { page?: { props: object } } }) => {
    if (!event.detail.page) return;
    const { auth } = event.detail.page.props as { auth?: { user?: { id: UserId } | null } };
    const user = auth?.user?.id;
    for (const key of keys()) {
      const kept = read(key);
      if (!kept) continue;
      if (user === undefined) {
        // The login page: the session ended before the form arrived.
        if (kept.sent) write(key, { ...kept, sent: false });
      } else if (kept.sent || kept.user !== user) {
        write(key, null); // it arrived, or someone else is logged in now
      }
    }
  };
  router.on("success", answered);
  router.on("error", answered); // a page with validation errors: the form still has the text
}

export function useKeptForm<T extends FormDataType<T>>(
  /** What the form is for, such as `"posts.create"`. */
  name: string,
  initial: T,
  { except = [] }: { except?: (keyof T & string)[] } = {},
) {
  const form = useForm<T>(initial);
  const { auth } = usePage().props as { auth?: { user?: { id: UserId } | null } };
  const user = auth?.user?.id;
  const [restored, setRestored] = useState(false);
  const latest = useRef({ data: form.data, isDirty: form.isDirty, except });
  latest.current = { data: form.data, isDirty: form.isDirty, except };

  useEffect(() => {
    if (user === undefined) return;
    watch();
    // With the address, so that the forms of two records don't share what was typed.
    const key = `${PREFIX}${name}:${window.location.pathname}`;
    const kept = read(key);
    if (kept && !kept.sent && kept.user === user) {
      write(key, null);
      form.setData((current) => ({ ...current, ...(kept.data as Partial<T>) }));
      setRestored(true);
    }
    return router.on("before", (event) => {
      const { data, isDirty, except: hidden } = latest.current;
      if (event.detail.visit.method !== "get" && isDirty) {
        write(key, { user, sent: true, data: safe(data, hidden) as Record<string, unknown> });
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name, user]);

  return Object.assign(form, { restored });
}
