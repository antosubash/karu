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
  /** How many forms of this person wait for a connection, or were not accepted. When their
   * session has `expired`, the forms wait until they have logged in again. `sent`: all that
   * waited has arrived. `failed`: the last one could not be kept. */
  queue?: Readonly<{
    waiting: number;
    refused: number;
    expired: boolean;
    sent: boolean;
    failed: boolean;
  }>;
}

export interface QueuedForm {
  id: string;
  url: string;
  method: string;
  label: string;
  data: Record<string, unknown>;
  /** What the person saw in a form with `data-pwa-queue`: pairs of a label and a text. */
  fields?: [label: string, text: string][];
  page?: string;
  created: number;
  /** False for a form that another guest of this device may have typed: don't show its `data`. */
  isOfThisVisit: boolean;
  state: "waiting" | "refused";
  /** The answer to a refused one. */
  message?: string;
  errors?: Record<string, string[]>;
}

export interface KaruPwa extends EventTarget {
  /** A new object after each "change" event. */
  readonly state: Readonly<PwaState>;
  /** Say that a button of yours installs the app. */
  offerInstall(): void;
  /** Ask to install. Call it from a click. */
  install(): Promise<boolean>;
  /** Stop telling how to install the app by hand, on this device. */
  dismissInstall(): void;
  /** Open the device's share menu. Call it from a click. */
  share(data?: ShareData): Promise<boolean>;
  /** Whether the server answers. */
  connected(): Promise<boolean>;
  /** Keep a form on the device and send it when the server answers. Its "queue" event tells. */
  queue(form: {
    url: string;
    method?: string;
    data?: Record<string, unknown> | FormData;
    label?: string;
    /** Where to correct it, if it is refused. That page asks `toCorrect()`. */
    page?: string;
    /** The id of a refused form, whose place this one takes. */
    corrects?: string;
    /** What you sent as `X-Karu-Submission`, if you have tried it yourself. */
    id?: string;
  }): Promise<string>;
  /** Ask before a logout deletes forms that aren't sent. Resolves to whether to go on. */
  confirmLogout?(): Promise<boolean>;
  /** The forms of this person that wait or were refused. */
  queued(): Promise<QueuedForm[]>;
  discard(id: string): Promise<void>;
  retry(id: string): Promise<void>;
  /** The refused form that this page was opened for, to fill it in. */
  toCorrect(): Promise<QueuedForm | null>;
  /** Open Karu's list of these forms. Missing with `PWA(form_notice=False)`. */
  showQueue?(): Promise<void>;
}

declare global {
  interface Window {
    karuPwa?: KaruPwa;
  }
}
