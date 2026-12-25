import type { ReactNode } from "react";
import { usePage } from "@inertiajs/react";

type FlashBannerProps = {
  children: ReactNode;
};

/** Default layout displaying flashed errors (such as a 419 page-expired form submit). */
export function FlashBanner({ children }: FlashBannerProps) {
  const { flash } = usePage();
  const message = typeof flash.error === "string" && flash.error ? flash.error : null;

  return (
    <>
      {message ? (
        <div
          role="alert"
          className="fixed inset-x-0 top-4 z-50 mx-auto max-w-xl px-4"
        >
          <div className="rounded-2xl border border-rose-500/40 bg-rose-50 px-4 py-3 text-sm font-medium text-rose-800 shadow-lg dark:bg-rose-950/90 dark:text-rose-200">
            {message}
          </div>
        </div>
      ) : null}
      {children}
    </>
  );
}
