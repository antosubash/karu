/* Warns before leaving a studio form whose changes were not saved. */
(() => {
  "use strict";

  const form = document.querySelector("form[data-kc-guard]");
  if (!form) return;

  const state = () => JSON.stringify([...new FormData(form)].filter(([name]) => name !== "_token"));
  const saved = state();
  // A form shown again with errors holds what is not saved yet.
  const unsaved = form.hasAttribute("data-kc-unsaved");
  let sending = false;

  form.addEventListener("submit", () => {
    sending = true;
  });
  window.addEventListener("pageshow", () => {
    sending = false;
  });
  window.addEventListener("beforeunload", (event) => {
    if (sending || (!unsaved && state() === saved)) return;
    event.preventDefault();
    event.returnValue = "";
  });
})();
