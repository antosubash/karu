import type { ReactNode } from "react";
import { Head, Link, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";
import { BrandLogo } from "./BrandLogo";
import { LogoutButton } from "./LogoutButton";
import { SkipLink } from "./SkipLink";

type NavLink = {
  href: string;
  label: string;
  /** The path of an icon that is 24 by 24. */
  icon: string;
  /** For a page that is not of React, which loads in full. */
  external?: boolean;
};

const LINK =
  "grid min-h-12 grid-cols-1 content-center justify-items-center gap-0.5 rounded-lg px-1 text-center text-xs font-semibold text-ink-muted hover:bg-surface-subtle aria-[current]:bg-accent-surface aria-[current]:text-accent lg:flex lg:min-h-11 lg:items-center lg:justify-start lg:gap-3 lg:px-3 lg:text-start lg:text-base lg:font-medium lg:text-ink";

/**
 * The frame of the pages for users. The navigation is a bar at the bottom of a phone, a rail of
 * icons on a tablet, and a sidebar on a desktop. With one link only, a phone doesn't need the bar.
 */
export function AppShell({ title, children }: { title: string; children: ReactNode }) {
  const { _ } = useI18n();
  const { props, url } = usePage<{ auth: { user: { name: string } | null } }>();
  const name = props.auth.user?.name ?? "";
  // Add your pages here. More than four don't fit the bar of a phone.
  const links: NavLink[] = [
    { href: "/dashboard", label: _("Home"), icon: "M4 11 12 4.5 20 11M6 9.5V19.5H18V9.5M10 19.5V14H14V19.5" },
  ];

  return (
    <div className="sm:grid sm:grid-cols-[calc(5.75rem+var(--safe-start))_minmax(0,1fr)] lg:grid-cols-[calc(15.5rem+var(--safe-start))_minmax(0,1fr)]">
      <Head title={title} />
      <header className="flex min-h-15 flex-wrap items-center justify-between gap-x-4 border-border pt-[max(0.5rem,env(safe-area-inset-top))] ps-[max(1rem,var(--safe-start))] pe-[max(1rem,var(--safe-end))] text-ink sm:sticky sm:top-0 sm:h-dvh sm:flex-col sm:flex-nowrap sm:items-stretch sm:justify-start sm:gap-y-4 sm:overflow-y-auto sm:border-e sm:bg-surface sm:ps-[calc(0.5rem+var(--safe-start))] sm:pe-2 sm:pt-[max(1.25rem,env(safe-area-inset-top))] sm:pb-[calc(1.25rem+var(--karu-pwa-notice,0px))] lg:ps-[calc(0.875rem+var(--safe-start))] lg:pe-3.5">
        <SkipLink />
        <Link
          href="/"
          className="inline-flex min-h-11 min-w-11 items-center gap-2.5 font-bold sm:flex-col sm:justify-center sm:gap-1 sm:text-center sm:text-xs lg:flex-row lg:justify-start lg:gap-2.5 lg:px-2.5 lg:text-start lg:text-base"
        >
          <BrandLogo />
        </Link>
        <nav
          aria-label={_("Main")}
          data-app-bar={links.length > 1 ? "" : undefined}
          className="fixed inset-x-0 bottom-[var(--karu-pwa-notice,0px)] z-40 hidden border-t border-border bg-surface px-2 pt-1.5 pb-[max(0.5rem,env(safe-area-inset-bottom))] data-app-bar:block sm:static sm:block sm:border-0 sm:p-0"
        >
          <ul className="flex gap-1 sm:flex-col">
            {links.map(({ href, label, icon, external }) => {
              const content = (
                <>
                  <svg
                    aria-hidden="true"
                    viewBox="0 0 24 24"
                    className="size-6 shrink-0 fill-none stroke-current stroke-[1.8] lg:size-5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d={icon} />
                  </svg>
                  <span className="max-w-full wrap-anywhere">{label}</span>
                </>
              );
              const here = url.split(/[?#]/)[0];
              const current = here === href || here?.startsWith(`${href}/`) ? "page" : undefined;
              return (
                <li key={href} className="min-w-0 flex-1">
                  {external ? (
                    <a href={href} aria-current={current} className={LINK}>
                      {content}
                    </a>
                  ) : (
                    <Link href={href} aria-current={current} className={LINK}>
                      {content}
                    </Link>
                  )}
                </li>
              );
            })}
          </ul>
        </nav>
        <div className="flex items-center sm:mt-auto sm:flex-col lg:flex-row lg:gap-x-3 lg:px-2.5">
          <span className="sr-only lg:not-sr-only lg:min-w-0 lg:flex-1 lg:text-sm lg:font-semibold lg:wrap-anywhere">
            {name}
          </span>
          <LogoutButton className="inline-flex min-h-11 min-w-11 cursor-pointer items-center justify-center text-sm font-medium hover:underline sm:text-xs lg:text-sm" />
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl ps-[max(1rem,var(--safe-start))] pe-[max(1rem,var(--safe-end))] pt-2 pb-[calc(1.75rem+var(--app-bar,0px))] sm:ps-7 sm:pe-[max(1.75rem,var(--safe-end))] sm:pt-[max(1.75rem,env(safe-area-inset-top))] sm:pb-7 lg:ps-10 lg:pe-10 lg:pt-10 lg:pb-10">
        {children}
      </main>
    </div>
  );
}
