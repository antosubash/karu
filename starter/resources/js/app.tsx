import "../css/app.css";
import { createInertiaApp } from "@inertiajs/react";
import { keepFocus } from "./lib/focus";
import { followPageLanguage } from "./lib/language";
import { inertiaOptions } from "./inertia";
import { karuLive } from "./lib/karuLive";

// Without a `setup` option, Inertia hydrates what ssr.tsx rendered, and renders from
// scratch when the server sent an empty page.
void createInertiaApp({
  ...inertiaOptions,
  live: karuLive(), // connects only while a page has live props
});

keepFocus(); // a visit must not leave a keyboard user at the top of the document
followPageLanguage(); // <html lang dir>, which a visit without a reload leaves alone
