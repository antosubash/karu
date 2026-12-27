import { router } from "@inertiajs/react";

/** Put the focus in a part of the page, so that the next Tab goes on from there. */
export function focusOn(element: HTMLElement): void {
  if (!element.hasAttribute("tabindex")) element.setAttribute("tabindex", "-1");
  element.focus({ preventScroll: true });
}

/**
 * Don't let a visit drop the focus.
 *
 * A button that is disabled while it sends loses the focus, and so does everything on a page that
 * a visit replaces. The focus then goes back to where it was, or else to the new page's heading.
 */
export function keepFocus(): void {
  let held: Element | null = null;
  router.on("before", (event) => {
    // Background visits, such as a reload for a live prop, don't move anyone.
    if (event.detail.visit.async || event.detail.visit.prefetch) return;
    // A second visit can start while the first one still has the focus nowhere.
    if (document.activeElement !== document.body) held = document.activeElement;
  });
  router.on("finish", (event) => {
    const { visit } = event.detail;
    // A visit that another one replaced leaves the focus to that one.
    if (visit.async || visit.prefetch || visit.interrupted || visit.cancelled) return;
    // Two frames on, React has rendered the answer and enabled the button again.
    const later = (then: () => void) => requestAnimationFrame(() => requestAnimationFrame(then));
    later(() => {
      const was = held;
      held = null;
      if (!was || document.activeElement !== document.body) return;
      if (was instanceof HTMLElement && was.isConnected && !was.matches(":disabled")) {
        was.focus({ preventScroll: true });
        if (document.activeElement === was) return; // not if it is hidden now
      }
      const heading =
        document.querySelector<HTMLElement>("main h1") ?? document.querySelector("main");
      if (heading) focusOn(heading);
    });
  });
}
