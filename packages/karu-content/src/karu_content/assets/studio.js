/* Keeps what was typed in a studio form until the server has it. */
(() => {
  "use strict";

  const safety = window.KaruEditorSafety;
  for (const key of (document.body.dataset.kcSaved || "").split(" ").filter(Boolean)) {
    safety.draft(key).clear();
  }

  document.addEventListener("submit", (event) => {
    const question = event.target.getAttribute("data-confirm");
    if (question && !window.confirm(question)) event.preventDefault();
  });

  const form = document.querySelector("form[data-kc-guard]");
  if (!form) return;

  const values = () => [...new FormData(form)].filter(([name]) => name !== "_token");
  const state = () => JSON.stringify(values());
  const saved = state();
  // A form shown again with errors holds what is not saved yet.
  const unsaved = form.hasAttribute("data-kc-unsaved");
  const changed = () => unsaved || state() !== saved;
  const version = form.dataset.kcVersion;
  const draft = safety.draft(
    form.dataset.kcDraft,
    () => ({ values: values(), version }),
    (found) => Array.isArray(found.values),
  );
  const session = safety.connect({ sessionUrl: form.dataset.kcSession, labels: {} });
  const notice = (name) => document.querySelector(`[data-kc-${name}]`);
  let asking = false;
  let sending = false;

  function keep() {
    if (changed()) draft.schedule();
    else draft.clear();
  }

  function restore(entries) {
    const kept = new Map(entries);
    for (const field of form.elements) {
      if (!field.name || field.name === "_token" || field.type === "submit") continue;
      if (field.type === "checkbox") field.checked = kept.has(field.name);
      // A field the draft never had stays as the server has it.
      else if (kept.has(field.name)) field.value = kept.get(field.name);
    }
    keep();
  }

  function offer() {
    const found = draft.read();
    if (!found || unsaved) return;
    if (JSON.stringify(found.values) === saved) {
      draft.clear();
      return;
    }
    const box = notice("found");
    box.querySelector("time").textContent = new Date(found.time).toLocaleString();
    notice("stale").hidden = found.version === version;
    // Typing before the choice would overwrite the draft.
    form.inert = true;
    box.hidden = false;
    const decide = (use) => {
      form.inert = false;
      box.hidden = true;
      use();
    };
    notice("restore").addEventListener("click", () => decide(() => restore(found.values)));
    // A browser going back may have put the discarded text into the fields again.
    notice("discard").addEventListener("click", () =>
      decide(() => {
        form.reset();
        draft.clear();
      }),
    );
  }

  form.addEventListener("input", keep);
  form.addEventListener("change", keep);

  // The session is asked for first: a form refused because it ended would be lost.
  form.addEventListener("submit", async (event) => {
    if (sending) return;
    event.preventDefault();
    // The buttons beside the form wait for the choice about the draft too.
    if (form.inert) notice("found").scrollIntoView({ block: "nearest" });
    if (asking || form.inert) return;
    asking = true;
    const button = event.submitter;
    keep();
    draft.flush();
    notice("signed-out").hidden = true;
    notice("offline").hidden = true;
    try {
      if (!(await session.renew())) {
        notice("signed-out").hidden = false;
        notice("signed-out").scrollIntoView({ block: "nearest" });
        return;
      }
    } catch (_err) {
      notice("offline").hidden = false;
      notice("offline").scrollIntoView({ block: "nearest" });
      return;
    } finally {
      asking = false;
    }
    // Typed away meanwhile: nothing would be sent.
    if (!button?.formNoValidate && !form.reportValidity()) return;
    sending = true;
    form.requestSubmit(button);
  });
  window.addEventListener("pageshow", () => {
    sending = false;
  });
  window.addEventListener("pagehide", () => draft.flush());
  window.addEventListener("beforeunload", (event) => {
    if (sending || !changed()) return;
    draft.flush();
    event.preventDefault();
    event.returnValue = "";
  });

  offer();
  if (unsaved) keep();
})();
