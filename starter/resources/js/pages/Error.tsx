import { Head, Link, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type ErrorProps = {
  status: number;
  message: string;
  retry_url?: string;
};

const button = "inline-flex min-h-12 items-center justify-center rounded-xl border px-5 py-2 font-semibold";
const main = `${button} border-accent bg-accent text-on-accent hover:bg-accent-hover`;
const other = `${button} border-field-border bg-surface text-ink hover:bg-surface-subtle`;

/** Looks like the page Karu shows when a request never reaches this component. */
export default function ErrorPage({ status, message, retry_url }: ErrorProps) {
  const { _ } = useI18n();
  const { brand } = usePage<{ brand?: { name: string } }>().props;
  const heading = message || _("The requested page could not be rendered.");
  return (
    <div className="flex min-h-dvh flex-col sm:grid sm:grid-cols-[42fr_58fr]">
      <Head title={`${status} — ${heading}`} />
      <header className="flex h-[clamp(7rem,30svh,15rem)] flex-col items-center gap-3 overflow-hidden bg-accent-deep pt-[max(1rem,env(safe-area-inset-top))] ps-[max(1.25rem,var(--safe-start))] pe-5 text-on-accent-deep sm:h-0 sm:min-h-full sm:pt-[max(1.75rem,env(safe-area-inset-top))]">
        <strong className="self-start text-lg wrap-anywhere">{brand?.name}</strong>
        <div aria-hidden="true" className="kolam w-88 flex-none sm:my-auto lg:w-112" />
      </header>
      <main className="relative -mt-7 flex flex-1 flex-col rounded-t-[1.75rem] bg-bg pt-7 ps-[max(1rem,var(--safe-start))] pe-[max(1rem,var(--safe-end))] pb-8 sm:mt-0 sm:justify-center sm:rounded-none">
        <div className="mx-auto w-full max-w-100">
          <h1 className="text-[1.75rem] leading-tight font-bold tracking-tight wrap-anywhere text-ink">
            {heading}
          </h1>
          <div className="mt-6 grid gap-3">
            {/* A full page load, which brings a new CSRF token. */}
            {retry_url ? (
              <a href={retry_url} className={main}>
                {_("Try again")}
              </a>
            ) : null}
            <Link href="/" className={retry_url ? other : main}>
              {_("Back home")}
            </Link>
          </div>
          <p className="mt-7 text-center text-ink-muted sm:text-start">
            {_("Error {status}", { status })}
          </p>
        </div>
      </main>
    </div>
  );
}
