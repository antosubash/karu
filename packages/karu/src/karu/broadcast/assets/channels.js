/*
 * The browser's side of Karu's channels, for pages without a build step.
 *
 *   <script src="{{ vendor_asset('karu-live', 'channels.js') }}" defer></script>
 *   <script src="{{ asset('js/board.js') }}" defer></script>
 *
 *   const channels = karuChannels(); // or karuChannels({ url: "wss://ws.example.com/ws" })
 *   channels.private("board.1").listen("card.moved", (card) => { ... });
 *
 * channel(), private(), presence() and notifications() return a channel with listen(event, fn),
 * listenAll(fn), onRefused(fn), onMembers(fn) on presence channels, and leave(). Send
 * channels.socketId() as the header X-Socket-ID, so that broadcast.to_others() leaves this tab out.
 */
(() => {
  "use strict";

  const RETRY_BASE_MS = 1000;
  const RETRY_MAX_MS = 30000;
  const sockets = new Map();

  // Spread out, or every browser would come back at once after the server closed them all.
  const retryDelay = (failed) =>
    Math.min(RETRY_BASE_MS * 2 ** failed, RETRY_MAX_MS) * (1 + 2 * Math.random());

  // Runs an app's callback, so that one that throws doesn't stop the others or the socket.
  const safely = (callback) => {
    try {
      callback();
    } catch (error) {
      reportError(error);
    }
  };

  // The server compares it with the session's token, so another site can't ask in our name.
  const csrfHeaders = () => {
    const found = document.cookie.match(/(?:^|;\s*)XSRF-TOKEN=([^;]*)/);
    return found ? { "X-XSRF-TOKEN": found[1] } : {};
  };

  // Whether the server refused the channel, rather than being unable to answer right now.
  class Refused extends Error {}

  const authorize = async (endpoint, socketId, channel) => {
    const response = await fetch(endpoint, {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json", ...csrfHeaders() },
      body: JSON.stringify({ socket_id: socketId, channel_name: channel }),
      credentials: "same-origin",
    });
    if (response.ok) {
      return response.json();
    }
    const Failure = response.status < 500 && response.status !== 429 ? Refused : Error;
    throw new Failure(`${endpoint} answered ${response.status}`);
  };

  const createSocket = (url, authEndpoint) => {
    const channels = new Map();
    let socket = null;
    let socketId = null;
    let reconnectTimer;
    let failedAttempts = 0;

    const send = (event, data) => {
      if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ event, data }));
      }
    };

    const each = (state, call) => {
      for (const subscriber of [...state.subscribers]) {
        safely(() => call(subscriber));
      }
    };

    const roster = (state) => [...state.members].map(([id, info]) => ({ id, info }));

    const announceMembers = (state) => {
      const members = roster(state);
      each(state, (subscriber) => subscriber.members(members));
    };

    const forgetMembers = (state) => {
      if (state.members.size > 0) {
        state.members.clear();
        announceMembers(state);
      }
    };

    const refuse = (name, state, reason) => {
      console.warn(`Could not subscribe to the channel "${name}".`, reason);
      state.status = "refused";
      forgetMembers(state);
      each(state, (subscriber) => subscriber.refused(reason));
    };

    const subscribe = async (name, state, failedTries = 0) => {
      state.status = "pending";
      state.asked = false;
      if (!/^(private|presence)-/.test(name)) {
        state.asked = true;
        send("karu:subscribe", { channel: name });
        return;
      }
      const usedSocketId = socketId;
      const isCurrent = () => usedSocketId === socketId && channels.get(name) === state;
      try {
        const answer = await authorize(authEndpoint, usedSocketId, name);
        if (isCurrent()) {
          state.asked = true;
          send("karu:subscribe", { channel: name, ...answer });
        }
      } catch (error) {
        if (!isCurrent()) {
          return;
        }
        if (error instanceof Refused) {
          refuse(name, state, error);
          return;
        }
        // The other channels don't wait for this one.
        window.setTimeout(() => {
          if (isCurrent()) {
            void subscribe(name, state, failedTries + 1);
          }
        }, retryDelay(failedTries));
      }
    };

    const receive = (frame) => {
      if (frame.event === "karu:connection_established") {
        socketId = frame.data?.socket_id ?? null;
        failedAttempts = 0;
        for (const [name, state] of channels) {
          void subscribe(name, state);
        }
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
      const isStale = state.status !== "joined";
      switch (frame.event) {
        case "karu_internal:subscription_succeeded":
          if (!state.asked) {
            break;
          }
          state.status = "joined";
          state.members = new Map(Object.entries(frame.data?.presence?.hash ?? {}));
          each(state, (subscriber) => subscriber.joined());
          if (frame.data?.presence) {
            announceMembers(state);
          }
          break;
        case "karu:subscription_error":
        case "karu:error": // such as too many channels on one connection
          refuse(name, state, frame.data);
          break;
        case "karu_internal:member_added":
          if (!isStale) {
            state.members.set(String(frame.data?.id), frame.data?.info);
            announceMembers(state);
          }
          break;
        case "karu_internal:member_removed":
          if (!isStale) {
            state.members.delete(String(frame.data?.id));
            announceMembers(state);
          }
          break;
        default:
          if (!isStale) {
            each(state, (subscriber) => subscriber.message(frame.event ?? "", frame.data));
          }
      }
    };

    const connect = () => {
      const target = new URL(url, window.location.href);
      target.protocol = target.protocol.replace("http", "ws");
      const current = new WebSocket(target);
      socket = current;
      current.addEventListener("message", (message) => {
        if (current === socket) {
          receive(JSON.parse(message.data));
        }
      });
      current.addEventListener("close", () => {
        if (current !== socket) {
          return;
        }
        socket = null;
        socketId = null;
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = undefined;
          connect();
        }, retryDelay(failedAttempts));
        failedAttempts += 1;
        // Last, because a callback may join or leave. The server closes a socket when its user's
        // access ends, so nothing it told us still holds.
        const lost = [...channels.values()];
        for (const state of lost) {
          state.status = "pending";
        }
        for (const state of lost) {
          forgetMembers(state);
        }
      });
    };

    // Closing on purpose is not a lost connection.
    const close = () => {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = undefined;
      failedAttempts = 0;
      const current = socket;
      socket = null;
      socketId = null;
      current?.close();
    };

    const join = (name, subscriber) => {
      let state = channels.get(name);
      const isNewChannel = !state;
      if (!state) {
        state = { subscribers: new Set(), status: "pending", members: new Map(), asked: false };
        channels.set(name, state);
      }
      state.subscribers.add(subscriber);
      const joinedState = state;

      if (isNewChannel || state.status === "refused") {
        // A refusal may no longer hold, so someone new asking is a reason to ask again.
        state.status = "pending";
        if (socketId !== null) {
          queueMicrotask(() => {
            if (socketId !== null && channels.get(name) === joinedState) {
              void subscribe(name, joinedState);
            }
          });
        } else if (socket === null && reconnectTimer === undefined) {
          connect();
        }
      } else if (state.status === "joined" && name.startsWith("presence-")) {
        queueMicrotask(() => {
          if (joinedState.status === "joined" && joinedState.subscribers.has(subscriber)) {
            safely(() => subscriber.members(roster(joinedState)));
          }
        });
      }

      return () => {
        if (!joinedState.subscribers.delete(subscriber) || joinedState.subscribers.size > 0) {
          return;
        }
        channels.delete(name);
        send("karu:unsubscribe", { channel: name });
        // Not at once: code that leaves and joins in one go keeps the connection.
        queueMicrotask(() => {
          if (channels.size === 0) {
            close();
          }
        });
      };
    };

    return { join, socketId: () => socketId };
  };

  window.karuChannels = ({ url = "/ws", authEndpoint = "/broadcasting/auth" } = {}) => {
    const key = `${url} ${authEndpoint}`;
    let socket = sockets.get(key);
    if (!socket) {
      socket = createSocket(url, authEndpoint);
      sockets.set(key, socket);
    }

    const open = (name) => {
      const events = [];
      const refusals = [];
      const watchers = [];
      let members = [];
      let refused = null;
      const leave = socket.join(name, {
        joined() {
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
          members = current;
          for (const handler of watchers) {
            safely(() => handler(members));
          }
        },
      });

      return {
        listen(event, handler) {
          events.push([event, (_, data) => handler(data)]);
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
      presence: (name) => open(`presence-${name}`),
      notifications: (userId) => open(`private-users.${userId}`),
      socketId: () => socket.socketId(),
    };
  };
})();
