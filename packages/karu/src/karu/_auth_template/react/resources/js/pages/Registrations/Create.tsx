import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { TextField } from "../../components/TextField";
import { useI18n } from "../../hooks/useI18n";

export default function Create({ email }: { email: string }) {
  const { _ } = useI18n();
  const form = useForm({ name: "", email, password: "", password_confirmation: "" });

  return (
    <AuthPage
      title={_("Sign up")}
      heading={_("Create your account")}
      intro={_("It takes a minute. We send one email to confirm the address.")}
      links={
        <>
          {_("Have an account?")}
          <Link href="/login">{_("Log in")}</Link>
        </>
      }
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/register", {
            onError: () => form.reset("password", "password_confirmation"),
          });
        }}
      >
        <TextField
          name="name"
          label={_("Name")}
          autoComplete="name"
          value={form.data.name}
          onChange={(event) => form.setData("name", event.target.value)}
          errors={form.errors.name}
        />
        <TextField
          name="email"
          label={_("Email")}
          type="email"
          autoComplete="username"
          value={form.data.email}
          onChange={(event) => form.setData("email", event.target.value)}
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
        <button disabled={form.processing}>{_("Sign up")}</button>
      </form>
    </AuthPage>
  );
}
