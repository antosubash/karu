import { router } from "@inertiajs/react";
import { useI18n } from "../hooks/useI18n";

/** "Log out", which asks first if a form still waits on this device to be sent. */
export function LogoutButton({ className }: { className: string }) {
  const { _ } = useI18n();

  async function logOut() {
    // Logging out deletes the forms that wait. `confirmLogout` resolves to whether to go on.
    if ((await window.karuPwa?.confirmLogout?.()) ?? true) router.delete("/logout");
  }

  return (
    <button type="button" className={className} onClick={() => void logOut()}>
      {_("Log out")}
    </button>
  );
}
