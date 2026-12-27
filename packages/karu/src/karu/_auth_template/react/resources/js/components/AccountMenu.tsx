import { Link, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";
import { forgetKeptForms } from "../hooks/useKeptForm";

const LINK = "inline-flex min-h-11 min-w-11 items-center font-medium text-accent hover:underline";

/** "Log in" and "Sign up" for a guest, the dashboard and "Log out" for a user. */
export function AccountMenu() {
  const { _ } = useI18n();
  const { auth } = usePage<{ auth: { user: { name: string } | null } }>().props;

  return (
    <nav aria-label={_("Account")} className="flex flex-wrap items-center gap-x-5 text-sm">
      {auth.user ? (
        <>
          <Link href="/dashboard" className={LINK}>
            {_("Dashboard")}
          </Link>
          <Link
            href="/logout"
            method="delete"
            as="button"
            className={`${LINK} cursor-pointer`}
            onClick={forgetKeptForms}
          >
            {_("Log out")}
          </Link>
        </>
      ) : (
        <>
          <Link href="/login" className={LINK}>
            {_("Log in")}
          </Link>
          <Link href="/register" className={LINK}>
            {_("Sign up")}
          </Link>
        </>
      )}
    </nav>
  );
}
