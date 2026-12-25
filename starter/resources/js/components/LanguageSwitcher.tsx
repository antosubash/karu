import { router } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

function languageName(locale: string): string {
  return new Intl.DisplayNames([locale], { type: "language" }).of(locale) ?? locale;
}

export default function LanguageSwitcher() {
  const { _, locale, locales } = useI18n();
  if (locales.length < 2) {
    return null;
  }
  return (
    <select
      aria-label={_("Language")}
      value={locale}
      onChange={(event) => router.post("/locale", { locale: event.target.value })}
      className="rounded-full border border-slate-300 dark:border-slate-700 bg-slate-100 dark:bg-slate-800/80 px-3 py-1 text-xs font-medium text-slate-700 dark:text-slate-300"
    >
      {locales.map((code) => (
        <option key={code} value={code}>
          {languageName(code)}
        </option>
      ))}
    </select>
  );
}
