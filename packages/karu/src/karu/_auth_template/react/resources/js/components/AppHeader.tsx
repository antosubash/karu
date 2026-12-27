import { Link, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";
import { focusOn } from "../lib/focus";
import { AccountMenu } from "./AccountMenu";

/** The bar on top of the login pages and the pages for users. */
export function AppHeader() {
  const { brand } = usePage<{ brand: { name: string } }>().props;
  const { _ } = useI18n();

  return (
    <header className="flex min-h-15 flex-wrap items-center justify-between gap-x-5 border-b border-border bg-surface pt-[max(0.5rem,env(safe-area-inset-top))] pb-2 pl-[max(1rem,env(safe-area-inset-left))] pr-[max(1rem,env(safe-area-inset-right))] sm:pl-[max(1.5rem,env(safe-area-inset-left))] sm:pr-[max(1.5rem,env(safe-area-inset-right))]">
      <button
        type="button"
        onClick={() => {
          const main = document.querySelector("main");
          if (main) focusOn(main);
        }}
        className="sr-only focus:not-sr-only focus:w-full focus:py-2 focus:text-start focus:font-medium focus:text-accent"
      >
        {_("Skip to the content")}
      </button>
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
