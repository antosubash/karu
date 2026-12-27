import { useI18n } from "../hooks/useI18n";

/** Says above a form of `useKeptForm` that its text is from before the login. */
export function KeptNotice({ show }: { show: boolean }) {
  const { _ } = useI18n();
  return show ? (
    <p role="status" className="rounded-lg border border-border bg-surface-subtle px-4 py-3 text-ink">
      {_("We kept what you typed. Check it and send it again.")}
    </p>
  ) : null;
}
