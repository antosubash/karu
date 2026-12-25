import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const form = useForm({});

  return (
    <AuthPage
      title={_("Check your mail")}
      links={
        <Link href="/logout" method="delete" as="button" className="cursor-pointer text-accent">
          {_("Log out")}
        </Link>
      }
    >
      <p className="mt-3 text-ink-muted">
        {_("Open the link we sent you to verify your address.")}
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
