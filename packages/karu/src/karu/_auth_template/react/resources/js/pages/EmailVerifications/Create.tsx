import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { useI18n } from "../../hooks/useI18n";

export default function Create({ email }: { email: string }) {
  const { _ } = useI18n();
  const form = useForm({});

  return (
    <AuthPage
      title={_("Check your mail")}
      links={
        <Link href="/logout" method="delete" as="button" className="inline-flex min-h-11 cursor-pointer items-center text-accent underline">
          {_("Log out")}
        </Link>
      }
    >
      <p className="m-0 wrap-anywhere text-ink-muted">
        {_("We sent a link to {email}. Open it to verify your address.", { email })}
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/verify-email");
        }}
      >
        <button disabled={form.processing}>{_("Send it again")}</button>
      </form>
    </AuthPage>
  );
}
