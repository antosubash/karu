import { Head, Link } from "@inertiajs/react";
import LanguageSwitcher from "../components/LanguageSwitcher";
import { useI18n } from "../hooks/useI18n";

type WelcomeProps = {
  app_name: string;
  app_env: string;
  version: string;
};

export default function Welcome({ app_name, app_env, version }: WelcomeProps) {
  const { _ } = useI18n();
  return (
    <>
      <Head title={`${app_name} — Karu`} />
      <main className="mx-auto flex min-h-dvh max-w-4xl flex-col justify-center px-4 py-8 sm:px-6 sm:py-16">
        <div className="rounded-3xl border border-border bg-surface p-6 shadow-sm sm:p-12">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span className="inline-flex items-center gap-2 rounded-full border border-accent/30 bg-accent/10 px-3 py-1 text-xs font-medium tracking-wide text-accent">
              <span className="h-2 w-2 rounded-full bg-accent" />
              Karu v{version}
            </span>
            <div className="flex items-center gap-2">
              <LanguageSwitcher />
              <span className="rounded-full border border-border bg-surface-subtle px-3 py-1 text-xs font-medium text-ink-muted">
                env: {app_env}
              </span>
            </div>
          </div>

          <h1 className="mt-6 text-3xl font-semibold tracking-tight text-ink sm:mt-8 sm:text-5xl">
            Karu <span className="text-accent">— கரு</span>
          </h1>
          <p className="mt-3 text-lg font-medium text-ink">{app_name}</p>
          <p className="mt-3 max-w-2xl text-base leading-relaxed text-ink-muted">
            {_(
              "An async-first, batteries-included Python web framework powered by Inertia v3, React, TypeScript, Tailwind CSS, and Vite.",
            )}
          </p>

          <div className="mt-8 grid gap-3 sm:mt-10 sm:grid-cols-2 sm:gap-4">
            <Link
              href="/notes"
              className="group flex min-h-11 flex-col justify-center rounded-2xl border border-accent/35 bg-accent/10 p-5 transition hover:border-accent hover:bg-accent/15"
            >
              <div className="text-sm font-semibold text-accent">
                {_("Notes")}{" "}
                <span aria-hidden="true" className="inline-block rtl:rotate-180">→</span>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                {_(
                  "Create and browse notes via Inertia forms, CSRF protection, and flash messages.",
                )}
              </p>
            </Link>

            <Link
              href="/chat"
              className="group flex min-h-11 flex-col justify-center rounded-2xl border border-accent/35 bg-accent/10 p-5 transition hover:border-accent hover:bg-accent/15"
            >
              <div className="text-sm font-semibold text-accent">
                {_("Chat")}{" "}
                <span aria-hidden="true" className="inline-block rtl:rotate-180">→</span>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                {_("Talk to an AI agent, with streamed answers and saved conversations.")}
              </p>
            </Link>

            <a
              href="/api/ping"
              className="group flex min-h-11 flex-col justify-center rounded-2xl border border-border bg-surface-subtle p-5 transition hover:border-accent/50"
            >
              <div className="text-sm font-semibold text-ink group-hover:text-accent">
                {_("API Ping")}
              </div>
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                {_("Inspect the JSON health endpoint at")}{" "}
                <code dir="ltr" className="font-mono text-ink">/api/ping</code>.
              </p>
            </a>

            <a
              href="/up"
              className="group flex min-h-11 flex-col justify-center rounded-2xl border border-border bg-surface-subtle p-5 transition hover:border-accent/50"
            >
              <div className="text-sm font-semibold text-ink group-hover:text-accent">
                {_("Health Check")}
              </div>
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                {_("Bare readiness probe served directly by the kernel at")}{" "}
                <code dir="ltr" className="font-mono text-ink">/up</code>.
              </p>
            </a>
          </div>
        </div>
      </main>
    </>
  );
}
