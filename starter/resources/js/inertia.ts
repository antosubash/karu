import type { ComponentType } from "react";
import { FlashBanner } from "./components/FlashBanner";

/** What the browser (app.tsx) and the server-side renderer (ssr.tsx) must agree on. */
type PageModule = {
  default: ComponentType<Record<string, unknown>>;
};

const pages = import.meta.glob<PageModule>("./pages/**/*.tsx", { eager: true });

export const inertiaOptions = {
  id: "app",
  serverHead: true, // keeps the tags of inertia.render(..., head=...) in step with the page
  layout: () => FlashBanner,
  resolve: (name: string) => {
    const page = pages[`./pages/${name}.tsx`];
    if (!page) {
      throw new Error(`Inertia page not found: ${name}`);
    }
    return page;
  },
};
