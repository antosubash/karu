import "../css/app.css";
import type { ComponentType } from "react";
import { createRoot } from "react-dom/client";
import { createInertiaApp } from "@inertiajs/react";

type PageModule = {
  default: ComponentType<Record<string, unknown>>;
};

const pages = import.meta.glob<PageModule>("./pages/**/*.tsx", { eager: true });

void createInertiaApp({
  id: "app",
  resolve: (name) => {
    const page = pages[`./pages/${name}.tsx`];
    if (!page) {
      throw new Error(`Inertia page not found: ${name}`);
    }
    return page;
  },
  setup: ({ el, App, props }) => {
    if (!el) {
      return;
    }
    createRoot(el).render(<App {...props} />);
  },
});
