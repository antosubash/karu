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
      <main className="mx-auto flex min-h-screen max-w-4xl flex-col justify-center px-6 py-16">
        <div className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-8 shadow-2xl backdrop-blur sm:p-12">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <span className="inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-xs font-medium tracking-wide text-emerald-700 dark:text-emerald-300">
              <span className="h-2 w-2 rounded-full bg-emerald-400" />
              Karu v{version}
            </span>
            <div className="flex items-center gap-2">
              <LanguageSwitcher />
              <span className="rounded-full border border-slate-300 dark:border-slate-700 bg-slate-100 dark:bg-slate-800/80 px-3 py-1 text-xs font-medium text-slate-700 dark:text-slate-300">
                env: {app_env}
              </span>
            </div>
          </div>

          <h1 className="mt-8 text-4xl font-semibold tracking-tight text-slate-900 dark:text-white sm:text-5xl">
            Karu <span className="text-emerald-700 dark:text-emerald-400">— கரு</span>
          </h1>
          <p className="mt-3 text-lg font-medium text-slate-800 dark:text-slate-200">{app_name}</p>
          <p className="mt-4 max-w-2xl text-base leading-relaxed text-slate-600 dark:text-slate-400">
            {_(
              "An async-first, batteries-included Python web framework powered by Inertia v3, React, TypeScript, Tailwind CSS, and Vite.",
            )}
          </p>

          <div className="mt-10 grid gap-4 sm:grid-cols-2">
            <Link
              href="/notes"
              className="group rounded-2xl border border-emerald-500/40 bg-emerald-500/10 p-5 transition hover:border-emerald-400 hover:bg-emerald-500/15"
            >
              <div className="text-sm font-semibold text-emerald-700 dark:text-emerald-300 group-hover:text-emerald-900 dark:group-hover:text-emerald-200">
                {_("Notes")}{" "}
                <span aria-hidden="true" className="inline-block rtl:rotate-180">→</span>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-slate-700 dark:text-slate-300">
                {_(
                  "Create and browse notes via Inertia forms, CSRF protection, and flash messages.",
                )}
              </p>
            </Link>

            <Link
              href="/chat"
              className="group rounded-2xl border border-emerald-500/40 bg-emerald-500/10 p-5 transition hover:border-emerald-400 hover:bg-emerald-500/15"
            >
              <div className="text-sm font-semibold text-emerald-700 dark:text-emerald-300 group-hover:text-emerald-900 dark:group-hover:text-emerald-200">
                {_("Chat")}{" "}
                <span aria-hidden="true" className="inline-block rtl:rotate-180">→</span>
              </div>
              <p className="mt-1 text-xs leading-relaxed text-slate-700 dark:text-slate-300">
                {_("Talk to an AI agent, with streamed answers and saved conversations.")}
              </p>
            </Link>

            <a
              href="/api/ping"
              className="group rounded-2xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 p-5 transition hover:border-slate-400 dark:hover:border-slate-600"
            >
              <div className="text-sm font-semibold text-slate-900 dark:text-white group-hover:text-emerald-700 dark:group-hover:text-emerald-300">
                {_("API Ping")}
              </div>
              <p className="mt-1 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                {_("Inspect the JSON health endpoint at")}{" "}
                <code dir="ltr" className="text-slate-700 dark:text-slate-300">/api/ping</code>.
              </p>
            </a>

            <a
              href="/up"
              className="group rounded-2xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 p-5 transition hover:border-slate-400 dark:hover:border-slate-600"
            >
              <div className="text-sm font-semibold text-slate-900 dark:text-white group-hover:text-emerald-700 dark:group-hover:text-emerald-300">
                {_("Health Check")}
              </div>
              <p className="mt-1 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
                {_("Bare readiness probe served directly by the kernel at")}{" "}
                <code dir="ltr" className="text-slate-700 dark:text-slate-300">/up</code>.
              </p>
            </a>
          </div>
        </div>
      </main>
    </>
  );
}
