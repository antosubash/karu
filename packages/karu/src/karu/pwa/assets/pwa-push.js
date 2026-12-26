/* Turns push notifications on and off for this browser. It is loaded after pwa.js, when the app
 * has them.
 *
 *   <button data-pwa-push hidden>               turns them on and off
 *
 * The button shows when the browser can do it. Its attribute gets the state, for your CSS. A line
 * after it says what the state is, and how to allow notifications that are blocked. Put an element
 * with `data-pwa-push-status` in the page to have that text elsewhere.
 * Other scripts use `karuPwa.enablePush()`, `karuPwa.disablePush()` and `karuPwa.state.push`:
 * "unsupported", "off", "on" or "blocked".
 *
 * The server tells the user's login apart by the cookie `karu_push`. Without it, nobody who is
 * logged in here wants notifications, and with a new value the server wants the device again.
 * With it, they stay on: a subscription that the browser has lost is made again. */

(() => {
  const { pushUrl, pushKey, pushCookie, pushTexts } = document.currentScript.dataset;
  const texts = JSON.parse(pushTexts);
  const pwa = window.karuPwa;
  const SENT = "karu-push"; // the cookie that the server had when it last got the device
  const supported =
    "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  const cookie = (name) => {
    const found = document.cookie.split("; ").find((part) => part.startsWith(`${name}=`));
    return found && decodeURIComponent(found.slice(name.length + 1));
  };

  /** Nobody wants notifications here any more, also if the server can't be told now. */
  const clearCookie = () => {
    document.cookie = `karu_push=; Max-Age=0; ${pushCookie}`;
  };

  const manager = async () => (await navigator.serviceWorker.ready).pushManager;

  /** One change at a time, also when the app is open in several windows. */
  const alone = (change) =>
    navigator.locks ? navigator.locks.request("karu-push", change) : change();

  const send = (method, body) =>
    fetch(pushUrl, {
      method,
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        "X-XSRF-TOKEN": cookie("XSRF-TOKEN") || "",
      },
      body: JSON.stringify(body),
    });

  /** The public key that `subscription` was made with, as the server writes it. */
  function keyOf(subscription) {
    const key = subscription.options?.applicationServerKey;
    if (!key) return pushKey;
    const text = btoa(String.fromCharCode(...new Uint8Array(key)));
    return text.replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
  }

  /** The browser's subscription for the server's current key. */
  async function subscribed(former) {
    if (former && keyOf(former) === pushKey) return former;
    await former?.unsubscribe(); // a browser has one key at a time
    const options = { userVisibleOnly: true, applicationServerKey: pushKey };
    return (await manager()).subscribe(options);
  }

  const store = (subscription, renew) =>
    send("POST", { ...subscription.toJSON(), key: keyOf(subscription), renew });

  let firstLook = true;

  /** Look at what the browser has, and bring it in line with the server. */
  async function look() {
    let subscription = await (await manager()).getSubscription();
    if (subscription && !cookie("karu_push")) {
      await subscription.unsubscribe(); // logged out, or turned off by the server
      return "off";
    }
    if (Notification.permission === "denied") return "blocked";
    if (!cookie("karu_push") || Notification.permission !== "granted") return "off";
    // Only a page that has just loaded knows the server's key for sure.
    const oldKey = firstLook && subscription && keyOf(subscription) !== pushKey;
    firstLook = false;
    const renew = !subscription || oldKey;
    if (!renew && sessionStorage.getItem(SENT) === cookie("karu_push")) return "on";
    sessionStorage.removeItem(SENT);
    if (renew) {
      try {
        subscription = await subscribed(subscription);
      } catch (error) {
        console.debug("Karu push:", error); // the cookie stays, so the next look tries again
        return "off";
      }
    }
    const response = await store(subscription, true);
    if (!cookie("karu_push")) {
      await subscription.unsubscribe(); // it was turned on by someone else
      return "off";
    }
    // Without a login there is nothing to do: the next login changes the cookie.
    if (response.ok || response.status === 401) sessionStorage.setItem(SENT, cookie("karu_push"));
    return "on";
  }

  async function refresh() {
    if (!supported) return;
    try {
      pwa.update({ push: await alone(look) });
    } catch (error) {
      console.debug("Karu push:", error); // no connection; the next look tries again
    }
  }

  /** Turn notifications on. Call it from a click. Resolves to whether they are on. */
  pwa.enablePush = async () => {
    if (!supported) return false;
    if (Notification.permission === "default") {
      if (navigator.userActivation?.isActive === false) {
        throw new Error("Call karuPwa.enablePush() from a click.");
      }
      await Notification.requestPermission();
    }
    if (Notification.permission !== "granted") {
      await refresh();
      return false;
    }
    await alone(async () => {
      const subscription = await subscribed(await (await manager()).getSubscription());
      try {
        const response = await store(subscription, false);
        if (!response.ok) throw new Error(`The server answered ${response.status}.`);
      } catch (error) {
        await subscription.unsubscribe();
        pwa.update({ push: "off" });
        throw error;
      }
      sessionStorage.setItem(SENT, cookie("karu_push") || "");
      pwa.update({ push: "on" });
    });
    return true;
  };

  /** Turn notifications off for this browser. */
  pwa.disablePush = async () => {
    if (!supported) return;
    await alone(async () => {
      const subscription = await (await manager()).getSubscription();
      const endpoint = subscription?.endpoint;
      await subscription?.unsubscribe(); // from now on nothing arrives, even if the server is away
      clearCookie();
      pwa.update({ push: "off" });
      if (!endpoint) return;
      await send("DELETE", { endpoint }).catch(() => {});
    });
  };

  let problem = null; // what came of the last click: "refused" or "failed"

  /** Say the state in words. A screen reader reads what changes in the element. */
  function describe(button, push) {
    const text = (push === "off" && texts[problem]) || texts[push] || "";
    let status = document.querySelector("[data-pwa-push-status]");
    if (!status) {
      if (!text) return; // the button is hidden too
      status = document.createElement("span");
      status.dataset.pwaPushStatus = "";
      status.setAttribute("role", "status");
      button.after(" ", status);
    }
    if (status.textContent !== text) status.textContent = text;
  }

  const render = () => {
    const { push } = pwa.state;
    if (push === "on") problem = null; // another tab may have turned it on
    for (const button of document.querySelectorAll("[data-pwa-push]")) {
      button.hidden = push === "unsupported";
      button.disabled = push === "blocked";
      button.setAttribute("aria-pressed", String(push === "on"));
      button.dataset.pwaPush = push;
      describe(button, push);
    }
  };
  pwa.addEventListener("change", render);

  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target?.closest("[data-pwa-push]")) return;
    const turnOn = pwa.state.push !== "on";
    problem = null;
    const change = turnOn ? pwa.enablePush() : pwa.disablePush();
    change
      .then((isOn) => {
        if (turnOn && !isOn) problem = "refused";
      })
      .catch((error) => {
        problem = "failed";
        console.error("Karu push:", error);
      })
      .finally(render);
  });

  /** The app is open, so what the number on its icon stood for has been seen. */
  const opened = () => {
    if (document.visibilityState !== "visible") return;
    navigator.clearAppBadge?.().catch(() => {});
    void refresh();
  };
  document.addEventListener("visibilitychange", opened);
  document.addEventListener("inertia:navigate", () => {
    render();
    void refresh();
  });

  // Until the worker is there, a button would do nothing, so it stays hidden.
  pwa.update({ push: "unsupported" });
  opened();
})();
