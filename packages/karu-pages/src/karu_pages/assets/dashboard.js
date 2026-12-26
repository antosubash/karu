/* CSP-safe confirmation handler for destructive dashboard forms. */
(() => {
  "use strict";

  // On a phone the navigation is one row that scrolls: show where the reader is.
  const nav = document.querySelector(".kp-topnav");
  const current = nav && nav.querySelector('[aria-current="page"]');
  if (current && nav.scrollWidth > nav.clientWidth) {
    const box = current.getBoundingClientRect();
    const frame = nav.getBoundingClientRect();
    nav.scrollLeft += box.left + box.width / 2 - (frame.left + frame.width / 2);
  }

  // Dates are written in UTC by the server and shown in the reader's own time.
  for (const time of document.querySelectorAll("time[data-local]")) {
    time.textContent = new Date(time.dateTime).toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  }

  document.addEventListener("submit", (ev) => {
    const form = ev.target;
    if (!(form instanceof HTMLFormElement)) return;
    const msg = form.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) {
      ev.preventDefault();
    }
  });
})();
