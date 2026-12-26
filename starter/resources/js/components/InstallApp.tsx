import { useEffect } from "react";
import { useI18n } from "../hooks/useI18n";
import { usePwa, whenPwaReady } from "../hooks/usePwa";

/** A button to install the app, or how to do it on an iPhone. Nothing when neither applies.
 * Place it where nothing follows that would move when it appears. */
export function InstallApp() {
  const { _ } = useI18n();
  const { installed, canInstall, installByHand, install } = usePwa();
  // With a button of our own, the browser shows no banner of its own.
  useEffect(() => whenPwaReady((pwa) => pwa.offerInstall()), []);

  if (installed || (!canInstall && !installByHand)) return null;
  return canInstall ? (
    <button
      type="button"
      onClick={() => void install()}
      className="mt-8 inline-flex min-h-11 items-center justify-center rounded-lg border border-field-border bg-surface px-5 py-2.5 text-sm font-semibold text-ink hover:bg-surface-subtle"
    >
      {_("Install app")}
    </button>
  ) : (
    <p className="mt-8 text-sm text-ink-muted">
      {_('To install this app, open the share menu and choose "Add to Home Screen".')}
    </p>
  );
}
