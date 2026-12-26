/* Karu's service worker. Its settings, `karu`, are put above this text by the server.
 *
 * It keeps a response only when the server says that everyone may have it: `immutable` files, whose
 * address changes with their content, and `public` pages. Karu marks what belongs to one visitor
 * `private` or `no-store`, so signed-in pages are never stored on the device.
 *
 * Pages come from the network first. What is stored only shows when the network fails, so a new
 * version of the app needs no update step and a new worker can take over at once. */

const SHELL = `karu-shell-${karu.version}`;
const FILES = "karu-files"; // never change, so they are not asked for again
const PUBLIC = "karu-public-files";
const PAGES = "karu-pages";
const LANGUAGE = "/_karu/pwa/language"; // no address of the server, only a name in the cache
const LIMITS = { [FILES]: 200, [PUBLIC]: 100, [PAGES]: 50 };

const unchanging = (response) => /\bimmutable\b/i.test(response.headers.get("cache-control"));

/** Where the answer to `request` may be stored, or null when it is not for everyone. */
function cacheFor(request, response) {
  if (response.status !== 200 || response.type !== "basic" || response.redirected) return null;
  const list = (name) =>
    (response.headers.get(name) || "").toLowerCase().split(",").map((part) => part.trim());
  const allowed = list("cache-control").map((part) => part.split("=")[0]);
  const vary = list("vary");
  if (vary.includes("cookie") || vary.includes("*")) return null;
  if (["private", "no-store", "no-cache"].some((name) => allowed.includes(name))) return null;
  if (request.mode === "navigate") {
    const download = list("content-disposition")[0].startsWith("attachment");
    const html = list("content-type")[0].startsWith("text/html");
    return allowed.includes("public") && html && !download ? PAGES : null;
  }
  if (allowed.includes("immutable")) return FILES;
  return allowed.includes("public") ? PUBLIC : null;
}

async function store(name, request, response) {
  try {
    const cache = await caches.open(name);
    await cache.put(request, response);
    const extra = LIMITS[name] ? (await cache.keys()).slice(0, -LIMITS[name]) : [];
    await Promise.all(extra.map((key) => cache.delete(key)));
  } catch {
    // The device is out of space. The page itself doesn't need the copy.
  }
}

/** What `name` has for `request`. A broken store must not break the page, so it has nothing. */
async function stored(name, request, options) {
  try {
    return await (await caches.open(name)).match(request, options);
  } catch {
    return undefined;
  }
}

/** Store what everyone may have, and forget a page that is gone or no longer for everyone. */
function remember(event, response) {
  const name = cacheFor(event.request, response);
  if (name) {
    event.waitUntil(store(name, event.request, response.clone()));
  } else if (response.status < 500) {
    const old = event.request.mode === "navigate" ? PAGES : PUBLIC;
    event.waitUntil(forget(old, event.request));
  }
  return response;
}

async function forget(name, request) {
  try {
    await (await caches.open(name)).delete(request);
  } catch {
    // Nothing can be read from a broken store either.
  }
}

async function offlinePage() {
  const language = await (await stored(SHELL, LANGUAGE))?.text();
  const page = language && (await stored(SHELL, offlineUrl(language)));
  return page || (await stored(SHELL, karu.offline)) || Response.error();
}

const offlineUrl = (language) => `${karu.offline}?lang=${encodeURIComponent(language)}`;

async function page(event) {
  try {
    return remember(event, (await event.preloadResponse) || (await fetch(event.request)));
  } catch {
    return (await stored(PAGES, event.request)) || offlinePage();
  }
}

/** A page in a frame. The browser has already asked for it, so it is not asked for again. */
async function frame(event) {
  return (await event.preloadResponse) || fetch(event.request);
}

/** A visit inside an Inertia app. Without a connection, load the stored page in full, if any. */
async function visit(event) {
  try {
    return await fetch(event.request);
  } catch (error) {
    // Reloading the page that is open would lose what was typed there. Its address is the
    // referrer: `Client.url` stays the one of the last full load.
    const { url, referrer } = event.request;
    const known = referrer.startsWith("http") && referrer !== url;
    if (!known || !(await stored(PAGES, url, { ignoreVary: true }))) throw error;
    return new Response(null, { status: 409, headers: { "X-Inertia-Location": url } });
  }
}

async function file(event) {
  const { request } = event;
  const shell = await stored(SHELL, request);
  if (shell && unchanging(shell)) return shell;
  const kept = await stored(FILES, request);
  if (kept) return kept;
  try {
    const response = await fetch(request);
    if (!shell) return remember(event, response);
    if (response.ok) event.waitUntil(store(SHELL, request, response.clone()));
    return response;
  } catch (error) {
    const old = shell || (await stored(PUBLIC, request));
    if (old) return old;
    throw error;
  }
}

self.addEventListener("install", (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(SHELL).then(async (cache) => {
      const fresh = (url) => new Request(url, { cache: "reload" });
      await cache.addAll([karu.offline, ...karu.shell].map(fresh));
      // One missing file of the app's own list must not keep the worker from installing.
      await Promise.allSettled(karu.precache.map((url) => cache.add(fresh(url))));
      const before = await caches.match(LANGUAGE);
      if (before) await rememberLanguage(await before.text());
    }),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith("karu-shell-") && name !== SHELL) await caches.delete(name);
      }
      await self.registration.navigationPreload?.enable();
      await self.clients.claim();
    })(),
  );
});

async function rememberLanguage(language) {
  const cache = await caches.open(SHELL);
  await cache.put(LANGUAGE, new Response(language));
  const url = offlineUrl(language);
  if (!(await cache.match(url))) await cache.add(url).catch(() => {});
}

self.addEventListener("message", (event) => {
  const { type, language } = event.data || {};
  if (type === "karu:language" && typeof language === "string") {
    event.waitUntil(rememberLanguage(language));
  }
});

const FILE_KINDS = ["script", "style", "font", "image", "manifest"];

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;
  if (request.headers.has("range")) return;
  const headers = request.headers;
  if (request.mode === "navigate") {
    event.respondWith(request.destination === "document" ? page(event) : frame(event));
  } else if (FILE_KINDS.includes(request.destination)) {
    event.respondWith(file(event));
  } else if (
    headers.get("x-inertia") === "true" &&
    !headers.has("x-inertia-partial-component") &&
    headers.get("purpose") !== "prefetch"
  ) {
    event.respondWith(visit(event));
  }
});
