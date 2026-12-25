import { useMemo } from "react";
import { usePage } from "@inertiajs/react";

/** What Karu shares in the `i18n` prop: messages from `locales/<locale>/LC_MESSAGES/frontend.po`. */
export interface I18nProps {
  locale: string;
  /** Which way that language is written. */
  dir: "ltr" | "rtl";
  locales: string[];
  /** The language's own messages first, then those of the languages it falls back to. */
  catalogs: { messages: Record<string, string | string[]>; plural: number[] }[];
}

export type Values = Record<string, string | number>;

export interface I18n {
  /** The language of this page, such as `es` or `pt-BR`; pass it to `Intl` for dates and numbers. */
  locale: string;
  /** Which way that language is written. */
  dir: "ltr" | "rtl";
  /** Every language the app has, the default first. */
  locales: string[];
  _: (message: string, values?: Values) => string;
  /** Choose the form for `n`; `{n}` is filled in for you. */
  ngettext: (singular: string, plural: string, n: number, values?: Values) => string;
  /** Like `_`, for text that needs a different translation in each `context`. */
  pgettext: (context: string, message: string, values?: Values) => string;
  npgettext: (
    context: string,
    singular: string,
    plural: string,
    n: number,
    values?: Values,
  ) => string;
}

function fill(text: string, values: Values): string {
  return text.replace(/\{([A-Za-z_]\w*)\}/g, (placeholder, name: string) =>
    Object.hasOwn(values, name) ? String(values[name]) : placeholder,
  );
}

function pluralForm(forms: string[], table: number[], n: number): string {
  if (!Number.isInteger(n) || n < 0) {
    return forms[forms.length - 1]; // the general form, as in "1.5 hours"
  }
  if (n < 200) {
    return forms[table[n]];
  }
  return forms[n % 1_000_000 === 0 ? table[200] : table[100 + (n % 100)]];
}

export function createI18n(props?: I18nProps): I18n {
  const { locale = "en", dir = "ltr", locales = ["en"], catalogs = [] } = props ?? {};

  function translate(key: string, message: string, values: Values): string {
    for (const { messages, plural: table } of catalogs) {
      const found = Object.hasOwn(messages, key) ? messages[key] : undefined;
      if (found !== undefined) {
        return fill(typeof found === "string" ? found : pluralForm(found, table, 1), values);
      }
    }
    return fill(message, values);
  }

  function translatePlural(
    key: string,
    singular: string,
    plural: string,
    n: number,
    values: Values,
  ): string {
    const filled = { n, ...values };
    for (const { messages, plural: table } of catalogs) {
      const found = Object.hasOwn(messages, key) ? messages[key] : undefined;
      if (Array.isArray(found)) {
        return fill(pluralForm(found, table, n), filled);
      }
    }
    return fill(n === 1 ? singular : plural, filled);
  }

  return {
    locale,
    dir,
    locales,
    _: (message, values = {}) => translate(message, message, values),
    ngettext: (singular, plural, n, values = {}) =>
      translatePlural(singular, singular, plural, n, values),
    pgettext: (context, message, values = {}) =>
      translate(`${context}\u0004${message}`, message, values),
    npgettext: (context, singular, plural, n, values = {}) =>
      translatePlural(`${context}\u0004${singular}`, singular, plural, n, values),
  };
}

/**
 * Translate text in a component, in the language Karu chose for the request.
 *
 * `i18n:extract` collects the calls, so pass the text itself, not a variable or a template string
 * with values in it. Mark each value as `{name}` and pass them as the last argument.
 */
export function useI18n(): I18n {
  const props = usePage().props.i18n as I18nProps | undefined;
  return useMemo(() => createI18n(props), [props]);
}
