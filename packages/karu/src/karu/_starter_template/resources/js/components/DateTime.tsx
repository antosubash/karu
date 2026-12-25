import { useSyncExternalStore } from "react";
import { useI18n } from "../hooks/useI18n";

type DateTimeProps = {
  /** A date or a moment as the server sends it, such as `2026-03-01T14:30:00+00:00`. */
  value: string;
  options?: Intl.DateTimeFormatOptions;
};

const subscribe = () => () => {};

/** Show a date or a moment in the reader's language and time zone. */
export function DateTime({ value, options }: DateTimeProps) {
  const { locale } = useI18n();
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
  const format = new Intl.DateTimeFormat(locale, {
    ...(options ?? { dateStyle: "medium", timeStyle: dateOnly ? undefined : "short" }),
    // A date without a time is the same day everywhere.
    ...(dateOnly || !inBrowser ? { timeZone: "UTC" } : {}),
  });
  return <time dateTime={value}>{format.format(moment)}</time>;
}

export default DateTime;
