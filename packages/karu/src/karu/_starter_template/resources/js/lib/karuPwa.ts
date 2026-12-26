// What `/_karu/pwa.js` puts on `window` when the app has `Options(pwa=...)`. It runs after this
// bundle, so read it when it is used, not when a module loads.

export interface PwaState {
  /** Running as an installed app. */
  installed: boolean;
  /** The browser can ask to install: show your button. */
  canInstall: boolean;
  /** An iPhone or iPad, where people install from the share menu. */
  installByHand: boolean;
  canShare: boolean;
  online: boolean;
}

export interface KaruPwa extends EventTarget {
  /** A new object after each "change" event. */
  readonly state: Readonly<PwaState>;
  /** Say that a button of yours installs the app. */
  offerInstall(): void;
  /** Ask to install. Call it from a click. */
  install(): Promise<boolean>;
  /** Open the device's share menu. Call it from a click. */
  share(data?: ShareData): Promise<boolean>;
}

declare global {
  interface Window {
    karuPwa?: KaruPwa;
  }
}
