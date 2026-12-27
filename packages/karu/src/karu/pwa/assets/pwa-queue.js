/* Forms that wait for a connection. The worker keeps and sends them: see sw-queue.js.
 *
 *   <form method="post" data-pwa-queue>             is kept when the server can't be reached
 *   <form method="post" data-pwa-queue="New order"> the same, with a label for your own list
 *   <form method="post" data-pwa-queue data-pwa-keep> is not emptied once it is kept
 *   <input data-pwa-private>                        a form with this is never kept
 *   <p data-pwa-queue-status="waiting" hidden>      shows while forms are waiting; also "expired",
 *                                                   "sent", "refused" and "failed"
 *
 * Other scripts use `karuPwa.queue()`, `queued()`, `discard()`, `retry()` and `connected()`. */

(() => {
  const pwa = window.karuPwa;
  const { worker: workerUrl } = document.currentScript.dataset;
  const LEFT = "karu-pwa-left-"; // cookies that name who has logged out
  const METHODS = ["POST", "PUT", "PATCH", "DELETE"];

  let registration = null;
  // Without a worker nothing is ever kept, and forms work as usual.
  const canKeep = "serviceWorker" in navigator && "locks" in navigator && "indexedDB" in window;
  const ready = canKeep
    ? navigator.serviceWorker.ready.then((found) => (registration = found))
    : Promise.reject(new Error("This browser can't keep forms."));

  /** Wait for the worker, but not for one that a first visit without a connection never gets. */
  const soon = () =>
    Promise.race([
      ready,
      new Promise((_, reject) => {
        setTimeout(reject, 5_000, new Error("The service worker is not there yet."));
      }),
    ]);

  /** Ask the worker to do something. See its `actions`. */
  const ask = (action, given) => pwa.ask({ type: "karu:queue", action, ...given });

  // Whose page this is

  const meta = document.querySelector('meta[name="karu-user"]');
  // The mark is null when the server couldn't tell, as before it has checked a remember cookie.
  let owner = meta && {
    mark: meta.getAttribute("content"),
    session: meta.dataset.session,
    since: Number(meta.dataset.at), // when the server last knew that they were signed in
  };

  // All sessions that this user had on this page. Their CSRF tokens can be in its forms.
  let sessions = new Set([owner?.session]);

  const cookies = () => document.cookie.split("; ").map((pair) => pair.split("="));

  async function printOf(token) {
    const bytes = new TextEncoder().encode(decodeURIComponent(token));
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    return Array.from(digest.subarray(0, 8), (byte) => byte.toString(16).padStart(2, "0")).join("");
  }

  /** Whether nobody signed in or out since the session `print`. Each of them changes the cookie. */
  async function isStill(print) {
    const token = cookies().find(([name]) => name === "XSRF-TOKEN")?.[1];
    // The cookie of an expired session is gone. The page still belongs to the same user.
    return !token || (await printOf(token)) === print;
  }

  /** The mark for what this page keeps, or null when it can't be told whose it would be. */
  async function currentMark() {
    return owner && (await isStill(owner.session)) ? owner.mark : null;
  }

  /** In an Inertia app, people sign in and out without a new page. */
  async function followLogin() {
    await ready;
    const hasSession = cookies().some(([name]) => name === "XSRF-TOKEN");
    if (!hasSession || (await currentMark()) !== null) return;
    const who = await ask("who");
    if (!who?.owners.length) return; // until it is known, nothing is kept
    owner = { mark: who.owners[0], session: who.session, since: who.at };
    guestSession = null;
    sessions = new Set([who.session]);
    sent = failed = false; // that was somebody else's
    pwa.update({ correcting: null });
    await wake();
  }

  /** Go on when the same user has another session by now, from another tab or a new login. */
  async function followSession() {
    if (!owner || (await currentMark()) !== null || (await isExpired())) return;
    const who = await ask("who");
    if (who?.owners.includes(owner.mark)) seen(who);
  }

  /** The user of this page is still signed in, maybe with another session. */
  const seen = ({ session, at }) => Object.assign(owner, { session, since: at });

  async function forgetWhoLeft() {
    const left = cookies().filter(([name]) => name.startsWith(LEFT));
    await ask("open", { left: left.map(([name, at]) => [name.slice(LEFT.length), at]) });
    for (const [name] of left) document.cookie = `${name}=; Max-Age=0; Path=/`;
  }

  // The list

  let sent = false;
  let failed = false;
  // When the session of this page's user has expired: the one that the browser has got since. The
  // page still is that user's, but only until somebody signs in.
  let guestSession = null;
  const isExpired = async () => guestSession !== null && isStill(guestSession);

  /** The mark of this page's user, also after their session has expired. */
  const pageMark = async () => (await currentMark()) ?? ((await isExpired()) ? owner.mark : null);

  async function forms() {
    const mark = await pageMark();
    return mark === null ? [] : ask("list", { owner: mark });
  }

  function render() {
    const { waiting, refused, ...queue } = pwa.state.queue;
    const shown = { ...queue, waiting: waiting > 0, refused: refused > 0 };
    for (const element of document.querySelectorAll("[data-pwa-queue-status]")) {
      element.hidden = !shown[element.dataset.pwaQueueStatus];
    }
  }

  async function refresh() {
    const all = await forms();
    const count = (state) => all.filter((form) => form.state === state).length;
    const waiting = count("waiting");
    const refused = count("refused");
    const queue = {
      waiting,
      refused,
      expired: waiting > 0 && (await isExpired()),
      sent: sent && !waiting && !refused,
      failed,
      ids: Object.freeze(all.map((form) => `${form.id} ${form.state}`)), // for Karu's own notice
    };
    if (waiting !== pwa.state.queue.waiting) wait = SOON;
    pwa.update({ queue: Object.freeze(queue) });
    later();
  }

  // The browser tells when the network is back, but not when the server is. So ask now and then.
  const SOON = 15_000;
  let wait = SOON;
  let timer;
  function later() {
    clearTimeout(timer);
    const { waiting, expired: needsLogin } = pwa.state.queue;
    if (!waiting || needsLogin || document.visibilityState !== "visible") return;
    timer = setTimeout(() => {
      wait = Math.min(wait * 2, 300_000);
      look();
    }, wait);
  }

  /** Delete the forms of who logged out, have the others sent, and show how many there are. */
  async function wake() {
    await ready;
    await forgetWhoLeft();
    await followSession();
    await refresh();
  }

  const dataOf = ({ type, body }) => {
    if (type === "application/json") return JSON.parse(body);
    const data = {};
    for (const [name, value] of new URLSearchParams(body)) {
      data[name] = Object.hasOwn(data, name) ? [data[name], value].flat() : value;
    }
    return data;
  };

  // Keeping a form

  function encode(data) {
    if (!(data instanceof FormData || data instanceof URLSearchParams)) {
      const { _token, ...rest } = data;
      return { type: "application/json", body: JSON.stringify(rest) };
    }
    const fields = new URLSearchParams();
    for (const [name, value] of data) {
      if (typeof value !== "string") throw new TypeError("A form with files can't wait.");
      // The token is of a login that may be over by then. Line ends are as in any sent form.
      if (name !== "_token") fields.append(name, value.replace(/\r\n|\r|\n/g, "\r\n"));
    }
    return { type: "application/x-www-form-urlencoded", body: fields.toString() };
  }

  /** What a correction was for has been sent or deleted meanwhile, so nobody knows if it is
   *  still wanted. */
  class SettledError extends Error {
    name = "SettledError";
  }

  async function keep(
    {
      url,
      method = "POST",
      data = {},
      label = "",
      id = crypto.randomUUID(),
      page,
      about,
      corrects,
    },
    fields,
  ) {
    const opens = page && new URL(page, document.baseURI);
    if (opens && opens.origin !== location.origin) {
      throw new TypeError("The page of a form must be of this site.");
    }
    const target = new URL(url, document.baseURI);
    const verb = method.toUpperCase();
    if (target.origin !== location.origin) throw new TypeError("Only forms of this site can wait.");
    if (!METHODS.includes(verb)) throw new TypeError(`A ${verb} form can't wait.`);
    const form = { id, url: target.href, method: verb, label, page: opens?.href, about, fields };
    Object.assign(form, encode(data));
    const mark = await pageMark();
    if (mark === null) throw new Error("This page doesn't say who is signed in.");
    await forgetWhoLeft();
    const own = { ...form, owner: mark, session: owner.session };
    const added = await ask("add", { form: own, corrects, since: owner.since });
    if (added === "left") throw new Error("The user of this page has logged out.");
    if (!added) throw new Error("There is no room for another form.");
    if (added === "settled") throw new SettledError("The refused form is gone.");
    return id;
  }

  function setFailed(value) {
    failed = value;
    pwa.update({ queue: Object.freeze({ ...pwa.state.queue, failed }) });
  }

  async function queue(form, fields) {
    setFailed(false);
    try {
      await soon();
      return await keep(form, fields);
    } catch (error) {
      failed = true;
      throw error;
    } finally {
      // A form that is stored stays stored, also when the page can't count the forms now.
      if (registration) await refresh().catch((error) => console.debug("Karu PWA:", error));
      else setFailed(failed);
    }
  }

  Object.assign(pwa, {
    /** For Karu's own notice: the form that could not be sent, its button, and the reason:
     *  "failed", "ended" (the login) or "nothing" (there is nothing to fill in, so none is lost). */
    lastForm: null,

    /** Keep a form and send it as soon as the server answers. Resolves to its id.
     *
     * If you have tried to send it yourself, with an `X-Karu-Submission` header, give that `id`:
     * then `OncePerSubmission()` knows a form whose answer got lost on the way.
     *
     * With `corrects`, the id of a refused form, this one takes its place. If that one was sent or
     * deleted meanwhile, the error's `name` is "SettledError". */
    queue: (form) => {
      pwa.lastForm = null;
      return queue(form);
    },

    /** For Karu's own scripts: what a form of the page is about, such as a line of a table. */
    aboutOf: (form) =>
      JSON.stringify(
        Array.from(form.elements)
          .filter(({ type, name }) => type === "hidden" && name && name !== "_token")
          .map(({ name, value }) => [name, value])
          .sort(),
      ),

    /** The forms of the signed-in user that are waiting or were refused, oldest first.
     *
     * All guests of a device are the same user. `isOfThisVisit` is false for a form that may be
     * of another guest: don't show what is in it. */
    async queued() {
      await ready;
      return (await forms()).map(({ owner: mark, session, type, body, ...form }) => ({
        ...form,
        data: dataOf({ type, body }),
        isOfThisVisit: mark !== "" || session === owner.session,
      }));
    },

    async discard(id) {
      await ready;
      await ask("discard", { id, owner: owner?.mark });
    },

    /** Send a refused form again as it is. */
    async retry(id) {
      await ready;
      await ask("retry", { id, owner: owner?.mark });
    },

    /** Whether the server answers. `state.online` only says that there is some network. */
    async connected() {
      try {
        const answer = await fetch(workerUrl, {
          method: "HEAD",
          cache: "no-store",
          redirect: "error", // the login page of a hotel's network, for example
          signal: AbortSignal.timeout(5_000),
        });
        return answer.status < 500;
      } catch {
        return false;
      }
    },
  });

  // Forms in the page

  const SECRET = /password|one-time-code|(^|\s)cc-/;

  // A "show password" button makes a text field of a password field. It stays one for us.
  const passwords = new WeakSet();
  const remember = (changes) => {
    for (const { target, oldValue } of changes) {
      if (oldValue?.toLowerCase() === "password") passwords.add(target);
    }
  };
  const types = new MutationObserver(remember);
  types.observe(document, { subtree: true, attributeFilter: ["type"], attributeOldValue: true });

  const isPrivate = (field) =>
    ["password", "file"].includes(field.type) ||
    passwords.has(field) ||
    SECRET.test(field.getAttribute("autocomplete") || "") ||
    field.closest("[data-pwa-private]") !== null;

  /** An attribute of the form, or of the button that sent it, which goes first. */
  const setting = (form, button, name) =>
    button?.getAttribute(`form${name}`) ?? form.getAttribute(name) ?? "";

  /** Whether the form sends something to this site. */
  function isOurs(form, button) {
    const target = new URL(setting(form, button, "action") || location.href, document.baseURI);
    return (
      setting(form, button, "method").toLowerCase() === "post" && target.origin === location.origin
    );
  }

  function canWait(form) {
    remember(types.takeRecords());
    return (
      registration?.active &&
      owner &&
      form.matches("[data-pwa-queue]") &&
      !form.closest("[data-pwa-private]") &&
      ![...form.elements].some(isPrivate)
    );
  }

  const NO_INPUT = ["hidden", "submit", "button", "reset", "image"];

  /** Whether a person can have filled in something. "Log out" is a form without that. */
  const hasInput = (form) =>
    Array.from(form.elements).some(
      (field) => field.matches("input, select, textarea") && !NO_INPUT.includes(field.type),
    );

  /** Put the token of the user's new session into a form that has the one of an older session. */
  async function renewToken({ session, token }) {
    if (sessions.has(session)) return;
    for (const field of document.querySelectorAll('input[type="hidden"][name="_token"]')) {
      if (sessions.has(await printOf(encodeURIComponent(field.value)))) field.value = token;
    }
    sessions.add(session);
  }

  /** Ask the server whether a form can be sent now. Null without an answer, "ended" when the
   *  login of this page is over, and otherwise "ready". */
  async function askServer() {
    if (registration?.active && typeof owner?.mark === "string") {
      const known = await currentMark();
      const late = new Promise((resolve) => setTimeout(resolve, 5_000, null));
      const who = await Promise.race([ask("who"), late]).catch(() => null);
      if (who?.owners.includes(owner.mark)) {
        seen(who);
        await renewToken(who);
        return "ready";
      }
      if (who && owner.mark) {
        // Without `known`, somebody may have logged out in another tab, and wants nothing kept.
        const isNobody = !who.owners.length || who.owners.includes("");
        if (isNobody && known !== null) guestSession = who.session ?? owner.session;
        return "ended";
      }
      if (who) return "ready";
    }
    return (await pwa.connected()) ? "ready" : null;
  }

  const checking = new Set();
  const passing = new Set();

  /** Let the browser submit the form itself, with its redirect and its messages. */
  function pass(form, button) {
    passing.add(form);
    const isOff = button?.disabled; // by a script of the page, against a second click
    if (isOff) button.disabled = false; // or its name and value would not be sent
    try {
      HTMLFormElement.prototype.requestSubmit.call(form, button?.isConnected ? button : null);
    } finally {
      if (isOff) button.disabled = true;
      passing.delete(form);
    }
  }

  const NO_TEXT = [...NO_INPUT, "checkbox", "radio", "range"];

  /** Whether a form is blank after a reset. One that changes something would show old values. */
  const isBlankAfterReset = (form) =>
    ![...form.elements].some(
      (field) =>
        !field.matches(":disabled") &&
        ((field.matches("input, textarea") &&
          !NO_TEXT.includes(field.type) &&
          field.defaultValue.trim() !== "") ||
          (field.matches("select") &&
            Array.from(field.options).some((option, at) => at > 0 && option.defaultSelected))),
    );

  /** What the person sees in the form, as pairs of a label and a text, for the list. */
  function visibleFields(form) {
    const plain = (element) => {
      const copy = element?.cloneNode(true);
      for (const control of copy?.querySelectorAll("select, textarea, button") ?? []) control.remove();
      return copy?.textContent.replace(/\s+/g, " ").trim() || "";
    };
    const pairs = [];
    for (const field of form.elements) {
      if (!field.name || field.matches(":disabled, button, fieldset, output, object")) continue;
      if (NO_INPUT.includes(field.type)) continue;
      const own = field.getAttribute("aria-label") || plain(field.labels?.[0]) || field.name;
      if (field.type === "checkbox" || field.type === "radio") {
        if (!field.checked) continue;
        pairs.push([plain(field.closest("fieldset")?.querySelector("legend")) || field.name, own]);
      } else if (field.matches("select")) {
        pairs.push([own, Array.from(field.selectedOptions, plain).join(", ")]);
      } else {
        pairs.push([own, field.value]);
      }
    }
    return pairs;
  }

  /** What a form of this page has kept last, if it still shows that. */
  const kept = new WeakMap();
  document.addEventListener("reset", ({ target }) => kept.delete(target));

  /** Whether nothing was changed since the form was kept, so it is the same one and not another. */
  async function isTheSame(form, { url, data }) {
    const last = kept.get(form);
    if (!last || last.url !== url || last.body !== encode(data).body) return false;
    const same = (await forms()).find(({ id }) => id === last.id);
    return same?.state === "waiting";
  }

  /** Whether an older form for this address still waits, after another attempt to send it. */
  async function isBehind(url) {
    if (!pwa.state.queue.waiting || (await currentMark()) === null) return false;
    const enough = new Promise((resolve) => setTimeout(resolve, 10_000));
    await Promise.race([ask("send"), enough]);
    return (await forms()).some((other) => other.state === "waiting" && other.url === url);
  }

  async function keepOrPass(form, button) {
    // What is in the form now. While the server is asked, the person may go on typing.
    const data = new FormData(form, button);
    const fields = visibleFields(form);
    const target = setting(form, button, "action") || location.href;
    const url = new URL(target, document.baseURI).href;
    const label = form.dataset.pwaQueue || document.title;
    const page = location.href;
    pwa.lastForm = { form, button, reason: "failed" };
    const about = pwa.aboutOf(form);
    // A message about an earlier correction would hide what comes of this form.
    if (!["open", undefined].includes(pwa.state.correcting?.state)) pwa.update({ correcting: null });
    const { pwaCorrects: corrects } = form.dataset;
    if (corrects) {
      // Always through the worker, which puts it in the place of the refused one at once.
      let state = null;
      try {
        const id = await queue({ corrects, url, data, label, page, about }, fields);
        leave(form, { id, url, data });
      } catch (error) {
        if (error.name !== "SettledError") throw error;
        setFailed(false); // the person decides whether to send it as a new one
        state = "settled";
      }
      delete form.dataset.pwaCorrects;
      return pwa.update({ correcting: state && Object.freeze({ state, reasons: [] }) });
    }
    if (await isTheSame(form, { url, data }).catch(() => false)) return look();
    const answer = await askServer();
    const isReady = answer === "ready";
    if (isReady && !(await isBehind(url).catch(() => false))) return pass(form, button);
    if (answer === "ended") {
      pwa.lastForm.reason = "ended";
      if ((await pageMark()) === null) return canTell() ? setFailed(true) : pass(form, button);
    }
    let id;
    try {
      id = await queue({ url, data, label, page, about }, fields);
    } catch (error) {
      // There is no room to queue behind the others, or nothing would tell that it isn't sent.
      if (isReady || (answer === "ended" && !canTell())) return pass(form, button);
      throw error;
    }
    leave(form, { id, url, data });
  }

  /** Empty a form that is kept, or remember what it shows. */
  function leave(form, { id, url, data }) {
    const options = { bubbles: true, cancelable: true, detail: { id } };
    if (!form.dispatchEvent(new CustomEvent("karu:queued", options))) return;
    if (!form.matches("[data-pwa-keep]") && isBlankAfterReset(form)) {
      HTMLFormElement.prototype.reset.call(form);
    } else {
      kept.set(form, { id, url, body: encode(data).body });
    }
  }

  /** A form that is never kept, as one with a photo or a password. Without a connection the
   *  browser would show its error page in place of it, and without a login the server would refuse
   *  it. So it stays as it is, to be sent again. */
  async function holdOrPass(form, button) {
    // The check itself can fail, such as behind a proxy. So the second time, the browser decides.
    if (held.delete(form) && navigator.onLine) {
      // A form can't be submitted again while its "submit" event is still going on.
      setTimeout(pass, 0, form, button);
      return;
    }
    const answer = await askServer();
    const isFilled = hasInput(form);
    // A form without a token needs no login, and one without input has nothing to lose.
    const needsLogin = isFilled && form.elements.namedItem("_token") !== null;
    if (answer === "ready" || (answer === "ended" && !needsLogin)) return pass(form, button);
    if (answer === null) held.add(form);
    pwa.lastForm = { form, button, reason: answer ?? (isFilled ? "failed" : "nothing") };
    setFailed(true);
  }
  const held = new WeakSet();

  /** Whether the page would say that a form was held. Otherwise its button would seem dead. */
  const canTell = () =>
    pwa.showQueue !== undefined ||
    document.querySelector('[data-pwa-queue-status="failed"]') !== null;

  // The page's own listeners have already seen a form that is passed on.
  const skip = (event) => passing.has(event.target) && event.stopImmediatePropagation();
  addEventListener("submit", skip, true);

  // On the window, so that the listeners of the document have had their say too.
  addEventListener("submit", (event) => {
    const { target: form, submitter } = event;
    if (event.defaultPrevented || !isOurs(form, submitter)) return;
    const waits = canWait(form);
    if (!waits && !canTell()) return;
    event.preventDefault();
    if (checking.has(form)) return; // a second click
    checking.add(form);
    setFailed(false);
    (waits ? keepOrPass : holdOrPass)(form, submitter)
      .catch((error) => console.debug("Karu PWA:", error)) // the page shows it as "failed"
      .finally(() => checking.delete(form));
  });

  // When to look

  const quietly = (work) => () => work().catch((error) => console.debug("Karu PWA:", error));
  const look = quietly(wake);

  const nothing = { waiting: 0, refused: 0, expired: false, sent: false, failed: false, ids: [] };
  pwa.update({ queue: Object.freeze(nothing) });
  pwa.addEventListener("change", render);
  navigator.serviceWorker?.addEventListener("message", ({ data }) => {
    if (data?.type !== "karu:queue" || data.owner !== owner?.mark) return;
    if ("expired" in data) {
      // Without a session, the server can't read the one of this page.
      guestSession = data.session ?? owner.session;
      return quietly(refresh)();
    }
    if (data.state === "sent") sent = true;
    if (data.state === "waiting") sent = false;
    const { id, state } = data;
    pwa.dispatchEvent(new CustomEvent("queue", { detail: { id, state } }));
    quietly(refresh)();
  });
  addEventListener("online", look);
  addEventListener("pageshow", ({ persisted }) => persisted && look());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") look();
    else later(); // stops
  });
  document.addEventListener("inertia:navigate", quietly(followLogin));
  look();
})();
