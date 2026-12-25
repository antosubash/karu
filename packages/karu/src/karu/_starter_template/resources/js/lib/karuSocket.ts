import { http, HttpResponseError } from "@inertiajs/core";

export interface KaruSocketOptions {
  /** WebSocket path or absolute ws(s):// URL. */
  url?: string;
  /** Authorization endpoint for private and presence channels. */
  authEndpoint?: string;
}

/** Someone on a presence channel, as its authorizer describes them. */
export interface Member<Info = Record<string, unknown>> {
  id: string;
  info: Info;
}

/** What one user of a channel wants to hear about. */
export interface Subscriber {
  /**
   * The server confirmed the channel. `retried`: authorizing failed at first. `reconnected`: it
   * took more than one connection. Either way, events may have been missed.
   */
  joined?(retried: boolean, reconnected: boolean): void;
  /** The channel could not be authorized for now, and will be tried again. */
  delayed?(): void;
  /** The server refused the channel, or took it away. */
  refused?(reason: unknown): void;
  disconnected?(): void;
  message?(event: string, data: unknown, spread?: number): void;
  /** Presence channels only. Empty while disconnected or refused. */
  members?(members: Member[]): void;
}

export interface KaruSocket {
  /** Subscribe to a channel by its wire name, such as `private-board.1`. Returns how to leave. */
  join(channel: string, subscriber: Subscriber): () => void;
  socketId(): string | null;
}

interface ChannelState {
  subscribers: Set<Subscriber>;
  status: "pending" | "joined" | "refused";
  members: Map<string, unknown>;
  /** Whether it has asked the server for this channel, so a confirmation can be believed. */
  asked: boolean;
  retried: boolean;
  reconnected: boolean;
  reason?: unknown;
}

interface Frame {
  event?: string;
  channel?: string;
  data?: {
    socket_id?: string;
    id?: string;
    info?: unknown;
    presence?: { hash: Record<string, unknown> };
  };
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

/** Runs an app's callback, so that one that throws doesn't stop the others or the socket. */
export function safely(callback: () => void): void {
  try {
    callback();
  } catch (error) {
    reportError(error);
  }
}

function createSocket(url: string, authEndpoint: string): KaruSocket {
  const channels = new Map<string, ChannelState>();
  let socket: WebSocket | null = null;
  let socketId: string | null = null;
  let reconnectTimer: number | undefined;
  let failedAttempts = 0;

  const send = (event: string, data: Record<string, unknown>): void => {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ event, data }));
    }
  };

  const each = (state: ChannelState, call: (subscriber: Subscriber) => void): void => {
    for (const subscriber of [...state.subscribers]) {
      safely(() => call(subscriber));
    }
  };

  const roster = (state: ChannelState): Member[] =>
    [...state.members].map(([id, info]) => ({ id, info: info as Record<string, unknown> }));

  const announceMembers = (state: ChannelState): void => {
    const members = roster(state);
    each(state, (subscriber) => subscriber.members?.(members));
  };

  const forgetMembers = (state: ChannelState): void => {
    if (state.members.size > 0) {
      state.members.clear();
      announceMembers(state);
    }
  };

  const refuse = (name: string, state: ChannelState, reason: unknown): void => {
    console.warn(`Could not subscribe to the channel "${name}".`, reason);
    state.status = "refused";
    state.reason = reason;
    forgetMembers(state);
    each(state, (subscriber) => subscriber.refused?.(reason));
  };

  const subscribe = async (name: string, state: ChannelState, failedTries = 0): Promise<void> => {
    state.status = "pending";
    state.asked = false;
    if (!/^(private|presence)-/.test(name)) {
      state.asked = true;
      send("karu:subscribe", { channel: name });
      return;
    }
    const usedSocketId = socketId;
    const isCurrent = (): boolean => usedSocketId === socketId && channels.get(name) === state;
    try {
      // Inertia's own client adds the XSRF token.
      const response = await http.getClient().request({
        method: "post",
        url: authEndpoint,
        data: { socket_id: usedSocketId, channel_name: name },
        headers: { Accept: "application/json" },
      });
      if (isCurrent()) {
        state.asked = true;
        send("karu:subscribe", { channel: name, ...JSON.parse(response.data) });
      }
    } catch (error) {
      if (!isCurrent()) {
        return;
      }
      if (isRefusal(error)) {
        refuse(name, state, error);
        return;
      }
      // The other channels don't wait for this one.
      state.retried = true;
      each(state, (subscriber) => subscriber.delayed?.());
      window.setTimeout(() => {
        if (isCurrent()) {
          void subscribe(name, state, failedTries + 1);
        }
      }, retryDelay(failedTries));
    }
  };

  // A page change adds the new page's channels before it drops the old ones. Waiting lets the old
  // ones go first, so both don't count towards the server's limit.
  const subscribeSoon = (name: string, state: ChannelState): void => {
    queueMicrotask(() => {
      if (socketId !== null && channels.get(name) === state) {
        void subscribe(name, state);
      }
    });
  };

  const receive = (frame: Frame): void => {
    if (frame.event === "karu:connection_established") {
      socketId = frame.data?.socket_id ?? null;
      for (const [name, state] of channels) {
        state.reconnected = failedAttempts > 0;
        void subscribe(name, state);
      }
      failedAttempts = 0;
      return;
    }
    const name = frame.channel ?? "";
    const state = channels.get(name);
    if (!state) {
      if (!name && frame.event === "karu:error") {
        console.warn("The server rejected a message.", frame.data); // such as a bad channel name
      }
      return;
    }
    // The server confirms a channel before it sends anything on it, so what comes earlier
    // belongs to a subscription that was left.
    const isStale = (): boolean => state.status !== "joined";
    switch (frame.event) {
      case "karu_internal:subscription_succeeded": {
        if (!state.asked) {
          break; // confirms a subscription that was left
        }
        const { retried, reconnected } = state;
        state.status = "joined";
        state.retried = false;
        state.members = new Map(Object.entries(frame.data?.presence?.hash ?? {}));
        each(state, (subscriber) => subscriber.joined?.(retried, reconnected));
        if (frame.data?.presence) {
          announceMembers(state);
        }
        break;
      }
      case "karu:subscription_error":
      case "karu:error": // such as too many channels on one connection
        refuse(name, state, frame.data);
        break;
      case "karu_internal:member_added":
        if (isStale()) {
          break;
        }
        state.members.set(String(frame.data?.id), frame.data?.info);
        announceMembers(state);
        break;
      case "karu_internal:member_removed":
        if (isStale()) {
          break;
        }
        state.members.delete(String(frame.data?.id));
        announceMembers(state);
        break;
      default:
        if (isStale()) {
          break;
        }
        each(state, (subscriber) =>
          subscriber.message?.(frame.event ?? "", frame.data, frame.spread),
        );
    }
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
      socket = null;
      socketId = null;
      const delay = retryDelay(failedAttempts);
      failedAttempts += 1;
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = undefined;
        connect();
      }, delay);
      // Last, because a callback may join or leave. The server closes a socket when its user's
      // access ends, so nothing it told us still holds.
      const lost = [...channels.values()];
      for (const state of lost) {
        state.status = "pending";
        state.retried = false;
      }
      for (const state of lost) {
        forgetMembers(state);
        each(state, (subscriber) => subscriber.disconnected?.());
      }
    });
  };

  // Closing on purpose is not a lost connection, so nobody is told.
  const close = (): void => {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = undefined;
    failedAttempts = 0;
    const current = socket;
    socket = null;
    socketId = null;
    current?.close();
  };

  return {
    join(name, subscriber) {
      let state = channels.get(name);
      const isNewChannel = !state;
      if (!state) {
        state = {
          subscribers: new Set(),
          status: "pending",
          members: new Map(),
          asked: false,
          retried: false,
          reconnected: false,
        };
        channels.set(name, state);
      }
      state.subscribers.add(subscriber);
      const joinedState = state;

      if (isNewChannel || state.status === "refused") {
        // A refusal may no longer hold, so someone new asking is a reason to ask again.
        state.status = "pending";
        if (socketId !== null) {
          subscribeSoon(name, state);
        } else if (socket === null && reconnectTimer === undefined) {
          connect();
        }
      } else if (state.status === "joined") {
        queueMicrotask(() => {
          if (joinedState.status === "joined" && joinedState.subscribers.has(subscriber)) {
            safely(() => subscriber.joined?.(false, false));
            if (name.startsWith("presence-")) {
              safely(() => subscriber.members?.(roster(joinedState)));
            }
          }
        });
      }

      return () => {
        if (!joinedState.subscribers.delete(subscriber) || joinedState.subscribers.size > 0) {
          return;
        }
        channels.delete(name);
        send("karu:unsubscribe", { channel: name });
        // Not at once: an effect that runs again leaves and joins in the same tick.
        queueMicrotask(() => {
          if (channels.size === 0) {
            close();
          }
        });
      };
    },

    socketId: () => socketId,
  };
}

const sockets = new Map<string, KaruSocket>();

/**
 * The one socket to Karu Reverb that live props and channels share. It is open while either of
 * them uses a channel.
 */
export function karuSocket({
  url = "/ws",
  authEndpoint = "/broadcasting/auth",
}: KaruSocketOptions = {}): KaruSocket {
  const key = `${url} ${authEndpoint}`;
  let socket = sockets.get(key);
  if (!socket) {
    socket = createSocket(url, authEndpoint);
    sockets.set(key, socket);
  }
  return socket;
}
