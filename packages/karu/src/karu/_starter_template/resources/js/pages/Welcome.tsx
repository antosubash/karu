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
      <main className="mx-auto flex min-h-dvh max-w-3xl flex-col justify-center px-4 py-8 sm:px-6 sm:py-16">
        <div className="rounded-3xl border border-border bg-surface p-6 shadow-sm sm:p-12">
          <span className="inline-flex items-center gap-2 rounded-full border border-accent/30 bg-accent/10 px-3 py-1 text-xs font-medium text-accent">
            Karu v{version} · {app_env}
          </span>
          <h1 className="mt-6 text-3xl font-semibold tracking-tight text-ink sm:text-4xl">
            Karu <span className="text-accent">— கரு</span>
          </h1>
          <p className="mt-3 text-lg font-medium text-ink">{app_name}</p>
          <p className="mt-3 text-base leading-relaxed text-ink-muted sm:text-sm">
            {_(
              "Your new Karu application is ready with Inertia v3, React, TypeScript, Tailwind CSS, and Vite.",
            )}
          </p>
        </div>
      </main>
    </>
  );
}
