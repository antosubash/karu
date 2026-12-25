import { router } from "@inertiajs/react";
import type { Page } from "@inertiajs/core";
import type { I18nProps } from "../hooks/useI18n";

/** Keep `<html lang>` and `dir` in the language of the page that a visit brought. */
export function followPageLanguage(): void {
  const apply = (page: Page) => {
    const i18n = page.props.i18n as I18nProps | undefined;
    if (i18n) {
      document.documentElement.lang = i18n.locale;
      document.documentElement.dir = i18n.dir;
    }
  };
  router.on("success", (event) => apply(event.detail.page));
  router.on("navigate", (event) => apply(event.detail.page)); // also Back and Forward
}
