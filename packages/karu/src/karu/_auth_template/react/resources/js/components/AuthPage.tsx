import type { ReactNode } from "react";
import { Head } from "@inertiajs/react";
import { AppHeader } from "./AppHeader";

type AuthPageProps = {
  title: string;
  /** Links to the other pages, below the card. */
  links?: ReactNode;
  children: ReactNode;
};

/** The frame of the login pages: the header, the title and a card. */
export function AuthPage({ title, links, children }: AuthPageProps) {
  return (
    <>
      <Head title={title} />
      <AppHeader />
      <main className="mx-auto max-w-md px-4 py-8">
        <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-3xl">{title}</h1>
        <div className="mt-2 rounded-xl border border-border bg-surface p-5 sm:p-7 [&>form>label:first-child]:mt-0">{children}</div>
        {links && <nav className="mt-4 flex flex-wrap gap-x-6 [&>a]:min-h-11">{links}</nav>}
      </main>
    </>
  );
}
