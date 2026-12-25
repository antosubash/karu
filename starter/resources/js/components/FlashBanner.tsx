import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import { HttpNetworkError } from "@inertiajs/core";
import { router, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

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

/** Default layout that shows flashed errors and a visit that could not reach the server. */
export function FlashBanner({ children }: FlashBannerProps) {
  const { _ } = useI18n();
  const { flash } = usePage();
  const message = useUnreachable()
    ? _("The server could not be reached. Please try again.")
    : flash.error;

  return (
    <>
      {message ? (
        <div
          role="alert"
          className="fixed inset-x-0 top-4 z-50 mx-auto max-w-xl px-4"
        >
          <div className="rounded-lg border bg-danger-surface px-4 py-3 text-sm font-medium text-danger shadow-lg">
            {message}
          </div>
        </div>
      ) : null}
      {children}
    </>
  );
}
