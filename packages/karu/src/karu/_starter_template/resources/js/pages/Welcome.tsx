import { Head } from "@inertiajs/react";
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
      <main className="mx-auto flex min-h-screen max-w-3xl flex-col justify-center px-6 py-16">
        <div className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-8 shadow-2xl sm:p-12">
          <span className="inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-700 dark:text-emerald-300">
            Karu v{version} · {app_env}
          </span>
          <h1 className="mt-6 text-4xl font-semibold tracking-tight text-slate-900 dark:text-white">
            Karu <span className="text-emerald-700 dark:text-emerald-400">— கரு</span>
          </h1>
          <p className="mt-3 text-lg font-medium text-slate-800 dark:text-slate-200">{app_name}</p>
          <p className="mt-3 text-sm leading-relaxed text-slate-600 dark:text-slate-400">
            {_(
              "Your new Karu application is ready with Inertia v3, React, TypeScript, Tailwind CSS, and Vite.",
            )}
          </p>
        </div>
      </main>
    </>
  );
}
