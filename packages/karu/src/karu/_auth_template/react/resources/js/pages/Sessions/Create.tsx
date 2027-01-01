import { Link, useForm, usePage } from "@inertiajs/react";
import { AuthPage } from "../../components/AuthPage";
import { TextField } from "../../components/TextField";
import { useI18n } from "../../hooks/useI18n";

export default function Create({ email }: { email: string }) {
  const { _ } = useI18n();
  const { brand } = usePage<{ brand: { name: string } }>().props;
  const form = useForm({ email, password: "", remember: false });

  return (
    <AuthPage
      title={_("Log in")}
      heading={_("Welcome back")}
      intro={_("Log in to {name}.", { name: brand.name })}
      links={
        <>
          {_("New here?")}
          <Link href="/register">{_("Create an account")}</Link>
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
        <div className="mt-1 flex flex-wrap items-center justify-between gap-x-4 [&>*]:mt-0">
          <label>
            <input
              type="checkbox"
              name="remember"
              checked={form.data.remember}
              onChange={(event) => form.setData("remember", event.target.checked)}
            />
            {_("Remember me")}
          </label>
          <Link
            href="/forgot-password"
            className="inline-flex min-h-11 items-center text-accent underline underline-offset-4"
          >
            {_("Forgot your password?")}
          </Link>
        </div>
        <button disabled={form.processing}>{_("Log in")}</button>
      </form>
    </AuthPage>
  );
}
