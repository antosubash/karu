import { Head, Link } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type ErrorProps = {
  status: number;
  message: string;
  retry_url?: string;
};

export default function ErrorPage({ status, message, retry_url }: ErrorProps) {
  const { _ } = useI18n();
  const heading = message || _("The requested page could not be rendered.");
  return (
    <>
      <Head title={`${status} — ${heading}`} />
      {/* Looks like the page Karu shows when a request never reaches this component. */}
      <main className="mx-auto flex min-h-dvh max-w-xl flex-col items-center justify-center px-5 py-12 text-center">
        <p className="mb-2 font-semibold text-accent">{status}</p>
        <h1 className="text-2xl leading-snug font-bold wrap-anywhere text-ink">{heading}</h1>
        <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
          {/* A full page load, which brings a new CSRF token. */}
          {retry_url ? (
            <a
              href={retry_url}
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-accent bg-accent px-5 py-2 font-semibold text-on-accent hover:bg-accent-hover"
            >
              {_("Try again")}
            </a>
          ) : null}
          <Link
            href="/"
            className={
              retry_url
                ? "inline-flex min-h-11 items-center justify-center rounded-lg border border-field-border bg-surface px-5 py-2 font-semibold text-ink hover:bg-surface-subtle"
                : "inline-flex min-h-11 items-center justify-center rounded-lg border border-accent bg-accent px-5 py-2 font-semibold text-on-accent hover:bg-accent-hover"
            }
          >
            {_("Back home")}
          </Link>
        </div>
      </main>
    </>
  );
}
