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
          <div className="rounded-lg border bg-danger-surface px-4 py-3 text-sm font-medium text-danger shadow-lg">
            {message}
          </div>
        </div>
      ) : null}
      {children}
    </>
  );
}
