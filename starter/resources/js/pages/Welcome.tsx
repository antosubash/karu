import { Head, Link } from "@inertiajs/react";
import { InstallApp } from "../components/InstallApp";
import LanguageSwitcher from "../components/LanguageSwitcher";
import { useI18n } from "../hooks/useI18n";

type WelcomeProps = {
  app_name: string;
  app_env: string;
  version: string;
};

export default function Welcome({ app_name, app_env, version }: WelcomeProps) {
  const { _ } = useI18n();
  const links = [
    {
      href: "/notes",
      title: _("Notes"),
      text: _("Create and browse notes via Inertia forms, CSRF protection, and flash messages."),
    },
    {
      href: "/chat",
      title: _("Chat"),
      text: _("Talk to an AI agent, with streamed answers and saved conversations."),
    },
  ];
  return (
    <>
      <Head title={`${app_name} — Karu`} />
      <header className="flex min-h-15 flex-wrap items-center justify-between gap-3 border-b border-border bg-surface pt-[max(0.5rem,env(safe-area-inset-top))] pb-2 pl-[max(1rem,env(safe-area-inset-left))] pr-[max(1rem,env(safe-area-inset-right))] sm:pl-[max(1.5rem,env(safe-area-inset-left))] sm:pr-[max(1.5rem,env(safe-area-inset-right))]">
        <span className="flex items-center gap-2.5 font-bold text-ink">
          <span
            aria-hidden="true"
            className="grid size-7 place-items-center rounded-md bg-accent text-on-accent"
          >
            {Array.from(app_name)[0]?.toUpperCase()}
          </span>
          {app_name}
        </span>
        <LanguageSwitcher />
      </header>
      <main className="mx-auto max-w-3xl px-4 py-10 sm:px-6 sm:py-16">
        <h1 className="text-3xl font-bold tracking-tight text-ink sm:text-4xl">Karu — கரு</h1>
        <p className="mt-3 text-lg text-ink-muted">
          {_(
            "An async-first, batteries-included Python web framework powered by Inertia v3, React, TypeScript, Tailwind CSS, and Vite.",
          )}
        </p>
        <ul className="mt-8 grid gap-4 sm:grid-cols-2">
          {links.map(({ href, title, text }) => (
            <li key={href}>
              <Link
                href={href}
                className="block h-full rounded-xl border border-border bg-surface p-5 transition hover:border-accent"
              >
                <span className="font-semibold text-accent">{title}</span>
                <span className="mt-1 block text-sm text-ink-muted">{text}</span>
              </Link>
            </li>
          ))}
        </ul>
        <p className="mt-8 text-sm text-ink-muted">
          Karu v{version} · {app_env}
        </p>
        <InstallApp />
      </main>
    </>
  );
}
