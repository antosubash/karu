import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import { HttpNetworkError } from "@inertiajs/core";
import { router, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";
import { usePwa } from "../hooks/usePwa";

type FlashBannerProps = {
  children: ReactNode;
};

/** Whether a visit got no answer, as when the server or the connection is down. */
function useUnreachable(): boolean {
  const [unreachable, setUnreachable] = useState(false);
  useEffect(() => {
    const answered = () => setUnreachable(false);
    const stops = [
      router.on("start", (event) => {
        if (!event.detail.visit.async) {
          answered(); // the visitor tries again; a poll or a prefetch says nothing yet
        }
      }),
      router.on("success", answered),
      router.on("error", answered), // the server answered, with validation errors
      router.on("httpException", answered), // with a page that is not Inertia's
      router.on("navigate", answered),
      router.on("networkError", (event) => {
        // A page that fails to load arrives here too, and that is a bug, not the network.
        if (event.detail.error instanceof HttpNetworkError) {
          setUnreachable(true);
        }
      }),
    ];
    return () => stops.forEach((stop) => stop());
  }, []);
  return unreachable;
}

/** Default layout that shows flashed messages, a visit that could not reach the server, and
 * that there is no connection. */
export function FlashBanner({ children }: FlashBannerProps) {
  const { _ } = useI18n();
  const { flash } = usePage();
  const unreachable = useUnreachable();
  const { online } = usePwa();
  const [dismissed, setDismissed] = useState<{ flash: typeof flash; unreachable: boolean } | null>(
    null,
  );
  const isDismissed =
    dismissed !== null && dismissed.flash === flash && dismissed.unreachable === unreachable;

  const errorMessage = unreachable
    ? _("The server could not be reached. Please try again.")
    : flash.error;
  const statusMessage = flash.status;
  const dismiss = () => setDismissed({ flash, unreachable });

  return (
    <>
      {/* At the end of the screen, above Karu's own notice, so it never covers the header. */}
      <div className="pointer-events-none fixed inset-x-0 bottom-[calc(max(1rem,env(safe-area-inset-bottom))+var(--app-bar,0px)+var(--karu-pwa-notice,0px))] z-50 mx-auto flex max-w-xl flex-col gap-2 px-4">
        {/* Always in the page, because a screen reader only reads what changes inside it. */}
        <p
          aria-live="polite"
          className={
            online
              ? "sr-only"
              : "rounded-lg border bg-warning-surface px-4 py-3 text-center text-sm font-medium text-warning shadow-lg"
          }
        >
          {online ? "" : _("You are offline.")}
        </p>
        {!isDismissed && errorMessage ? (
          <div
            role="alert"
            className="pointer-events-auto flex items-start justify-between gap-3 rounded-lg border bg-danger-surface px-4 py-3 text-sm font-medium text-danger shadow-lg"
          >
            <span className="min-w-0 wrap-anywhere">{errorMessage}</span>
            <button
              type="button"
              onClick={dismiss}
              aria-label={_("Dismiss")}
              className="-my-3 -me-3 inline-flex size-11 shrink-0 items-center justify-center rounded text-current opacity-70 hover:opacity-100"
            >
              <span aria-hidden="true">×</span>
            </button>
          </div>
        ) : null}
        {!isDismissed && statusMessage ? (
          <div
            role="status"
            className="pointer-events-auto flex items-start justify-between gap-3 rounded-lg border bg-success-surface px-4 py-3 text-sm font-medium text-success shadow-lg"
          >
            <span className="min-w-0 wrap-anywhere">{statusMessage}</span>
            <button
              type="button"
              onClick={dismiss}
              aria-label={_("Dismiss")}
              className="-my-3 -me-3 inline-flex size-11 shrink-0 items-center justify-center rounded text-current opacity-70 hover:opacity-100"
            >
              <span aria-hidden="true">×</span>
            </button>
          </div>
        ) : null}
      </div>
      {children}
      {/* Room to scroll the end of the page clear of it. */}
      {online ? null : <div aria-hidden="true" className="h-20" />}
    </>
  );
}
