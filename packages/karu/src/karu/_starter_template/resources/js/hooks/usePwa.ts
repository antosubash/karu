import { useSyncExternalStore } from "react";
import type { KaruPwa, PwaState } from "../lib/karuPwa";

/** What the server renders, and the browser until Karu's script has run. */
const UNKNOWN: Readonly<PwaState> = {
  installed: false,
  canInstall: false,
  installByHand: false,
  canShare: false,
  online: true,
};

/** Run `use` once Karu's script is there. Returns how to stop it. */
export function whenPwaReady(use: (pwa: KaruPwa) => (() => void) | void): () => void {
  let stop: (() => void) | void;
  const run = () => {
    if (window.karuPwa) stop = use(window.karuPwa); // missing when the app has no `pwa` option
  };
  if (window.karuPwa) {
    run();
  } else {
    // Karu's script runs before this event, also when it comes after the bundle.
    document.addEventListener("DOMContentLoaded", run, { once: true });
  }
  return () => {
    document.removeEventListener("DOMContentLoaded", run);
    stop?.();
  };
}

function subscribe(onChange: () => void): () => void {
  return whenPwaReady((pwa) => {
    pwa.addEventListener("change", onChange);
    onChange();
    return () => pwa.removeEventListener("change", onChange);
  });
}

const snapshot = () => window.karuPwa?.state ?? UNKNOWN;
const serverSnapshot = () => UNKNOWN;

/** Whether the app can be installed, is installed or is offline, with `install()` and `dismissInstall()`. */
export function usePwa() {
  const state = useSyncExternalStore(subscribe, snapshot, serverSnapshot);
  return {
    ...state,
    install: () => window.karuPwa?.install(),
    dismissInstall: () => window.karuPwa?.dismissInstall(),
  };
}
