import { Head, Link } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type ErrorProps = {
  status: number;
  message: string;
  retry_url?: string;
};

export default function ErrorPage({ status, message, retry_url }: ErrorProps) {
  const { _ } = useI18n();
  return (
    <>
      <Head title={_("{status} — Error", { status })} />
      <main className="mx-auto flex min-h-dvh max-w-xl flex-col items-center justify-center px-4 py-12 text-center sm:px-6">
        <div className="w-full rounded-xl border border-border bg-surface p-8 shadow-sm sm:p-10">
          <p className="text-sm font-semibold tracking-widest text-accent">
            HTTP {status}
          </p>
          <h1 className="mt-3 text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
            {_("Something went wrong")}
          </h1>
          <p className="mt-3 text-sm leading-relaxed text-ink-muted">
            {message || _("The requested page could not be rendered.")}
          </p>
          <div className="mt-8 flex flex-wrap items-center justify-center gap-4">
            {/* A full page load, which brings a new CSRF token. */}
            {retry_url ? (
              <a
                href={retry_url}
                className="inline-flex min-h-11 items-center justify-center rounded-xl px-5 py-2.5 text-sm font-semibold text-accent underline"
              >
                {_("Try again")}
              </a>
            ) : null}
            <Link
              href="/"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-accent px-5 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent-hover"
            >
              {_("Back home")}
            </Link>
          </div>
        </div>
      </main>
    </>
  );
}
