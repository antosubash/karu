import { Head, Link } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

type ErrorProps = {
  status: number;
  message: string;
};

export default function ErrorPage({ status, message }: ErrorProps) {
  const { _ } = useI18n();
  return (
    <>
      <Head title={_("{status} — Error", { status })} />
      <main className="mx-auto flex min-h-screen max-w-xl flex-col items-center justify-center px-6 py-16 text-center">
        <div className="w-full rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 p-10 shadow-2xl">
          <p className="text-sm font-semibold tracking-widest text-emerald-700 dark:text-emerald-400">
            HTTP {status}
          </p>
          <h1 className="mt-3 text-3xl font-semibold tracking-tight text-slate-900 dark:text-white">
            {_("Something went wrong")}
          </h1>
          <p className="mt-3 text-sm leading-relaxed text-slate-600 dark:text-slate-400">
            {message || _("The requested page could not be rendered.")}
          </p>
          <div className="mt-8">
            <Link
              href="/"
              className="inline-flex items-center rounded-xl bg-emerald-500 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400"
            >
              {_("Back home")}
            </Link>
          </div>
        </div>
      </main>
    </>
  );
}
