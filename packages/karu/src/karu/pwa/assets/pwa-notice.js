/* Tells about forms that wait for a connection, with a list of them. It is loaded after
 * pwa-queue.js, unless the app has PWA(form_notice=False).
 *
 *   <button data-pwa-queue-open hidden>       opens the list; shows while there is something in it
 *   <p data-pwa-queue-status="waiting" hidden> replaces the notice for this state, see pwa-queue.js
 *
 * It is a shadow tree, so the styles of the page and these leave each other alone. While the notice
 * shows, `--karu-pwa-notice` on <html> is the room it takes at the end of the screen. */

(() => {
  const pwa = window.karuPwa;
  const { dataset } = document.currentScript;
  const texts = JSON.parse(dataset.texts);
  const GAP = 8; // to what is above the notice
  const CLOSED = "karu-pwa-notice-closed";

  /** Make an element. Everything that people typed goes in as text and never as HTML. */
  function make(name, properties = {}, ...children) {
    const element = Object.assign(document.createElement(name), properties);
    element.append(...children);
    return element;
  }
  const button = (text, onclick, className = "") =>
    make("button", { type: "button", onclick, className }, text);

  const quietly = (work) => work().catch((error) => console.debug("Karu PWA:", error));

  // The notice

  const message = make("p", { role: "status" });
  const reasons = make("ul", { className: "reasons" });
  const show = button(texts.show, () => pwa.showQueue(), "main");
  const resend = button(
    texts.again,
    () => {
      const { form, button: sender } = pwa.lastForm;
      form.requestSubmit(sender?.isConnected ? sender : null);
    },
    "main",
  );
  const reload = button(texts.reload, () => location.reload(), "main");
  // In a new tab, so that the form of this page stays filled in.
  const login = button(texts.login, () => open(location.href, "_blank", "noopener"), "main");
  const close = button("×", () => dismiss(), "close");
  close.setAttribute("aria-label", texts.dismiss);
  const notice = make("div", { className: "notice", hidden: true }, message, reasons, login, resend, show, reload, close);

  // The list

  const title = make("h2", { id: "title", tabIndex: -1 }, texts.title);
  const items = make("ul");
  const nothing = make("p", { hidden: true }, texts.empty);
  const done = button(texts.close, () => dialog.close());
  const dialog = make("dialog", {}, title, nothing, items, done);
  dialog.setAttribute("aria-labelledby", "title");

  // The question before a logout, which deletes the forms

  const unsent = make("p", { id: "unsent", role: "status" });
  const sendNow = button(texts.sendNow, () => quietly(sendAll), "main");
  const look = button(texts.show, () => {
    question.close();
    quietly(pwa.showQueue);
  });
  const leave = button(texts.logOut, () => question.close("yes"));
  const stay = button(texts.cancel, () => question.close());
  const choices = make("div", { className: "actions" }, sendNow, look, leave, stay);
  const heading = make("h2", { id: "question" }, texts.logOutTitle);
  const question = make("dialog", {}, heading, unsent, choices);
  question.setAttribute("aria-labelledby", "question");
  question.setAttribute("aria-describedby", "unsent");

  async function sendAll() {
    sendNow.disabled = true;
    try {
      await pwa.ask({ type: "karu:queue", action: "send" });
      if (!(await pwa.queued()).length) return question.close("yes");
    } finally {
      sendNow.disabled = false;
      sendNow.hidden = !(await countForms()).waiting; // a refused one needs a correction
      unsent.textContent = texts.notAll;
      // A disabled button loses the focus. Leave it where the person has moved it meanwhile.
      if (!host.shadowRoot.activeElement) (sendNow.hidden ? look : sendNow).focus();
    }
  }

  /** How many forms there are now. Without an answer in time, how many this page knows of. */
  async function countForms() {
    const late = new Promise((resolve) => setTimeout(resolve, 1_000));
    const forms = await Promise.race([pwa.queued().catch(() => null), late]);
    if (!forms) return pwa.state.queue;
    const count = (name) => forms.filter(({ state }) => state === name).length;
    return { waiting: count("waiting"), refused: count("refused") };
  }

  const hasForms = ({ waiting, refused }) => waiting > 0 || refused > 0;

  /** Ask before a logout, if it would delete forms. Resolves to whether to log out. */
  pwa.confirmLogout = async () => {
    const counted = await countForms();
    if (question.open) return false;
    if (!hasForms(counted)) return true;
    unsent.textContent = texts.unsent;
    sendNow.hidden = !counted.waiting;
    question.returnValue = "";
    question.showModal();
    await new Promise((closed) => question.addEventListener("close", closed, { once: true }));
    return question.returnValue === "yes";
  };

  const host = make("div");
  host.dataset.karuPwaNotice = "";
  host.hidden = true; // until its styles are there
  const styles = make("link", { rel: "stylesheet", href: dataset.styles });
  // Also without them, or an open question would block the page unseen.
  for (const event of ["load", "error"]) styles.addEventListener(event, () => (host.hidden = false));
  host.attachShadow({ mode: "open" }).append(styles, notice, dialog, question);

  // What to say

  let shown = null;
  let justKept = false; // a form of this page
  let closed = null; // the notice that the person has closed, on this page only

  /** Whether the page says this itself. */
  const isSaid = (name) => document.querySelector(`[data-pwa-queue-status="${name}"]`) !== null;

  function current({ queue, correcting }) {
    const { waiting, refused, expired, sent, failed } = queue;
    if (failed && !isSaid("failed")) return "failed";
    // The answer to what the person has just done, before what is wrong with an older form.
    if (justKept && waiting && !expired && !isSaid("waiting")) return "waiting";
    if (correcting) return correcting.state;
    if (refused) return "refused"; // also when the page says it: only the list has a way out
    if (expired) return "expired";
    if (waiting) return isSaid("waiting") ? null : "waiting";
    return sent && !isSaid("sent") ? "sent" : null;
  }

  function dismiss() {
    closed = shown;
    // Forms can wait for days, so the next page doesn't start again with it.
    if (/^(waiting|expired|refused)/.test(shown)) sessionStorage.setItem(CLOSED, shown);
    render();
  }

  function render() {
    if (!host.isConnected) document.body.append(host);
    const { queue, correcting } = pwa.state;
    const name = current(pwa.state);
    shown = name && [name, ...queue.ids].join();
    if (closed !== shown) closed = null;
    const isClosed = shown !== null && [closed, sessionStorage.getItem(CLOSED)].includes(shown);
    if (shown && !isClosed) sessionStorage.removeItem(CLOSED);
    const visible = shown !== null && !isClosed;
    notice.hidden = !visible;
    notice.dataset.kind = name ?? "";
    // A screen reader reads what changes in here.
    const why = (name === "failed" && pwa.lastForm?.reason) || name;
    const text = visible ? texts[why] : "";
    if (message.textContent !== text) message.textContent = text;
    // Reasons that people need while they type, and not the button that would hide the form.
    const wrong = name === "open" ? correcting.reasons : [];
    reasons.replaceChildren(...wrong.map((text) => make("li", {}, text)));
    reasons.hidden = !wrong.length;
    login.hidden = why !== "ended";
    resend.hidden = name !== "failed" || !pwa.lastForm?.form.isConnected;
    const isOwn = ["sent", "open", "settled", "failed"].includes(name);
    show.hidden = isOwn || !hasForms(queue);
    reload.hidden = !["sent", "expired"].includes(name);
    for (const element of document.querySelectorAll("[data-pwa-queue-open]")) {
      element.hidden = !hasForms(queue);
    }
    if (dialog.open) quietly(fill);
  }

  new ResizeObserver(() => {
    const { style } = document.documentElement;
    const height = notice.offsetHeight;
    if (height) style.setProperty("--karu-pwa-notice", `${height + GAP}px`);
    else style.removeProperty("--karu-pwa-notice");
  }).observe(notice);

  // What is in the list

  const asText = (value) => (typeof value === "object" ? JSON.stringify(value) : String(value));

  /** What the person typed. A form of a script has no labels, so its names must do. */
  function valuesOf({ fields, data }) {
    const pairs = fields ?? Object.entries(data).map(([name, value]) => [name, asText(value)]);
    const filled = pairs.filter(([, value]) => value !== "");
    return filled.flatMap(([name, value]) => [make("dt", {}, name), make("dd", {}, value)]);
  }

  /** A button that asks once more, because a deleted form is gone. */
  function deleteButton(id) {
    const remove = button(texts.delete, () => {
      if (remove.dataset.sure) return quietly(() => pwa.discard(id));
      remove.dataset.sure = "yes";
      remove.textContent = texts.sure;
    });
    remove.addEventListener("blur", () => {
      delete remove.dataset.sure;
      remove.textContent = texts.delete;
    });
    return remove;
  }

  function itemOf(form) {
    const language = document.documentElement.lang || undefined;
    const when = new Date(form.created).toLocaleString(language, {
      dateStyle: "medium",
      timeStyle: "short",
    });
    const refused = form.state === "refused";
    const state = make("p", { className: refused ? "refused" : "waiting" });
    state.append(refused ? texts.isRefused : texts.isWaiting);
    const item = make("li", {}, make("h3", {}, form.label || form.url), state);
    item.append(make("p", { className: "when" }, when));
    // On a shared device, the next guest must not read what the last one has typed.
    if (form.isOfThisVisit) {
      const reasons = Object.values(form.errors ?? {}).flat();
      if (!reasons.length && form.message) reasons.push(form.message);
      if (reasons.length) {
        const lines = reasons.map((reason) => make("li", {}, asText(reason)));
        item.append(make("ul", { className: "reasons" }, ...lines));
      }
      const values = valuesOf(form);
      if (values.length) {
        const typed = make("summary", {}, texts.typed);
        item.append(make("details", {}, typed, make("dl", {}, ...values)));
      }
    }
    const again = button(texts.again, () => quietly(() => pwa.retry(form.id)));
    const actions = make("div", { className: "actions" }, again, deleteButton(form.id));
    // Not when the thing itself is gone or closed to this person: its page would say the same.
    const isGone = [403, 404, 410].includes(form.status);
    if (refused && form.page && form.isOfThisVisit && !isGone) {
      const correct = button(texts.correct, () => {
        dialog.close();
        pwa.correct(form);
      });
      actions.prepend(correct);
    }
    item.append(actions);
    return item;
  }

  let listed = "";
  async function fill() {
    const forms = await pwa.queued();
    const now = JSON.stringify(forms);
    if (now === listed) return; // what is open or has the focus stays so
    const hadFocus = items.contains(host.shadowRoot.activeElement);
    listed = now;
    items.replaceChildren(...forms.map(itemOf));
    nothing.hidden = forms.length > 0;
    if (hadFocus) title.focus();
  }

  /** Open the list of the forms that wait or were refused. */
  pwa.showQueue = async () => {
    listed = "";
    await fill();
    if (!dialog.open) dialog.showModal();
  };

  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest("[data-pwa-queue-open]")) quietly(pwa.showQueue);
  });
  pwa.addEventListener("queue", ({ detail }) => {
    justKept = detail.state === "waiting";
  });
  pwa.addEventListener("change", render);
  document.addEventListener("inertia:navigate", render);
  render();
})();
