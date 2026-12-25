import { Head, Link, usePage } from "@inertiajs/react";
import { AccountMenu } from "../../components/AccountMenu";
import { useI18n } from "../../hooks/useI18n";

type SharedProps = { auth: { user: { name: string } | null }; brand: { name: string } };

export default function Index() {
  const { _ } = useI18n();
  const { auth, brand } = usePage<SharedProps>().props;

  return (
    <>
      <Head title={_("Dashboard")} />
      <header className="flex min-h-15 flex-wrap items-center justify-between gap-x-5 border-b border-border bg-surface px-4 py-2 sm:px-6">
        <Link href="/" className="inline-flex min-h-11 items-center font-bold text-ink">
          {brand.name}
        </Link>
        <AccountMenu />
      </header>
      <main className="mx-auto max-w-3xl px-4 py-10 sm:px-6">
        <h1 className="text-3xl font-bold tracking-tight text-ink">{_("Dashboard")}</h1>
        <p className="mt-3 text-ink-muted">
          {_("You are logged in as {name}.", { name: auth.user?.name ?? "" })}
        </p>
      </main>
    </>
  );
}
