/* Opens the page of a refused form again, filled in, to correct it. It is loaded after pwa-queue.js.
 *
 * The refused form stays on the device until its correction takes its place, so nothing is lost
 * when the person gives up. `data-pwa-corrects` on the form in the page says which one it is. */

(() => {
  const pwa = window.karuPwa;
  const OPENED = "karu-pwa-correct"; // what this tab is opening a page for
  const IN_TIME = 600_000; // also with a login on the way. Later, the visit has another reason
  const BUTTONS = ["submit", "button", "reset", "image"];

  const withoutHash = (url) => new URL(url, document.baseURI).href.split("#")[0];
  const valuesOf = ({ data }, name) => (Object.hasOwn(data, name) ? [data[name]].flat() : []);

  /** Whether one of the form's buttons, or the form itself, sends to `url`. */
  function sendsTo(form, url) {
    const buttons = Array.from(form.elements).filter((field) => field.hasAttribute("formaction"));
    const targets = [form.getAttribute("action"), ...buttons.map((b) => b.getAttribute("formaction"))];
    return targets.some((target) => new URL(target || location.href, document.baseURI).href === url);
  }

  /** Find the form in this page. Of several, only one with the same hidden fields will do, because
   *  they say what it is about, such as a line of a table. */
  function find(refused) {
    const forms = Array.from(document.querySelectorAll("form[data-pwa-queue]")).filter((form) =>
      sendsTo(form, refused.url),
    );
    const isSame = (form) =>
      Array.from(form.elements)
        .filter(({ type, name }) => type === "hidden" && name && name !== "_token")
        .every(({ name, value }) => valuesOf(refused, name).includes(value));
    return forms.find(isSame) ?? (forms.length === 1 ? forms[0] : null);
  }

  function fill(form, refused) {
    const left = {}; // several fields can have the same name
    for (const field of form.elements) {
      const { name, type } = field;
      if (!name || type === "hidden" || BUTTONS.includes(type)) continue;
      const values = valuesOf(refused, name);
      if (type === "checkbox" || type === "radio") {
        field.checked = values.includes(field.value);
      } else if (field.matches("select")) {
        for (const option of field.options) option.selected = values.includes(option.value);
      } else if (field.matches("input, textarea")) {
        left[name] ??= [...values];
        if (!left[name].length) continue;
        field.value = left[name].shift();
      } else continue;
      if (Object.hasOwn(refused.errors ?? {}, name)) {
        field.setAttribute("aria-invalid", "true");
        marked.push(field);
      }
      for (const event of ["input", "change"]) {
        field.dispatchEvent(new Event(event, { bubbles: true }));
      }
    }
  }

  const marked = []; // fields of the form that were refused
  function unmark(form) {
    for (const field of marked) if (field.form === form) field.removeAttribute("aria-invalid");
  }

  function tell(state, { errors, message }) {
    const reasons = Object.values(errors ?? {}).flat().map(String);
    if (!reasons.length && message) reasons.push(message);
    pwa.update({ correcting: Object.freeze({ state, reasons }) });
  }

  /** Fill in the form of this page. Returns false if it isn't here. */
  function open(refused) {
    const form = find(refused);
    if (!form) return false;
    fill(form, refused);
    form.dataset.pwaCorrects = refused.id;
    tell("open", refused);
    const wrong = form.querySelector('[aria-invalid="true"]');
    (wrong ?? form).scrollIntoView({ block: "center" });
    wrong?.focus({ preventScroll: true });
    return true;
  }

  /** Open a refused form of `karuPwa.queued()` on its page, to correct it. */
  pwa.correct = (refused) => {
    const isHere = withoutHash(refused.page) === withoutHash(location.href);
    if (isHere && open(refused)) return;
    sessionStorage.setItem(OPENED, JSON.stringify({ id: refused.id, at: Date.now() }));
    if (isHere) location.reload();
    else location.assign(refused.page);
  };

  /** The refused form that this page was opened for, or null. */
  async function openedFor() {
    const { id, at } = JSON.parse(sessionStorage.getItem(OPENED)) ?? {};
    if (!id) return null;
    const refused = (await pwa.queued()).find((form) => form.id === id);
    const isOver = Date.now() - at > IN_TIME || (refused && refused.state !== "refused");
    const isHere = refused && withoutHash(refused.page) === withoutHash(location.href);
    if (isOver || isHere) sessionStorage.removeItem(OPENED);
    return isHere && !isOver ? refused : null; // the login page comes first, for example
  }

  const opened = openedFor();

  /** For a script that queues its own forms: the refused one that this page was opened for, or
   *  null. Queue the correction with the same `id`, and it takes the place of the refused one. */
  pwa.toCorrect = async () => {
    const refused = await opened;
    return refused && !refused.fields ? refused : null;
  };

  document.addEventListener("karu:queued", ({ target }) => {
    if (target.matches?.("form")) unmark(target);
  });
  document.addEventListener("reset", ({ target }) => {
    if (!target.dataset.pwaCorrects) return;
    delete target.dataset.pwaCorrects;
    unmark(target);
    pwa.update({ correcting: null });
  });

  opened
    .then((refused) => {
      if (refused?.fields && !open(refused)) tell("gone", refused);
    })
    .catch((error) => console.debug("Karu PWA:", error));
})();
