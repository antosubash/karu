import { useEffect, useRef } from "react";
import { router, usePage } from "@inertiajs/react";

export const LIVE_EVENT_NAME = "karu:inertia:live";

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
    if (entries.length === 0) {
      return;
    }

    const channels = Array.from(
      new Set(entries.flatMap(([, cfg]) => cfg.channels)),
    );
    if (channels.length === 0) {
      return;
    }

    let disposed = false;
    const subscribedChannels = new Set<string>();
    const pendingByDelay = new Map<number, Set<string>>();
    const timersByDelay = new Map<number, number>();

    const triggerReload = (propKeys: string[]): void => {
      if (disposed || propKeys.length === 0) {
        return;
      }
      router.reload({ only: propKeys });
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

    const socket = new WebSocket(resolveWebSocketUrl(url));

    const sendFrame = (payload: Record<string, unknown>): void => {
      if (!disposed && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify(payload));
      }
    };

    const subscribeAll = async (socketId: string): Promise<void> => {
      for (const channel of channels) {
        if (disposed) {
          return;
        }
        if (isRestrictedChannel(channel)) {
          try {
            const authPayload = await authorizeChannel(
              authEndpoint,
              socketId,
              channel,
            );
            if (!authPayload || disposed) {
              continue;
            }
            sendFrame({
              event: "karu:subscribe",
              data: {
                channel,
                ...(authPayload.auth ? { auth: authPayload.auth } : {}),
                ...(authPayload.channel_data
                  ? { channel_data: authPayload.channel_data }
                  : {}),
              },
            });
            subscribedChannels.add(channel);
          } catch {
            // Authorization failed or network error; skip restricted channel.
          }
        } else {
          sendFrame({ event: "karu:subscribe", data: { channel } });
          subscribedChannels.add(channel);
        }
      }
    };

    socket.addEventListener("message", (event: MessageEvent<string>) => {
      if (disposed || typeof event.data !== "string") {
        return;
      }
      let frame: ReverbFrame;
      try {
        frame = JSON.parse(event.data) as ReverbFrame;
      } catch {
        return;
      }

      if (frame.event === "karu:connection_established") {
        const socketId =
          typeof frame.data?.socket_id === "string"
            ? frame.data.socket_id
            : "";
        if (socketId) {
          onConnectedRef.current?.(socketId);
          void subscribeAll(socketId);
        }
        return;
      }

      if (!frame.channel || !frame.event) {
        return;
      }

      const rawTargetProps = frame.data?.props;
      const targetProps = Array.isArray(rawTargetProps)
        ? new Set(
            rawTargetProps.filter((p): p is string => typeof p === "string"),
          )
        : null;

      const grouped = new Map<number, string[]>();
      for (const [propKey, cfg] of entries) {
        if (
          cfg.event !== frame.event ||
          !cfg.channels.includes(frame.channel)
        ) {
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

      for (const [delay, keys] of grouped.entries()) {
        scheduleReload(keys, delay);
      }
    });

    return () => {
      disposed = true;
      for (const timerId of timersByDelay.values()) {
        window.clearTimeout(timerId);
      }
      timersByDelay.clear();
      pendingByDelay.clear();
      if (socket.readyState === WebSocket.OPEN) {
        for (const channel of subscribedChannels) {
          socket.send(
            JSON.stringify({ event: "karu:unsubscribe", data: { channel } }),
          );
        }
      }
      socket.close();
    };
  }, [url, authEndpoint, enabled, serializedSpec]);
}
