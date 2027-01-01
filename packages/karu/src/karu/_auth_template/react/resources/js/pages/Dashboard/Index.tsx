import { usePage } from "@inertiajs/react";
import { AppShell } from "../../components/AppShell";
import { InstallApp } from "../../components/InstallApp";
import { useI18n } from "../../hooks/useI18n";

type SharedProps = { auth: { user: { name: string; email: string } | null } };

const CARD = "min-w-0 rounded-2xl border border-border bg-surface p-5 sm:p-6";

export default function Index() {
  const { _ } = useI18n();
  const { auth } = usePage<SharedProps>().props;

  return (
    <AppShell title={_("Home")}>
      <div className="relative flex min-h-42 items-end overflow-hidden rounded-3xl bg-accent-deep p-5 text-on-accent-deep sm:min-h-45 sm:p-7">
        <div
          aria-hidden="true"
          className="kolam absolute -end-14 -top-4 w-[min(12.5rem,44vw)] sm:end-4 sm:top-1/2 sm:w-64 sm:-translate-y-1/2 lg:end-8 lg:w-80"
        />
        <div className="relative max-w-[60%]">
          <h1 className="text-[1.75rem] leading-tight font-bold tracking-tight wrap-anywhere sm:text-3xl lg:text-4xl">
            {_("Hello, {name}", { name: auth.user?.name ?? "" })}
          </h1>
          <p className="mt-1 wrap-anywhere">{auth.user?.email}</p>
        </div>
      </div>
      <div className="mt-4 grid grid-cols-1 items-start gap-4 sm:mt-5 sm:gap-5 lg:grid-cols-2">
        {/* Your cards go here. */}
        <section className={CARD}>
          <h2 className="text-lg font-semibold text-ink">{_("Make it yours")}</h2>
          <p className="mt-1 text-ink-muted">
            {_("This page is yours to replace. The links of the navigation are in components/AppShell.tsx.")}
          </p>
          <code className="mt-3 inline-block rounded-lg bg-surface-subtle px-3 py-2 text-sm wrap-anywhere text-ink">
            resources/js/pages/Dashboard/Index.tsx
          </code>
        </section>
      </div>
      <InstallApp />
    </AppShell>
  );
}
