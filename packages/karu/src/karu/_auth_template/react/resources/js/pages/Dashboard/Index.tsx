import { Head, usePage } from "@inertiajs/react";
import { AppHeader } from "../../components/AppHeader";
import { useI18n } from "../../hooks/useI18n";

type SharedProps = { auth: { user: { name: string } | null } };

export default function Index() {
  const { _ } = useI18n();
  const { auth } = usePage<SharedProps>().props;

  return (
    <>
      <Head title={_("Dashboard")} />
      <AppHeader />
      <main className="mx-auto max-w-3xl px-4 py-10 sm:px-6">
        <h1 className="text-3xl font-bold tracking-tight text-ink">{_("Dashboard")}</h1>
        <p className="mt-3 text-ink-muted">
          {_("You are logged in as {name}.", { name: auth.user?.name ?? "" })}
        </p>
      </main>
    </>
  );
}
