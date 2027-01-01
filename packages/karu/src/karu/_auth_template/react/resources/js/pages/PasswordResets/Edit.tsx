import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { TextField } from "../../components/TextField";
import { useI18n } from "../../hooks/useI18n";

type Props = { token: string; email: string };

export default function Edit({ token, email }: Props) {
  const { _ } = useI18n();
  const form = useForm({ token, email, password: "", password_confirmation: "" });

  return (
    <AuthPage
      title={_("Choose a new password")}
      links={<Link href="/forgot-password">{_("Send me a new link")}</Link>}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/reset-password", {
            onError: () => form.reset("password", "password_confirmation"),
          });
        }}
      >
        <TextField
          name="email"
          label={_("Email")}
          type="email"
          autoComplete="username"
          readOnly
          value={form.data.email}
          errors={form.errors.email}
        />
        <TextField
          name="password"
          label={_("Password")}
          hint={_("At least 8 characters. A short sentence works well.")}
          type="password"
          autoComplete="new-password"
          value={form.data.password}
          onChange={(event) => form.setData("password", event.target.value)}
          errors={form.errors.password}
        />
        <TextField
          name="password_confirmation"
          label={_("Password again")}
          type="password"
          autoComplete="new-password"
          value={form.data.password_confirmation}
          onChange={(event) => form.setData("password_confirmation", event.target.value)}
          errors={form.errors.password_confirmation}
        />
        <button disabled={form.processing}>{_("Change password")}</button>
      </form>
    </AuthPage>
  );
}
