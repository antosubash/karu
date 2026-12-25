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
      className="min-h-11 rounded-full border border-border bg-surface-subtle px-3 py-1 text-base font-medium text-ink sm:min-h-0 sm:text-xs"
    >
      {locales.map((code) => (
        <option key={code} value={code}>
          {languageName(code)}
        </option>
      ))}
    </select>
  );
}
