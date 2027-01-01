import { useI18n } from "../hooks/useI18n";
import { focusOn } from "../lib/focus";

/** "Skip to the content", which only shows to someone who uses the keyboard. */
export function SkipLink() {
  const { _ } = useI18n();

  return (
    <button
      type="button"
      onClick={() => {
        const main = document.querySelector("main");
        if (main) focusOn(main);
      }}
      className="sr-only focus:not-sr-only focus:block focus:w-full focus:py-2 focus:text-start focus:font-medium"
    >
      {_("Skip to the content")}
    </button>
  );
}
