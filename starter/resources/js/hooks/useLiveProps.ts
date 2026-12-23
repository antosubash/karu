import { useEffect, useRef } from "react";
import { router, usePage } from "@inertiajs/react";

export const LIVE_EVENT_NAME = "inertia:live";

export interface LivePropConfig {
  channels: string[];
  event: string;
  throttleMs: number;
}

export type LivePropsMap = Record<string, LivePropConfig>;

export interface UseLivePropsOptions {
  /** WebSocket endpoint path or absolute ws(s):// URL (defaults to `/app`). */
  url?: string;
  /** Authorization endpoint for private/presence channels (defaults to `/broadcasting/auth`). */
  authEndpoint?: string;
  /** Toggle live subscriptions on or off (defaults to `true`). */
  enabled?: boolean;
  /** Optional callback invoked once Reverb assigns a `socket_id`. */
  onConnected?: (socketId: string) => void;
}

interface ReverbFrame {
  event?: string;
  channel?: string;
  data?: Record<string, unknown>;
}

const RESTRICTED_PREFIXES = ["private-", "presence-"] as const;
const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;

function resolveWebSocketUrl(url: string): string {
  if (url.startsWith("ws://") || url.startsWith("wss://")) {
    return url;
  }
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const path = url.startsWith("/") ? url : `/${url}`;
  return `${protocol}//${window.location.host}${path}`;
}

function readXsrfToken(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)XSRF-TOKEN=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : null;
}

function isRestrictedChannel(channel: string): boolean {
  return RESTRICTED_PREFIXES.some((prefix) => channel.startsWith(prefix));
}

async function authorizeChannel(
  authEndpoint: string,
  socketId: string,
  channel: string,
): Promise<{ auth?: string; channel_data?: string } | null> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json",
  };
  const xsrf = readXsrfToken();
  if (xsrf) {
    headers["X-XSRF-TOKEN"] = xsrf;
  }
  const response = await fetch(authEndpoint, {
    method: "POST",
    credentials: "same-origin",
    headers,
    body: JSON.stringify({ socket_id: socketId, channel_name: channel }),
  });
  if (!response.ok) {
    return null;
  }
  return (await response.json()) as { auth?: string; channel_data?: string };
}

function parseReverbFrame(raw: unknown): ReverbFrame | null {
  if (typeof raw !== "string") {
    return null;
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as ReverbFrame) : null;
  } catch {
    return null;
  }
}

function matchLivePropsByDelay(
  entries: [string, LivePropConfig][],
  frame: ReverbFrame,
): Map<number, string[]> {
  const grouped = new Map<number, string[]>();
  if (!frame.channel || !frame.event) {
    return grouped;
  }
  const rawProps = frame.data?.props;
  const targetProps = Array.isArray(rawProps)
    ? new Set(rawProps.filter((p): p is string => typeof p === "string"))
    : null;

  for (const [propKey, cfg] of entries) {
    if (cfg.event !== frame.event || !cfg.channels.includes(frame.channel)) {
      continue;
    }
    if (targetProps !== null && !targetProps.has(propKey)) {
      continue;
    }
    const delay = Math.max(0, Number(cfg.throttleMs) || 0);
    const list = grouped.get(delay);
    if (list) {
      list.push(propKey);
    } else {
      grouped.set(delay, [propKey]);
    }
  }
  return grouped;
}

/**
 * Subscribe the current Inertia page to Karu Reverb live-prop invalidations
 * emitted by `karu.inertia.live()` / `karu.inertia.broadcast_live()`.
 */
export function useLiveProps(options: UseLivePropsOptions = {}): void {
  const {
    url = "/app",
    authEndpoint = "/broadcasting/auth",
    enabled = true,
    onConnected,
  } = options;

  const page = usePage();
  const liveProps = (page as unknown as { liveProps?: LivePropsMap }).liveProps;
  const serializedSpec = liveProps ? JSON.stringify(liveProps) : "";

  const onConnectedRef = useRef(onConnected);
  onConnectedRef.current = onConnected;

  useEffect(() => {
    if (!enabled || !serializedSpec || typeof window === "undefined") {
      return;
    }

    const parsed = JSON.parse(serializedSpec) as LivePropsMap;
    const entries = Object.entries(parsed);
    const channels = Array.from(
      new Set(entries.flatMap(([, cfg]) => cfg.channels)),
    );
    if (entries.length === 0 || channels.length === 0) {
      return;
    }

    let disposed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | null = null;
    let reconnectAttempt = 0;
    let hasConnectedOnce = false;
    const subscribedChannels = new Set<string>();
    const pendingByDelay = new Map<number, Set<string>>();
    const timersByDelay = new Map<number, number>();
    const allPropKeys = entries.map(([propKey]) => propKey);

    const triggerReload = (propKeys: string[]): void => {
      if (!disposed && propKeys.length > 0) {
        router.reload({ only: propKeys, preserveErrors: true });
      }
    };

    const scheduleReload = (propKeys: string[], throttleMs: number): void => {
      if (throttleMs <= 0) {
        triggerReload(propKeys);
        return;
      }
      let bucket = pendingByDelay.get(throttleMs);
      if (!bucket) {
        bucket = new Set<string>();
        pendingByDelay.set(throttleMs, bucket);
      }
      for (const key of propKeys) {
        bucket.add(key);
      }
      if (!timersByDelay.has(throttleMs)) {
        const timerId = window.setTimeout(() => {
          timersByDelay.delete(throttleMs);
          const keys = Array.from(pendingByDelay.get(throttleMs) ?? []);
          pendingByDelay.delete(throttleMs);
          triggerReload(keys);
        }, throttleMs);
        timersByDelay.set(throttleMs, timerId);
      }
    };

    const sendFrame = (ws: WebSocket, payload: Record<string, unknown>): void => {
      if (!disposed && ws === socket && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(payload));
      }
    };

    const subscribeAll = async (ws: WebSocket, socketId: string): Promise<void> => {
      subscribedChannels.clear();
      for (const channel of channels) {
        if (disposed || ws !== socket) {
          return;
        }
        if (isRestrictedChannel(channel)) {
          try {
            const auth = await authorizeChannel(authEndpoint, socketId, channel);
            if (!auth || disposed || ws !== socket) {
              continue;
            }
            sendFrame(ws, {
              event: "karu:subscribe",
              data: {
                channel,
                ...(auth.auth ? { auth: auth.auth } : {}),
                ...(auth.channel_data ? { channel_data: auth.channel_data } : {}),
              },
            });
            subscribedChannels.add(channel);
          } catch {
            // Authorization failed or network error; skip restricted channel.
          }
        } else {
          sendFrame(ws, { event: "karu:subscribe", data: { channel } });
          subscribedChannels.add(channel);
        }
      }
    };

    const connect = (): void => {
      if (disposed) {
        return;
      }
      const ws = new WebSocket(resolveWebSocketUrl(url));
      socket = ws;

      ws.addEventListener("message", (event: MessageEvent<string>) => {
        if (disposed || ws !== socket) {
          return;
        }
        const frame = parseReverbFrame(event.data);
        if (!frame) {
          return;
        }
        if (frame.event === "karu:connection_established") {
          const socketId =
            typeof frame.data?.socket_id === "string" ? frame.data.socket_id : "";
          if (socketId) {
            const isReconnect = hasConnectedOnce;
            hasConnectedOnce = true;
            reconnectAttempt = 0;
            onConnectedRef.current?.(socketId);
            void subscribeAll(ws, socketId);
            if (isReconnect) {
              triggerReload(allPropKeys);
            }
          }
          return;
        }
        for (const [delay, keys] of matchLivePropsByDelay(entries, frame)) {
          scheduleReload(keys, delay);
        }
      });

      ws.addEventListener("close", () => {
        if (disposed || ws !== socket) {
          return;
        }
        subscribedChannels.clear();
        const delay = Math.min(RECONNECT_BASE_MS * 2 ** reconnectAttempt, RECONNECT_MAX_MS);
        reconnectAttempt += 1;
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          connect();
        }, delay);
      });
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      for (const timerId of timersByDelay.values()) {
        window.clearTimeout(timerId);
      }
      timersByDelay.clear();
      pendingByDelay.clear();
      if (socket) {
        if (socket.readyState === WebSocket.OPEN) {
          for (const channel of subscribedChannels) {
            socket.send(JSON.stringify({ event: "karu:unsubscribe", data: { channel } }));
          }
        }
        socket.close();
        socket = null;
      }
    };
  }, [url, authEndpoint, enabled, serializedSpec]);
}
