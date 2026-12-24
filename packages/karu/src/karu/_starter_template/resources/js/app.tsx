import "../css/app.css";
import type { ComponentType } from "react";
import { createRoot } from "react-dom/client";
import { createInertiaApp } from "@inertiajs/react";
import { karuLive } from "./lib/karuLive";

type PageModule = {
  default: ComponentType<Record<string, unknown>>;
};

const pages = import.meta.glob<PageModule>("./pages/**/*.tsx", { eager: true });

void createInertiaApp({
  id: "app",
  live: karuLive(), // connects only while a page has live props
  serverHead: true, // keeps the tags of inertia.render(..., head=...) in step with the page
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
