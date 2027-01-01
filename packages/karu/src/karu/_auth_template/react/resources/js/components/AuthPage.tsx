import type { ReactNode } from "react";
import { Head, Link } from "@inertiajs/react";
import { BrandLogo } from "./BrandLogo";
import { SkipLink } from "./SkipLink";

type AuthPageProps = {
  /** What the browser's tab says. */
  title: string;
  /** What the page says on top, if not the title. */
  heading?: string;
  intro?: ReactNode;
  /** The way to the other pages, below the form. */
  links?: ReactNode;
  children: ReactNode;
};

/** The frame of the login pages: the app's kolam, and the form on a sheet below or beside it. */
export function AuthPage({ title, heading = title, intro, links, children }: AuthPageProps) {
  return (
    <div className="grid min-h-dvh grid-cols-1 grid-rows-[auto_1fr] sm:grid-cols-[42fr_58fr] sm:grid-rows-1 lg:grid-cols-2">
      <Head title={title} />
      <header className="relative h-[clamp(9rem,30svh,16rem)] overflow-hidden bg-accent-deep pt-[max(0.75rem,env(safe-area-inset-top))] pr-5 pl-[max(1.25rem,env(safe-area-inset-left))] text-on-accent-deep [--karu-focus:var(--karu-on-accent-deep)] sm:h-auto sm:pt-7 lg:px-10">
        <div
          aria-hidden="true"
          className="kolam absolute start-1/2 top-17 w-90 -translate-x-1/2 sm:top-1/2 sm:w-[min(130%,42rem)] sm:-translate-y-1/2 rtl:translate-x-1/2"
        />
        <div className="relative">
          <SkipLink />
          <Link href="/" className="inline-flex min-h-11 min-w-11 items-center gap-2.5 font-bold">
            <BrandLogo onDeep />
          </Link>
        </div>
      </header>
      <main className="relative -mt-7 rounded-t-[1.75rem] bg-bg pt-7 pr-[max(1.25rem,env(safe-area-inset-right))] pb-8 pl-[max(1.25rem,env(safe-area-inset-left))] sm:mt-0 sm:grid sm:content-center sm:rounded-none sm:px-10 sm:py-12">
        <div className="mx-auto w-full max-w-100">
          <h1 className="text-[1.75rem] leading-tight font-bold tracking-tight text-balance text-ink sm:text-3xl">
            {heading}
          </h1>
          {intro && <p className="mt-2 wrap-anywhere text-ink-muted">{intro}</p>}
          <div className="mt-6 [&_form>button:last-child]:min-h-12 [&_form>button:last-child]:w-full [&_input:not([type=checkbox])]:min-h-12 [&>form>label:first-child]:mt-0">
            {children}
          </div>
          {links && (
            <div className="mt-4 flex flex-wrap items-center justify-center gap-x-2 text-ink sm:justify-start [&>a]:inline-flex [&>a]:min-h-11 [&>a]:items-center [&>a]:font-semibold">
              {links}
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
