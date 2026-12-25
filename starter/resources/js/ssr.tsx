// Renders pages to HTML on the server. See "Server-side rendering" in README.md.
import { createInertiaApp } from "@inertiajs/react";
import createServer from "@inertiajs/react/server";
import { renderToString } from "react-dom/server";
import { inertiaOptions } from "./inertia";

const render = await createInertiaApp(inertiaOptions);

if (!render) {
  throw new Error("createInertiaApp() returned no renderer: run this file with Node.");
}

// Only Karu, on the same machine, talks to this server. It renders whatever it is sent.
createServer((page) => render(page, renderToString), { host: "127.0.0.1", port: 13714 });
