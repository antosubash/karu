import { Link, useForm } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { TextField } from "../../components/TextField";
import { useI18n } from "../../hooks/useI18n";

export default function Create({ email }: { email: string }) {
  const { _ } = useI18n();
  const form = useForm({ email, password: "", remember: false });

  return (
    <AuthPage
      title={_("Log in")}
      links={
        <>
          <Link href="/forgot-password">{_("Forgot your password?")}</Link>
          <Link href="/register">{_("Sign up")}</Link>
        </>
      }
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/login", { onError: () => form.reset("password") });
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
        <TextField
          name="password"
          label={_("Password")}
          type="password"
          autoComplete="current-password"
          value={form.data.password}
          onChange={(event) => form.setData("password", event.target.value)}
          errors={form.errors.password}
        />
        <label>
          <input
            type="checkbox"
            name="remember"
            checked={form.data.remember}
            onChange={(event) => form.setData("remember", event.target.checked)}
          />
          {_("Remember me")}
        </label>
        <button disabled={form.processing}>{_("Log in")}</button>
      </form>
    </AuthPage>
  );
}
