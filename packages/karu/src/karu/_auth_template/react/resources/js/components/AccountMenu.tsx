import { Link, usePage } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";
import { LogoutButton } from "./LogoutButton";

const LINK = "inline-flex min-h-11 min-w-11 items-center font-medium hover:underline";
const BUTTON = `${LINK} rounded-lg border border-current px-3.5`;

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
          <LogoutButton className={`${LINK} cursor-pointer`} />
        </>
      ) : (
        <>
          <Link href="/login" className={LINK}>
            {_("Log in")}
          </Link>
          <Link href="/register" className={BUTTON}>
            {_("Sign up")}
          </Link>
        </>
      )}
    </nav>
  );
}
