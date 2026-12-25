import { karuSocket, safely, type KaruSocketOptions, type Member, type Subscriber } from "./karuSocket";

export type { Member };

export interface Channel {
  /** Hear one event, by the name the server broadcasts it as. */
  listen<Data = unknown>(event: string, handler: (data: Data) => void): this;
  /** Hear every event on the channel, such as all of a user's notifications. */
  listenAll(handler: (event: string, data: unknown) => void): this;
  /** The server refused the channel, or took it away. */
  onRefused(handler: (reason: unknown) => void): this;
  leave(): void;
}

export interface PresenceChannel<Info> extends Channel {
  /** Who is on the channel, after every change. Empty while the connection is lost. */
  onMembers(handler: (members: Member<Info>[]) => void): this;
}

export interface KaruChannels {
  channel(name: string): Channel;
  private(name: string): Channel;
  presence<Info = Record<string, unknown>>(name: string): PresenceChannel<Info>;
  /** A user's `broadcast` notifications, on `private-users.{id}`. */
  notifications(userId: string | number): Channel;
  /** Send it as `X-Socket-ID`, so `broadcast.to_others()` leaves this tab out. */
  socketId(): string | null;
}

/**
 * Listens on Karu Reverb, over the socket that live props use too.
 *
 * Call `leave()` when done, such as in an effect's cleanup.
 */
export function karuChannels(options: KaruSocketOptions = {}): KaruChannels {
  const socket = karuSocket(options);

  const open = <Info>(name: string): PresenceChannel<Info> => {
    const events: [string | null, (event: string, data: unknown) => void][] = [];
    const refusals: ((reason: unknown) => void)[] = [];
    const watchers: ((members: Member<Info>[]) => void)[] = [];
    let members: Member<Info>[] = [];
    let refused: { reason: unknown } | null = null;

    const subscriber: Subscriber = {
      joined: () => {
        refused = null;
      },
      refused(reason) {
        refused = { reason };
        for (const handler of refusals) {
          safely(() => handler(reason));
        }
      },
      message(event, data) {
        for (const [wanted, handler] of events) {
          if (wanted === null ? !/^karu(_internal)?:/.test(event) : wanted === event) {
            safely(() => handler(event, data));
          }
        }
      },
      members(current) {
        members = current as Member<Info>[];
        for (const handler of watchers) {
          safely(() => handler(members));
        }
      },
    };
    const leave = socket.join(name, subscriber);

    return {
      listen<Data>(event: string, handler: (data: Data) => void) {
        events.push([event, (_, data) => handler(data as Data)]);
        return this;
      },
      listenAll(handler) {
        events.push([null, handler]);
        return this;
      },
      onRefused(handler) {
        refusals.push(handler);
        if (refused) {
          handler(refused.reason);
        }
        return this;
      },
      onMembers(handler) {
        watchers.push(handler);
        if (members.length > 0) {
          handler(members);
        }
        return this;
      },
      leave() {
        events.length = refusals.length = watchers.length = 0;
        leave();
      },
    };
  };

  return {
    channel: (name) => open(name),
    private: (name) => open(`private-${name}`),
    presence: <Info>(name: string) => open<Info>(`presence-${name}`),
    notifications: (userId) => open(`private-users.${userId}`),
    socketId: () => socket.socketId(),
  };
}
