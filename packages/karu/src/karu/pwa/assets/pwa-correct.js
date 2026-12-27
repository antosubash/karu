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
    return targets.some((target) => withoutHash(target || location.href) === withoutHash(url));
  }

  /** Find the form in this page. Its hidden fields must be the same, because they say what it is
   *  about, such as a line of a table. In another one, a correction would change the wrong thing. */
  function find(refused) {
    return Array.from(document.querySelectorAll("form[data-pwa-queue]")).find(
      (form) => sendsTo(form, refused.url) && pwa.aboutOf(form) === refused.about,
    );
  }

  const marked = new Set(); // fields of the form that were refused
  function unmark(form) {
    for (const field of marked) {
      if (field.form !== form) continue;
      field.removeAttribute("aria-invalid");
      marked.delete(field);
    }
  }

  /** Put back what was typed. Returns the fields that it was for. */
  function fill(form, refused) {
    const left = {}; // several fields can have the same name
    const filled = [];
    for (const field of form.elements) {
      const { name, type } = field;
      if (!name || type === "hidden" || BUTTONS.includes(type) || field.matches(":disabled")) continue;
      const values = valuesOf(refused, name);
      let isWrong = Object.hasOwn(refused.errors ?? {}, name);
      if (type === "checkbox" || type === "radio") {
        field.checked = values.includes(field.value);
      } else if (field.matches("select")) {
        const options = Array.from(field.options);
        for (const option of options) option.selected = values.includes(option.value);
        // A choice that is no longer offered must be made again.
        isWrong ||= values.some((value) => !options.some((option) => option.value === value));
      } else if (field.matches("input, textarea")) {
        left[name] ??= [...values];
        if (!left[name].length) continue;
        field.value = left[name].shift();
      } else continue;
      filled.push(field);
      if (isWrong) {
        field.setAttribute("aria-invalid", "true");
        marked.add(field);
      }
    }
    return filled;
  }

  let filling = null;
  const wait = (event) => {
    if (event.target !== filling) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  // Some forms send themselves at each change. Filling one in is not sending it.
  addEventListener("submit", wait, true);

  function announce(form, fields) {
    filling = form;
    try {
      for (const field of fields) {
        for (const event of ["input", "change"]) {
          field.dispatchEvent(new Event(event, { bubbles: true }));
        }
      }
    } finally {
      filling = null;
    }
  }

  let toldAt = null;
  function tell(state, { errors, message }) {
    const reasons = Object.values(errors ?? {}).flat().map(String);
    if (!reasons.length && message) reasons.push(message);
    toldAt = withoutHash(location.href);
    pwa.update({ correcting: Object.freeze({ state, reasons }) });
  }

  /** Fill in the form of this page. Returns false if it isn't here. */
  function open(refused) {
    const form = find(refused);
    if (!form) return false;
    unmark(form); // it may be refused again, for something else
    const fields = fill(form, refused);
    form.dataset.pwaCorrects = refused.id;
    announce(form, fields);
    tell("open", refused);
    const wrong = form.querySelector('[aria-invalid="true"]');
    (wrong ?? form).scrollIntoView({ block: "center" });
    wrong?.focus({ preventScroll: true });
    return true;
  }

  const isHere = ({ page }) => withoutHash(page) === withoutHash(location.href);

  /** Open a refused form of `karuPwa.queued()` on its page, to correct it. */
  pwa.correct = (refused) => {
    if (isHere(refused) && open(refused)) return;
    sessionStorage.setItem(OPENED, JSON.stringify({ id: refused.id, at: Date.now() }));
    if (isHere(refused)) location.reload();
    else location.assign(refused.page);
  };

  let opened = JSON.parse(sessionStorage.getItem(OPENED));
  let foundAt = null; // the page of the refused form, once it is open

  /** The refused form that this page was opened for, or null. Asked for anew each time, because
   *  in an Inertia app the page and the user change without a new document. */
  async function openedFor() {
    if (!opened || Date.now() - opened.at > IN_TIME) return null;
    const refused = (await pwa.queued()).find(
      ({ id, state, isOfThisVisit }) => id === opened?.id && state === "refused" && isOfThisVisit,
    );
    if (!refused || !isHere(refused)) return null; // the login page comes first, for example
    foundAt = withoutHash(refused.page);
    sessionStorage.removeItem(OPENED);
    return refused;
  }

  /** For a script that queues its own forms: the refused one that this page was opened for, or
   *  null. Queue the correction with its id as `corrects`, and it takes its place. */
  pwa.toCorrect = async () => {
    const refused = await openedFor();
    return refused && !refused.fields ? refused : null;
  };

  document.addEventListener("inertia:navigate", () => {
    // Inertia also says this for the page that was opened, when the person hasn't moved on yet.
    const now = withoutHash(location.href);
    if (foundAt !== null && foundAt !== now) opened = null;
    if (pwa.state.correcting && toldAt !== now) pwa.update({ correcting: null });
  });
  document.addEventListener("karu:queued", ({ target }) => {
    if (target.matches?.("form")) unmark(target);
  });
  document.addEventListener("reset", ({ target }) => {
    if (!target.dataset.pwaCorrects) return;
    delete target.dataset.pwaCorrects;
    unmark(target);
    pwa.update({ correcting: null });
  });

  openedFor()
    .then((refused) => {
      if (refused?.fields && !open(refused)) tell("gone", refused);
    })
    .catch((error) => console.debug("Karu PWA:", error));
})();
