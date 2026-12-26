import type { ReactNode } from "react";
import { Head, Link, usePage } from "@inertiajs/react";

type AuthPageProps = {
  title: string;
  /** Links to the other pages, below the card. */
  links?: ReactNode;
  children: ReactNode;
};

/** The frame of the login pages: the app's name, a message if there is one, and a card. */
export function AuthPage({ title, links, children }: AuthPageProps) {
  const { props } = usePage<{ brand: { name: string } }>();

  return (
    <>
      <Head title={title} />
      <main className="mx-auto max-w-md px-4 pt-[max(2.5rem,env(safe-area-inset-top))] pb-10 sm:pt-[max(4rem,env(safe-area-inset-top))] sm:pb-16">
        <Link href="/" className="inline-flex min-h-11 min-w-11 items-center font-bold text-ink">
          {props.brand.name}
        </Link>
        <div className="mt-3 rounded-xl border border-border bg-surface p-6 sm:p-8">
          <h1 className="text-2xl font-bold tracking-tight text-ink">{title}</h1>
          {children}
        </div>
        {links && <nav className="mt-4 flex flex-wrap gap-x-6 [&>a]:min-h-11">{links}</nav>}
      </main>
    </>
  );
}
