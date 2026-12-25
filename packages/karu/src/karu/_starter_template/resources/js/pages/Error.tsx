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
      <main className="mx-auto flex min-h-screen max-w-xl flex-col items-center justify-center px-6 text-center">
        <p className="text-sm font-semibold tracking-widest">HTTP {status}</p>
        <h1 className="mt-3 text-3xl font-semibold">{_("Something went wrong")}</h1>
        <p className="mt-3 text-sm">{message || _("The requested page could not be rendered.")}</p>
        <Link href="/" className="mt-8 underline">
          {_("Back home")}
        </Link>
      </main>
    </>
  );
}
