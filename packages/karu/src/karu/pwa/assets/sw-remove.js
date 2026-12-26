/* Karu's service worker is turned off: this one deletes what it stored and removes itself. */

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      await self.registration.unregister(); // first, so that nothing stores a page again
      for (const name of await caches.keys()) {
        if (name.startsWith("karu-")) await caches.delete(name);
      }
      indexedDB.deleteDatabase("karu-pwa"); // with the forms that were not sent yet
    })(),
  );
});
