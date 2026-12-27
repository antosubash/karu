/* Forms that wait for a connection. The page's side is in pwa-queue.js.
 *
 * Only this worker reads, stores and sends them, so that no two tabs send the same form. Each form
 * has the mark of the user whose page it was filled in on. Before it sends, the worker asks the
 * server who is signed in now, and gets their CSRF token with the answer. A form of somebody else
 * waits. If the user changes after that, the token no longer fits and the server refuses it. */

(() => {
  const { settled, inStore, forget, forgetWhoLeft } = karuStore;
  const NAME = "karu-pwa-queue"; // of the lock and of the background sync
  const MAX_AGE = 7 * 86_400_000; // the same as KEEP_FORMS_FOR in owner.py
  const MAX_FORMS = 50; // for each user
  const MAX_SIZE = 1_000_000; // bytes of one form
  const MAX_ERRORS = 5; // of the app itself. One form that it can't handle must not hold up others

  /** All forms, oldest first, without those that are too old by now. */
  async function currentForms() {
    const forms = await karuStore.keep("forms", ({ created }) => created > Date.now() - MAX_AGE);
    return forms.sort((a, b) => a.created - b.created);
  }

  /** Change a form, unless it was deleted meanwhile. Without `changes`, delete it. */
  const settle = (id, changes) =>
    inStore("forms", "readwrite", async (store) => {
      const form = await settled(store.get(id));
      if (form && changes) store.put({ ...form, ...changes });
      else store.delete(id);
    });

  /** Ask the server who is signed in now. It may start or renew the session. Null without an answer.
   *
   * Without `owners`, the server can't read the visitor's session, as when it has expired. */
  async function askWho() {
    try {
      const answer = await fetch(karu.session, {
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: AbortSignal.timeout(20_000),
      });
      if (answer.status === 409) return { owners: [] };
      return answer.ok ? await answer.json() : null;
    } catch {
      return null;
    }
  }

  /** Ids of forms whose page waits for the answer, to go where it leads. */
  const awaited = new Set();

  async function post(form, token, isAwaited) {
    try {
      return await fetch(form.url, {
        method: form.method,
        body: form.body,
        headers: {
          Accept: "application/json", // so a refusal is an error and not a redirect
          "Content-Type": form.type,
          "X-CSRF-Token": token,
          "X-Karu-Submission": form.id,
          // Mostly nobody sees the answer, and StartSession() drops its messages. Otherwise it
          // keeps them, and names the page of a redirect in a header that a script can read.
          "X-Karu-Queued": isAwaited ? "awaited" : "1",
        },
        // Or it would be this script, and a `back()` of the server would lead to its source.
        referrer: form.page ?? "about:client",
        redirect: "manual", // to leave the messages of others for the next page
        signal: AbortSignal.timeout(60_000),
      });
    } catch {
      return null; // maybe the server did get it, so the id stays the same
    }
  }

  const mayPass = ({ status, headers }) =>
    [408, 419, 425, 429].includes(status) ||
    status >= 500 ||
    (status === 409 && headers.has("Retry-After")); // OncePerSubmission: still being handled

  /** Do with a form what its answer says, and return its new state. */
  async function conclude(form, answer) {
    if (answer.ok || answer.type === "opaqueredirect") {
      await settle(form.id, null);
      return "sent";
    }
    const serverErrors = (form.serverErrors ?? 0) + (answer.status === 500 ? 1 : 0);
    if (mayPass(answer) && serverErrors < MAX_ERRORS) {
      if (answer.status === 500) await settle(form.id, { serverErrors });
      return "waiting";
    }
    const told = await answer.json().catch(() => null);
    await settle(form.id, {
      state: "refused",
      status: answer.status,
      message: String(told?.message ?? ""),
      errors: told?.errors ?? {},
    });
    return "refused";
  }

  async function tell(detail) {
    const pages = await clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const page of pages) page.postMessage({ type: "karu:queue", ...detail });
  }

  /** Whether nobody is signed in, so that the session of a form's user must have expired. */
  const isNobody = ({ owners }) => !owners.length || owners.includes("");

  /** The whole address, or null for one that makes no sense. */
  function addressOf(location, base) {
    try {
      return new URL(location, base).href;
    } catch {
      return null;
    }
  }

  /** Send what may be sent now. Returns false if some of it has to be tried again later. */
  async function sendForms() {
    await forgetWhoLeft();
    const waiting = (await currentForms()).filter(({ state }) => state === "waiting");
    if (!waiting.length) return true;
    let who = await askWho();
    let all = who !== null;
    const behind = new Set(); // addresses with an older form that still waits, for each user
    const away = new Set(); // users whose forms wait for a login
    for (const { id, owner, url } of waiting) {
      if (!who) return false;
      // Two changes of the same thing must not arrive the other way round.
      const place = `${owner} ${url}`;
      if (behind.has(place)) continue;
      if (!who.owners.includes(owner)) {
        behind.add(place);
        if (owner && isNobody(who) && !away.has(owner)) {
          await tell({ owner, expired: true, session: who.session });
        }
        away.add(owner);
        continue;
      }
      const form = await inStore("forms", "readonly", (store) => settled(store.get(id)));
      if (form?.state !== "waiting") continue; // deleted while the others were sent
      // Only for this attempt. Later the page may be gone, and nobody would see the message.
      const isAwaited = awaited.delete(id);
      let answer = await post(form, who.token, isAwaited);
      if (answer?.status === 419) {
        who = await askWho();
        if (!who) return false;
        if (!who.owners.includes(owner)) {
          behind.add(place);
          continue;
        }
        answer = await post(form, who.token, isAwaited);
      }
      if (!answer) return false;
      const state = await conclude(form, answer);
      const location = answer.headers.get("X-Karu-Location");
      await tell({ id, owner, state, location: location && addressOf(location, url) });
      if (state === "waiting") {
        all = false;
        behind.add(place);
      }
      if (answer.status === 429) return false;
    }
    return all;
  }

  // The lock also covers an old worker that still runs while a new one takes over.
  const send = () => navigator.locks.request(NAME, sendForms);

  /** Send now, and if that fails when the browser says that there is a connection again. */
  async function sendOrWait() {
    if (await send().catch(() => false)) return;
    await self.registration.sync?.register(NAME).catch(() => {}); // only in Chromium
  }

  /** What a page can ask for. */
  const actions = {
    async open({ left }) {
      await forget(left);
    },
    /** Keep a form. False without room for it, and "settled" when what it corrects is gone. */
    async add({ form, corrects, isAwaited }) {
      if ((await forgetWhoLeft()).includes(form.owner)) {
        throw new Error("The user of this form has just logged out.");
      }
      if (new Blob([form.body]).size > MAX_SIZE) return false;
      await currentForms(); // deletes the old ones
      const kept = { ...form, created: Date.now(), state: "waiting" };
      // Counted and added in one transaction, because another tab may add one at the same time.
      const added = await inStore("forms", "readwrite", async (store) => {
        const own = (await settled(store.getAll())).filter(({ owner }) => owner === form.owner);
        if (corrects) {
          const refused = own.find(({ id }) => id === corrects);
          if (refused?.state !== "refused") return "settled";
          store.delete(corrects);
        } else if (own.length >= MAX_FORMS) {
          return false;
        }
        store.add(kept);
        return true;
      });
      if (added !== true) return added;
      if (isAwaited) awaited.add(form.id);
      await tell({ id: form.id, owner: form.owner, state: "waiting" });
      return true;
    },
    async list({ owner }) {
      return (await currentForms()).filter((form) => form.owner === owner);
    },
    async discard({ id, owner }) {
      await settle(id, null);
      await tell({ id, owner, state: "discarded" });
    },
    async retry({ id, owner }) {
      await settle(id, {
        state: "waiting",
        status: null,
        message: "",
        errors: {},
        serverErrors: 0,
      });
      await tell({ id, owner, state: "waiting" });
    },
    /** Send now. The answer comes when that is done, whatever came of it. */
    async send() {
      await sendOrWait();
    },
    /** Only wait until the attempts that are under way are over. */
    async settled() {
      await navigator.locks.request(NAME, () => {});
    },
    who: askWho,
  };

  self.addEventListener("message", (event) => {
    const { type, action, ...given } = event.data || {};
    if (type !== "karu:queue" || !Object.hasOwn(actions, action)) return;
    const [port] = event.ports;
    const answer = async () => {
      try {
        port.postMessage({ result: await actions[action](given) });
      } catch (error) {
        port.postMessage({ error: String(error) });
      }
      if (["open", "add", "retry"].includes(action)) await sendOrWait();
      awaited.delete(given.form?.id); // it may still wait behind another one
    };
    event.waitUntil(answer());
  });

  self.addEventListener("sync", (event) => {
    if (event.tag !== NAME) return;
    const attempt = async () => {
      // The browser tries again later when this fails.
      if (!(await send())) throw new Error("Some forms are still waiting.");
    };
    event.waitUntil(attempt());
  });
})();
