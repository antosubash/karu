import { http, HttpResponseError, type LiveChannel, type LiveEventHandler, type LiveTransport } from "@inertiajs/core";

export interface KaruLiveOptions {
  /** WebSocket path or absolute ws(s):// URL. */
  url?: string;
  /** Authorization endpoint for private and presence channels. */
  authEndpoint?: string;
}

interface Listener {
  channel: string;
  event: string;
  handler: LiveEventHandler;
}

interface Frame {
  event?: string;
  channel?: string;
  data?: { socket_id?: string };
  /** With many viewers: milliseconds over which they should spread their reloads. */
  spread?: number;
}

const RETRY_BASE_MS = 1_000;
const RETRY_MAX_MS = 30_000;

function retryDelay(failedAttempts: number): number {
  // Spread out, or every browser would come back at once after the server closed them all.
  return Math.min(RETRY_BASE_MS * 2 ** failedAttempts, RETRY_MAX_MS) * (1 + 2 * Math.random());
}

/** Whether the server refused the channel, rather than being unable to answer right now. */
function isRefusal(error: unknown): boolean {
  if (!(error instanceof HttpResponseError)) {
    return false;
  }
  const { status } = error.response;
  return status < 500 && status !== 429;
}

function wireName({ type, name }: LiveChannel): string {
  return type === "public" ? name : `${type}-${name}`;
}

const carriesProps = (data: unknown): boolean =>
  typeof data === "object" && data !== null && "__inertia" in data;

/**
 * Connects Inertia's live props to Karu Reverb: `createInertiaApp({ live: karuLive() })`.
 *
 * Inertia decides which props to reload and when. This only carries the events, over one socket
 * that is open while the page has live props.
 */
export function karuLive({
  url = "/ws",
  authEndpoint = "/broadcasting/auth",
}: KaruLiveOptions = {}): LiveTransport {
  const listeners = new Set<Listener>();
  const unconfirmed = new Set<string>();
  const delayed = new Set<string>(); // subscribed only after a failed try, so may have missed events
  let socket: WebSocket | null = null;
  let socketId: string | null = null;
  let reconnectTimer: number | undefined;
  let failedAttempts = 0;
  let hasConnected = false;
  let reportStatus: (connected: boolean) => void = () => {};

  const isListening = (channel: string): boolean =>
    [...listeners].some((listener) => listener.channel === channel);

  const send = (event: string, data: Record<string, unknown>): void => {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ event, data }));
    }
  };

  // Inertia reloads the live props when a lost connection is back. Waiting for the server to
  // confirm every channel first means no event can fall between that reload and the subscription.
  const settle = (channel: string): void => {
    if (unconfirmed.delete(channel) && unconfirmed.size === 0) {
      hasConnected = true;
      reportStatus(true);
    }
  };

  const reject = (channel: string, reason: unknown): void => {
    console.warn(`Could not subscribe to the live channel "${channel}".`, reason);
    settle(channel);
  };

  const subscribe = async (channel: string, failedTries = 0): Promise<void> => {
    unconfirmed.add(channel);
    if (!/^(private|presence)-/.test(channel)) {
      send("karu:subscribe", { channel });
      return;
    }
    const usedSocketId = socketId;
    try {
      // Inertia's own client adds the XSRF token.
      const response = await http.getClient().request({
        method: "post",
        url: authEndpoint,
        data: { socket_id: usedSocketId, channel_name: channel },
        headers: { Accept: "application/json" },
      });
      if (usedSocketId === socketId && isListening(channel)) {
        send("karu:subscribe", { channel, ...JSON.parse(response.data) });
      }
    } catch (error) {
      if (usedSocketId !== socketId) {
        return;
      }
      if (isRefusal(error)) {
        reject(channel, error);
        return;
      }
      // The other channels don't wait for this one.
      delayed.add(channel);
      settle(channel);
      window.setTimeout(() => {
        if (usedSocketId === socketId && isListening(channel)) {
          void subscribe(channel, failedTries + 1);
        }
      }, retryDelay(failedTries));
    }
  };

  const deliver = (isFor: (listener: Listener) => boolean, data: unknown): void => {
    for (const listener of [...listeners].filter(isFor)) {
      listener.handler(data);
    }
  };

  // Many viewers would otherwise reload at the same moment. Events that come in while one waits
  // are delivered together with it, so that Inertia answers them with one reload.
  const waiting = new Map<Listener, unknown[]>();
  const deliverSpread = (listener: Listener, data: unknown, spread: number): void => {
    const earlier = waiting.get(listener);
    if (earlier) {
      earlier.push(data);
      return;
    }
    const events = [data];
    waiting.set(listener, events);
    window.setTimeout(() => {
      waiting.delete(listener);
      for (const event of events) {
        if (listeners.has(listener)) {
          listener.handler(event);
        }
      }
    }, Math.random() * spread);
  };

  const receive = (frame: Frame): void => {
    const channel = frame.channel ?? "";
    switch (frame.event) {
      case "karu:connection_established":
        socketId = frame.data?.socket_id ?? null;
        for (const name of new Set([...listeners].map((listener) => listener.channel))) {
          if (!hasConnected && failedAttempts > 0) {
            // Inertia only reloads after a connection that has worked before.
            delayed.add(name);
          }
          void subscribe(name);
        }
        failedAttempts = 0;
        break;
      case "karu_internal:subscription_succeeded":
        settle(channel);
        if (delayed.delete(channel)) {
          deliver((listener) => listener.channel === channel, undefined);
        }
        break;
      case "karu:subscription_error":
      case "karu:error": // such as too many channels on one connection
        reject(channel, frame.data);
        break;
      default:
        for (const listener of [...listeners]) {
          if (listener.channel === channel && listener.event === frame.event) {
            // An event that brings the new values for Inertia needs no reload.
            if (frame.spread && !carriesProps(frame.data)) {
              deliverSpread(listener, frame.data, frame.spread);
            } else {
              listener.handler(frame.data);
            }
          }
        }
    }
  };

  const forgetSocket = (): void => {
    socket = null;
    socketId = null;
    unconfirmed.clear();
    delayed.clear();
  };

  const connect = (): void => {
    const target = new URL(url, window.location.href);
    target.protocol = target.protocol.replace("http", "ws");
    const current = new WebSocket(target);
    socket = current;
    current.addEventListener("message", (message: MessageEvent<string>) => {
      if (current === socket) {
        receive(JSON.parse(message.data) as Frame);
      }
    });
    current.addEventListener("close", () => {
      if (current !== socket) {
        return;
      }
      forgetSocket();
      reportStatus(false);
      const delay = retryDelay(failedAttempts);
      failedAttempts += 1;
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = undefined;
        connect();
      }, delay);
    });
  };

  // Closing on purpose is not a lost connection. Reporting it as one would make Inertia load the
  // live props of the next page twice.
  const close = (): void => {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = undefined;
    failedAttempts = 0;
    const current = socket;
    forgetSocket();
    current?.close();
  };

  return {
    subscribe(channel, event, handler) {
      const listener = { channel: wireName(channel), event, handler };
      const isNewChannel = !isListening(listener.channel);
      listeners.add(listener);
      if (socketId !== null) {
        if (isNewChannel) {
          // A page change adds the new page's channels before it drops the old ones. Waiting lets
          // the old ones go first, so both don't count towards the server's limit.
          queueMicrotask(() => {
            if (socketId !== null && isListening(listener.channel)) {
              void subscribe(listener.channel);
            }
          });
        }
      } else if (socket === null && reconnectTimer === undefined) {
        connect();
      }

      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) {
          close();
        } else if (!isListening(listener.channel)) {
          send("karu:unsubscribe", { channel: listener.channel });
          settle(listener.channel);
        }
      };
    },

    socketId: () => socketId,

    onStatusChange(callback) {
      reportStatus = callback;
      return () => {
        reportStatus = () => {};
      };
    },
  };
}
