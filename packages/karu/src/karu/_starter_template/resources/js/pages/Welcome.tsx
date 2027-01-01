import { Head, useForm } from "@inertiajs/react";
import { BrandLogo } from "../components/BrandLogo";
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
  const steps = [
    {
      title: _("Change this page"),
      text: _("Save the file and the browser follows."),
      code: "resources/js/pages/Welcome.tsx",
    },
    {
      title: _("Add your first model"),
      text: _("With a migration, ready to run."),
      code: "uv run python main.py make:model -m Post",
    },
    {
      title: _("Run the tests"),
      text: _("They already pass. Keep it that way."),
      code: "uv run pytest",
    },
  ];
  return (
    <>
      <Head title={app_name} />
      <header className="relative flex min-h-[min(36rem,75svh)] flex-col overflow-hidden bg-accent-deep pt-[max(0.75rem,env(safe-area-inset-top))] ps-[max(1.25rem,var(--safe-start))] pe-[max(1.25rem,var(--safe-end))] pb-8 text-on-accent-deep [--karu-focus:var(--karu-on-accent-deep)] sm:min-h-120 sm:ps-[max(2rem,var(--safe-start))] sm:pe-[max(2rem,var(--safe-end))] sm:pb-10 lg:min-h-130 lg:ps-14 lg:pe-14 lg:pb-14">
        <div
          aria-hidden="true"
          className="kolam absolute -end-11 top-16 w-[min(19rem,36svh)] sm:-end-24 sm:top-20 sm:w-112 lg:end-12 lg:w-140"
        />
        <div className="relative flex flex-wrap items-center justify-between gap-x-5 gap-y-1">
          <span className="flex min-h-11 items-center gap-2.5 font-bold">
            <BrandLogo onDeep />
          </span>
        </div>
        <div className="relative mt-auto max-w-xl pt-40 sm:max-w-md lg:max-w-xl">
          <h1 className="text-4xl leading-[1.05] font-bold tracking-tight text-balance wrap-anywhere sm:text-5xl lg:text-6xl">
            {_("{name} is up and running.", { name: app_name })}
          </h1>
          <p className="mt-3.5 text-lg">
            {_("This page is yours to replace. Here is where to begin.")}
          </p>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-8 sm:ps-[max(2rem,var(--safe-start))] sm:pe-[max(2rem,var(--safe-end))] lg:ps-14 lg:pe-14 lg:py-11">
        <div className="grid grid-cols-1 gap-8 lg:grid-cols-[1.55fr_1fr] lg:gap-12">
          <section>
            <h2 className="text-lg font-semibold text-ink">{_("Make it yours")}</h2>
            <ol className="mt-4 border-t border-border">
              {steps.map(({ title, text, code }) => (
                <li
                  key={code}
                  className="grid grid-cols-1 items-center gap-x-6 gap-y-2.5 border-b border-border py-4.5 sm:grid-cols-[1fr_1.15fr]"
                >
                  <div>
                    <h3 className="font-semibold text-ink">{title}</h3>
                    <p className="text-ink-muted">{text}</p>
                  </div>
                  <code className="justify-self-start rounded-lg bg-surface-subtle px-3 py-2 text-sm wrap-anywhere text-ink">
                    {code}
                  </code>
                </li>
              ))}
            </ol>
          </section>
          <form
            className="self-start rounded-2xl border border-border bg-surface p-5 sm:p-6"
            onSubmit={(event) => {
              event.preventDefault();
              form.post("/greetings", { onSuccess: () => form.reset() });
            }}
          >
            <h2 className="text-lg font-semibold text-ink">{_("Try a form")}</h2>
            <p className="mt-1 mb-4 text-ink-muted">
              {_("It posts to your server and comes back without a page load.")}
            </p>
            <label htmlFor="name" className="block font-medium text-ink">
              {_("Your name")}
            </label>
            <div className="mt-1.5 flex flex-wrap gap-2.5">
              <input
                id="name"
                name="name"
                autoComplete="name"
                value={form.data.name}
                onChange={(event) => form.setData("name", event.target.value)}
                aria-invalid={form.errors.name ? true : undefined}
                aria-describedby={form.errors.name ? "name-error" : undefined}
                className="min-h-12 min-w-0 flex-[1_1_11rem] rounded-lg border border-field-border bg-surface px-3 text-base text-ink aria-invalid:border-danger"
              />
              <button
                type="submit"
                disabled={form.processing}
                className="inline-flex min-h-12 grow items-center justify-center rounded-lg bg-accent px-5 py-2 font-semibold text-on-accent hover:bg-accent-hover disabled:opacity-60 sm:grow-0"
              >
                {_("Say hello")}
              </button>
            </div>
            {form.errors.name ? (
              <p id="name-error" role="alert">
                {form.errors.name.join(" ")}
              </p>
            ) : null}
          </form>
        </div>
        <p className="mt-8 text-sm text-ink-muted">
          Karu v{version} · {app_env}
        </p>
        <InstallApp />
      </main>
    </>
  );
}
