import "../css/app.css";
import { createInertiaApp } from "@inertiajs/react";
import { inertiaOptions } from "./inertia";
import { karuLive } from "./lib/karuLive";

// Without a `setup` option, Inertia hydrates what ssr.tsx rendered, and renders from
// scratch when the server sent an empty page.
void createInertiaApp({
  ...inertiaOptions,
  live: karuLive(), // connects only while a page has live props
});
