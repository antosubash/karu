import { type LiveChannel, type LiveEventHandler, type LiveTransport } from "@inertiajs/core";
import { karuSocket, type KaruSocketOptions } from "./karuSocket";

export type KaruLiveOptions = KaruSocketOptions;

interface Listener {
  event: string;
  handler: LiveEventHandler;
}

interface Joined {
  listeners: Set<Listener>;
  leave: () => void;
}

function wireName({ type, name }: LiveChannel): string {
  return type === "public" ? name : `${type}-${name}`;
}

const carriesProps = (data: unknown): boolean =>
  typeof data === "object" && data !== null && "__inertia" in data;

/**
 * Connects Inertia's live props to Karu Reverb: `createInertiaApp({ live: karuLive() })`.
 *
 * Inertia decides which props to reload and when. This only carries the events, over the socket
 * that `karuChannels` uses too.
 */
export function karuLive(options: KaruLiveOptions = {}): LiveTransport {
  const socket = karuSocket(options);
  const channels = new Map<string, Joined>();
  const unconfirmed = new Set<string>();
  let hasConnected = false;
  let reportStatus: (connected: boolean) => void = () => {};

  // Inertia reloads the live props when a lost connection is back. Waiting for the server to
  // confirm every channel first means no event can fall between that reload and the subscription.
  const settle = (channel: string): void => {
    if (unconfirmed.delete(channel) && unconfirmed.size === 0) {
      hasConnected = true;
      reportStatus(true);
    }
  };

  // Many viewers would otherwise reload at the same moment. Events that come in while one waits
  // are delivered together with it, so that Inertia answers them with one reload.
  const waiting = new Map<Listener, unknown[]>();
  const deliverSpread = (
    listeners: Set<Listener>,
    listener: Listener,
    data: unknown,
    spread: number,
  ): void => {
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

  const join = (channel: string, listeners: Set<Listener>): (() => void) =>
    socket.join(channel, {
      joined(retried, reconnected) {
        // Inertia only reloads after a connection that has worked before.
        const missed = retried || (reconnected && !hasConnected);
        settle(channel);
        if (missed) {
          for (const listener of [...listeners]) {
            listener.handler(undefined);
          }
        }
      },
      delayed: () => settle(channel),
      refused: () => settle(channel),
      disconnected() {
        unconfirmed.add(channel);
        reportStatus(false);
      },
      message(event, data, spread) {
        for (const listener of [...listeners]) {
          if (listener.event !== event) {
            continue;
          }
          // An event that brings the new values for Inertia needs no reload.
          if (spread && !carriesProps(data)) {
            deliverSpread(listeners, listener, data, spread);
          } else {
            listener.handler(data);
          }
        }
      },
    });

  return {
    subscribe(channel, event, handler) {
      const name = wireName(channel);
      const listener = { event, handler };
      let joined = channels.get(name);
      if (!joined) {
        const listeners = new Set<Listener>();
        unconfirmed.add(name);
        joined = { listeners, leave: join(name, listeners) };
        channels.set(name, joined);
      }
      joined.listeners.add(listener);
      const current = joined;

      return () => {
        current.listeners.delete(listener);
        if (current.listeners.size === 0 && channels.get(name) === current) {
          channels.delete(name);
          current.leave();
          settle(name);
        }
      };
    },

    socketId: () => socket.socketId(),

    onStatusChange(callback) {
      reportStatus = callback;
      return () => {
        reportStatus = () => {};
      };
    },
  };
}
