/* Registers the service worker and runs the app's own controls for it.
 *
 * In a page without scripts of its own, mark elements with these attributes. Those that are
 * `hidden` appear when the browser can do what they are for:
 *
 *   <button data-pwa-install hidden>            asks to install the app
 *   <p data-pwa-install-help hidden>            how to install by hand, on an iPhone or iPad
 *   <button data-pwa-install-dismiss>           in that help, hides it on this device for good
 *   <button data-pwa-share hidden>              shares data-url, or this page
 *   <p data-pwa-offline hidden>                 shows while there is no connection
 *
 * Other scripts use `window.karuPwa`: its `state`, its methods and its "change" event. */

(() => {
  const DISMISSED = "karu-pwa-install-dismissed";
  const script = document.currentScript;
  const standalone = matchMedia("(display-mode: browser)").matches === false;

  // A browser that blocks a site's storage throws.
  const isDismissed = () => {
    try {
      return localStorage.getItem(DISMISSED) !== null;
    } catch {
      return false;
    }
  };

  class KaruPwa extends EventTarget {
    #prompt = null;
    /** Read-only for others: a new object after each change. */
    state = Object.freeze({
      installed: standalone || navigator.standalone === true,
      canInstall: false,
      // Only Safari on iPhone and iPad has `standalone`, and there people install by hand.
      installByHand: navigator.standalone === false && !isDismissed(),
      canShare: typeof navigator.share === "function",
      online: navigator.onLine,
    });

    constructor() {
      super();
      addEventListener("beforeinstallprompt", (event) => {
        // A page without a button of its own leaves it to the browser to offer.
        if (this.#offers || document.querySelector("[data-pwa-install]")) event.preventDefault();
        this.#prompt = event;
        this.update({ canInstall: true });
      });
      addEventListener("appinstalled", () => {
        this.#prompt = null;
        this.update({ canInstall: false, installed: true });
      });
      addEventListener("online", () => this.update({ online: true }));
      addEventListener("offline", () => this.update({ online: false }));
    }

    #offers = false;
    /** Call this when a script of yours shows an install button. */
    offerInstall() {
      this.#offers = true;
    }

    /** For Karu's own scripts. */
    update(changes) {
      this.state = Object.freeze({ ...this.state, ...changes });
      this.dispatchEvent(new Event("change"));
    }

    /** For Karu's own scripts. Send a message to the service worker and wait for its answer. */
    async ask(message) {
      if (!("serviceWorker" in navigator)) throw new Error("There is no service worker.");
      const { active } = await navigator.serviceWorker.ready;
      return new Promise((resolve, reject) => {
        const { port1, port2 } = new MessageChannel();
        const late = setTimeout(() => reject(new Error("The service worker is silent.")), 30_000);
        port1.onmessage = ({ data }) => {
          clearTimeout(late);
          port1.close();
          if (data.error) reject(new Error(data.error));
          else resolve(data.result);
        };
        active.postMessage(message, [port2]);
      });
    }

    /** Ask to install the app. Call it from a click. Resolves to whether the person agreed. */
    async install() {
      const prompt = this.#prompt;
      if (!prompt) return false;
      this.#prompt = null; // a browser lets each one ask once
      this.update({ canInstall: false });
      await prompt.prompt();
      return (await prompt.userChoice).outcome === "accepted";
    }

    /** Stop telling how to install the app by hand, on this device. */
    dismissInstall() {
      this.update({ installByHand: false });
      try {
        localStorage.setItem(DISMISSED, "1");
      } catch {
        // Then it is back at the next page.
      }
    }

    /** Open the device's share menu. Call it from a click. Closing the menu is no error. */
    async share(data = {}) {
      if (!this.state.canShare) return false;
      try {
        await navigator.share({ title: document.title, url: location.href, ...data });
        return true;
      } catch (error) {
        if (error.name === "AbortError") return false;
        throw error;
      }
    }
  }

  const pwa = (window.karuPwa = new KaruPwa());

  const show = (attribute, visible) => {
    for (const element of document.querySelectorAll(`[${attribute}]`)) element.hidden = !visible;
  };
  const render = () => {
    const { state } = pwa;
    show("data-pwa-install", state.canInstall && !state.installed);
    show("data-pwa-install-help", state.installByHand && !state.installed);
    show("data-pwa-share", state.canShare);
    show("data-pwa-offline", !state.online);
  };
  pwa.addEventListener("change", render);

  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest("[data-pwa-install]")) void pwa.install();
    if (target?.closest("[data-pwa-install-dismiss]")) pwa.dismissInstall();
    const share = target?.closest("[data-pwa-share]");
    if (share) {
      const { url, title, text } = share.dataset;
      const data = Object.entries({ url, title, text }).filter(([, value]) => value);
      void pwa.share(Object.fromEntries(data));
    }
  });

  /** Leave the offline page once the server answers. "online" only means some network, and
   *  doesn't come at all when it was the server that was away, so ask again and again. */
  const retry = () => {
    // The wait outlives a reload: a page that keeps failing while the server answers must not
    // load again and again.
    const { waited, page } = JSON.parse(sessionStorage.getItem("karu-pwa-retry")) || {};
    let wait = page === location.href ? Math.min(waited * 2, 60_000) : 2_000;
    let timer;
    const reload = () => {
      const now = JSON.stringify({ waited: wait, page: location.href });
      sessionStorage.setItem("karu-pwa-retry", now);
      location.reload();
    };
    const ask = async () => {
      clearTimeout(timer);
      try {
        const { dataset } = script;
        const answer = await fetch(dataset.worker, { method: "HEAD", cache: "no-store" });
        if (answer.status < 500) return reload();
      } catch {
        // Still no way to the server.
      }
      wait = Math.min(wait * 1.5, 60_000);
      later();
    };
    const later = () => {
      clearTimeout(timer);
      if (document.visibilityState === "visible") timer = setTimeout(ask, wait);
    };
    addEventListener("online", ask);
    document.addEventListener("visibilitychange", later);
    later();
  };

  const start = async () => {
    render();
    // Karu's worker shows the offline page at the address that was asked for. Whoever opens
    // "/offline" itself waits for nothing.
    if (!document.querySelector("[data-pwa-retry]")) sessionStorage.removeItem("karu-pwa-retry");
    else if (location.pathname !== "/offline") retry();
    if (!("serviceWorker" in navigator)) return; // also on plain http, except on localhost
    const { worker } = script.dataset;
    const registration = await navigator.serviceWorker.register(worker, {
      scope: "/",
      updateViaCache: "none",
    });
    const tellLanguage = () => {
      const language = document.documentElement.lang;
      registration.active?.postMessage({ type: "karu:language", language });
    };
    await navigator.serviceWorker.ready;
    tellLanguage();
    new MutationObserver(tellLanguage).observe(document.documentElement, {
      attributeFilter: ["lang"],
    });
    // An installed app can stay open for days without a full page load.
    let checked = Date.now();
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible" || Date.now() - checked < 3_600_000) return;
      checked = Date.now();
      registration.update().catch(() => {});
    });
  };
  // The worker fetches files too, so it waits until the page has its own.
  const begin = () => start().catch((error) => console.debug("Karu PWA:", error));
  if (document.readyState === "complete") begin();
  else {
    if (document.readyState !== "loading") render();
    else document.addEventListener("DOMContentLoaded", render);
    addEventListener("load", begin);
  }
})();
