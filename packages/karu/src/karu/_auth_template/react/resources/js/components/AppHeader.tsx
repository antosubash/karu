import { Link, usePage } from "@inertiajs/react";
import { AccountMenu } from "./AccountMenu";

/** The bar on top of the login pages and the pages for users. */
export function AppHeader() {
  const { brand } = usePage<{ brand: { name: string } }>().props;

  return (
    <header className="flex min-h-15 flex-wrap items-center justify-between gap-x-5 border-b border-border bg-surface pt-[max(0.5rem,env(safe-area-inset-top))] pb-2 pl-[max(1rem,env(safe-area-inset-left))] pr-[max(1rem,env(safe-area-inset-right))] sm:pl-[max(1.5rem,env(safe-area-inset-left))] sm:pr-[max(1.5rem,env(safe-area-inset-right))]">
      <Link href="/" className="inline-flex min-h-11 min-w-11 items-center gap-2.5 font-bold text-ink">
        <span
          aria-hidden="true"
          className="grid size-7 shrink-0 place-items-center rounded-md bg-accent text-on-accent"
        >
          {Array.from(brand.name)[0]?.toUpperCase()}
        </span>
        {brand.name}
      </Link>
      <AccountMenu />
    </header>
  );
}
