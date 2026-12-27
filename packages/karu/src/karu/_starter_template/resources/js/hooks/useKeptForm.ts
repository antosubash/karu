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
// Whole words of a name, so that "discard_reason" or "secretary" are ordinary fields.
const SECRET_WORDS = new Set(
  ["password", "passwd", "pwd", "passphrase", "passcode", "secret", "token", "key", "pin"].concat(
    ["card", "cvc", "cvv", "iban", "otp", "ssn"],
  ),
);
/** What makes a "code" a secret one, as in "recovery_code" but not "postal_code". */
const CODE_WORDS = ["access", "auth", "backup", "factor", "recovery", "reset", "security"].concat(
  ["verification"],
);
// The same written as one word, such as "clientsecret" or "cardnumber".
const RUN_TOGETHER =
  /password|passwd|passphrase|passcode|apikey|privatekey|secretkey|clientsecret|(access|auth|api|refresh|reset)token|creditcard|cardnumber|onetime|cvv|cvc/;

/** Whether a field's name says that it holds a secret. */
function isSecret(name: string): boolean {
  const written = name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/);
  // Also without a number or a plural "s" at the end, as in "cvv2" or "recovery_codes".
  const words = written.flatMap((word) => [word, word.replace(/\d+$/, "").replace(/s$/, "")]);
  if (words.some((word) => SECRET_WORDS.has(word)) || RUN_TOGETHER.test(written.join(""))) {
    return true;
  }
  if (!words.includes("code")) return false;
  return written.length === 1 || words.some((word) => CODE_WORDS.includes(word));
}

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
  if (Array.isArray(value)) {
    return value.map((item) => safe(item, except)).filter((item) => item !== undefined);
  }
  if (value === null || typeof value !== "object") return value;
  if (Object.getPrototypeOf(value) !== Object.prototype) return undefined; // a File, say
  return Object.fromEntries(
    Object.entries(value)
      .filter(([name]) => !isSecret(name) && !except.includes(name))
      .map(([name, item]) => [name, safe(item, except)]),
  );
}

/** The kept values over the form's own, which still has the fields that weren't kept. */
function merged(current: unknown, kept: unknown): unknown {
  if (Array.isArray(kept)) {
    const items = Array.isArray(current) ? current : [];
    return kept.map((item, index) => merged(items[index], item));
  }
  if (kept === null || typeof kept !== "object") return kept;
  const result = { ...(current as Record<string, unknown> | undefined) };
  for (const [name, item] of Object.entries(kept)) result[name] = merged(result[name], item);
  return result;
}

const isLogout = (url: URL) => url.pathname.endsWith("/logout");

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
  // Whichever button logs out, nothing stays behind for whoever uses the tab next.
  router.on("before", (event) => {
    if (isLogout(event.detail.visit.url)) forgetKeptForms();
  });
  router.on("success", answered);
  router.on("error", answered); // a page with validation errors: the form still has the text
}

// As soon as the app loads, so that a logout is seen before any such form was shown.
if (typeof window !== "undefined") watch();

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
    // With the address, so that the forms of two records don't share what was typed.
    const key = `${PREFIX}${name}:${window.location.pathname}`;
    const kept = read(key);
    if (kept && !kept.sent && kept.user === user) {
      write(key, null);
      form.setData((current) => merged(current, kept.data) as T);
      setRestored(true);
    }
    return router.on("before", (event) => {
      const { data, isDirty, except: hidden } = latest.current;
      const { method, url } = event.detail.visit;
      if (method === "get" || isLogout(url)) return;
      setRestored(false); // it is being sent again
      if (isDirty) {
        write(key, { user, sent: true, data: safe(data, hidden) as Record<string, unknown> });
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name, user]);

  return Object.assign(form, { restored });
}
