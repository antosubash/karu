import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { TextField } from "../../components/TextField";
import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const form = useForm({ email: "" });

  return (
    <AuthPage
      title={_("Forgot your password?")}
      intro={_("Tell us your address, and we send you a link to choose a new one.")}
      links={<Link href="/login">{_("Back to the login")}</Link>}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/forgot-password");
        }}
      >
        <TextField
          name="email"
          label={_("Email")}
          type="email"
          autoComplete="username"
          value={form.data.email}
          onChange={(event) => form.setData("email", event.target.value)}
          errors={form.errors.email}
        />
        <button disabled={form.processing}>{_("Send me a link")}</button>
      </form>
    </AuthPage>
  );
}
