/* karu-pages lightweight client-side hydration runtime (strict CSP compatible). */
(() => {
  "use strict";

  const registry = new Map();
  const cleanups = new WeakMap();

  function readProps(el) {
    const script = el.querySelector(":scope > script.kp-client-props[type='application/json']");
    if (!script) return {};
    try {
      const parsed = JSON.parse(script.textContent || "{}");
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function unmountElement(el) {
    const fn = cleanups.get(el);
    if (typeof fn === "function") {
      try {
        fn();
      } catch (err) {
        console.error("[karu-pages] Widget cleanup failed:", err);
      }
    }
    cleanups.delete(el);
    delete el.dataset.kpMounted;
  }

  function mountElement(el) {
    const name = el.dataset.kpClient;
    if (!name || el.dataset.kpMounted === "1") return;
    const factory = registry.get(name);
    if (typeof factory !== "function") return;

    const props = readProps(el);
    const editing = Boolean(el.closest("#kp-canvas-root"));
    const blockId = el.dataset.kpBlockId || "";

    el.dataset.kpMounted = "1";
    try {
      const cleanup = factory(el, props, { blockId, editing });
      if (typeof cleanup === "function") {
        cleanups.set(el, cleanup);
      }
    } catch (err) {
      delete el.dataset.kpMounted;
      console.error(`[karu-pages] Failed to mount client widget "${name}":`, err);
    }
  }

  function mountAll(root = document) {
    if (!root) return;
    if (root instanceof Element && root.matches("[data-kp-client]")) {
      mountElement(root);
    }
    const nodes = root.querySelectorAll ? root.querySelectorAll("[data-kp-client]") : [];
    for (const el of nodes) {
      mountElement(el);
    }
  }

  function unmountWithin(root) {
    if (!root) return;
    if (root instanceof Element && root.matches("[data-kp-client]")) {
      unmountElement(root);
    }
    const nodes = root.querySelectorAll ? root.querySelectorAll("[data-kp-client]") : [];
    for (const el of nodes) {
      unmountElement(el);
    }
  }

  function register(name, factory) {
    if (!name || typeof factory !== "function") return;
    registry.set(name, factory);
    mountAll(document);
  }

  window.KaruPages = {
    register,
    mountAll,
    unmountWithin,
    has(name) {
      return registry.has(name);
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => mountAll(document));
  } else {
    mountAll(document);
  }
})();
