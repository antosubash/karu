import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { TextField } from "../../components/TextField";
import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const form = useForm({ name: "", email: "", password: "", password_confirmation: "" });

  return (
    <AuthPage title={_("Sign up")} links={<Link href="/login">{_("Log in instead")}</Link>}>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/register", {
            onError: () => form.reset("password", "password_confirmation"),
          });
        }}
      >
        <TextField
          label={_("Name")}
          autoComplete="name"
          value={form.data.name}
          onChange={(event) => form.setData("name", event.target.value)}
          errors={form.errors.name}
        />
        <TextField
          label={_("Email")}
          type="email"
          autoComplete="username"
          value={form.data.email}
          onChange={(event) => form.setData("email", event.target.value)}
          errors={form.errors.email}
        />
        <TextField
          label={_("Password")}
          type="password"
          autoComplete="new-password"
          value={form.data.password}
          onChange={(event) => form.setData("password", event.target.value)}
          errors={form.errors.password}
        />
        <TextField
          label={_("Password again")}
          type="password"
          autoComplete="new-password"
          value={form.data.password_confirmation}
          onChange={(event) => form.setData("password_confirmation", event.target.value)}
          errors={form.errors.password_confirmation}
        />
        <button disabled={form.processing}>{_("Sign up")}</button>
      </form>
    </AuthPage>
  );
}
