import { useSyncExternalStore } from "react";
import { usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type DateTimeProps = {
  /** A date or a moment as the server sends it, such as `2026-03-01T14:30:00+00:00`. */
  value: string;
  options?: Intl.DateTimeFormatOptions;
  /**
   * Which zone to show a moment in. "app" is `APP_TIMEZONE`, the zone that forms are read in,
   * so what someone typed is what they see. "reader" is the zone of their device.
   */
  zone?: "app" | "reader";
};

const subscribe = () => () => {};

/** `APP_TIMEZONE`, if the app shares it as `app_timezone`. */
export function useTimeZone(): string | undefined {
  const shared = usePage().props.app_timezone;
  if (typeof shared !== "string") {
    return undefined;
  }
  return shared === "Z" ? "UTC" : shared; // Karu takes "Z" for UTC, which browsers don't
}

/** Whether this browser can show times in a zone. It may not know a very new name. */
function isKnown(timeZone: string): boolean {
  try {
    new Intl.DateTimeFormat("en", { timeZone });
    return true;
  } catch {
    return false;
  }
}

/** The short name of a zone at a moment, such as "CEST" or "GMT+2". */
function zoneName(moment: Date, locale: string, timeZone: string | undefined) {
  const parts = new Intl.DateTimeFormat(locale, { timeZone, timeZoneName: "short" });
  return parts.formatToParts(moment).find((part) => part.type === "timeZoneName")?.value;
}

/** Show a date or a moment in the reader's language. A time comes with the name of its zone. */
export function DateTime({ value, options, zone = "app" }: DateTimeProps) {
  const { locale } = useI18n();
  const appZone = useTimeZone();
  // The server doesn't know the reader's time zone, so it renders UTC, and so does the
  // hydration that has to match it. The browser's own time zone follows at once.
  const inBrowser = useSyncExternalStore(subscribe, () => true, () => false);
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(value);
  const hasZone = /(Z|T.*[+-]\d{2}(:?\d{2})?| .*[+-]\d{2}(:?\d{2})?)$/.test(value);
  const iso = value.replace(" ", "T").replace(/([+-]\d{2})$/, dateOnly ? "$1" : "$1:00");
  const moment = new Date(dateOnly || hasZone ? iso : `${iso}Z`); // Karu keeps UTC
  if (Number.isNaN(moment.getTime())) {
    return <>{value}</>; // not a date: show it as it came, rather than break the page
  }
  const shown: Intl.DateTimeFormatOptions = options ?? {
    dateStyle: "medium",
    timeStyle: dateOnly ? undefined : "short",
  };
  // A date without a time is the same day everywhere.
  const wanted = zone === "app" && appZone && isKnown(appZone) ? appZone : undefined;
  const timeZone = dateOnly ? "UTC" : (shown.timeZone ?? wanted ?? (inBrowser ? undefined : "UTC"));
  const text = new Intl.DateTimeFormat(locale, { ...shown, timeZone }).format(moment);
  const parts = ["hour", "minute", "second", "dayPeriod", "fractionalSecondDigits"] as const;
  const hasTime = Boolean(shown.timeStyle) || parts.some((part) => shown[part]);
  // The "long" and "full" styles name the zone themselves.
  const namesItself = shown.timeStyle === "long" || shown.timeStyle === "full";
  const named = !dateOnly && hasTime && !namesItself && !shown.timeZoneName;
  const name = named ? zoneName(moment, locale, timeZone) : undefined;
  return <time dateTime={value}>{name ? `${text} ${name}` : text}</time>;
}

export default DateTime;
