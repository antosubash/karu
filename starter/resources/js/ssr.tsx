// Renders pages to HTML on the server. See "Server-side rendering" in README.md.
import type { PageProps } from "@inertiajs/core";
import { createInertiaApp } from "@inertiajs/react";
import createServer from "@inertiajs/react/server";
import { renderToString } from "react-dom/server";
import { inertiaOptions } from "./inertia";

declare const process: { env: Record<string, string | undefined> };

const render = await createInertiaApp<PageProps>(inertiaOptions);

if (!render) {
  throw new Error("createInertiaApp() returned no renderer: run this file with Node.");
}

// Only Karu, on the same machine, talks to this server. It renders whatever it is sent.
createServer((page) => render(page, renderToString), {
  // Change these together with INERTIA_SSR_URL in the app's .env.
  host: process.env.SSR_HOST || "127.0.0.1",
  port: Number(process.env.SSR_PORT || 13714),
});
