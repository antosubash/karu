import { Head, useForm } from "@inertiajs/react";
import { InstallApp } from "../components/InstallApp";
import { useI18n } from "../hooks/useI18n";

type WelcomeProps = {
  app_name: string;
  app_env: string;
  version: string;
};

export default function Welcome({ app_name, app_env, version }: WelcomeProps) {
  const { _ } = useI18n();
  const form = useForm({ name: "" });
  return (
    <>
      <Head title={app_name} />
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
      </header>
      <main className="mx-auto max-w-3xl px-4 py-10 sm:px-6 sm:py-16">
        <h1 className="text-3xl font-bold tracking-tight wrap-anywhere text-ink sm:text-4xl">
          {_("Welcome to {name}", { name: app_name })}
        </h1>
        <p className="mt-3 text-lg text-ink-muted">
          {_(
            "Your new Karu application is ready with Inertia v3, React, TypeScript, Tailwind CSS, and Vite.",
          )}
        </p>
        <form
          className="mt-8 rounded-xl border border-border bg-surface p-5 sm:p-7"
          onSubmit={(event) => {
            event.preventDefault();
            form.post("/greetings", { onSuccess: () => form.reset() });
          }}
        >
          <label htmlFor="name" className="block font-medium text-ink">
            {_("Your name")}
          </label>
          <input
            id="name"
            name="name"
            autoComplete="name"
            value={form.data.name}
            onChange={(event) => form.setData("name", event.target.value)}
            aria-invalid={form.errors.name ? true : undefined}
            aria-describedby={form.errors.name ? "name-error" : undefined}
            className="mt-1.5 block min-h-11 w-full rounded-lg border border-field-border bg-surface px-3 text-base text-ink aria-invalid:border-danger"
          />
          {form.errors.name ? (
            <p id="name-error" role="alert" className="mt-1.5 text-sm font-medium text-danger">
              {form.errors.name.join(" ")}
            </p>
          ) : null}
          <button
            type="submit"
            disabled={form.processing}
            className="mt-5 inline-flex min-h-11 items-center justify-center rounded-lg bg-accent px-5 py-2 font-semibold text-on-accent hover:bg-accent-hover disabled:opacity-60"
          >
            {_("Say hello")}
          </button>
        </form>
        <p className="mt-8 text-sm text-ink-muted">
          Karu v{version} · {app_env}
        </p>
        <InstallApp />
      </main>
    </>
  );
}
