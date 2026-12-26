/* Files that another app shares with this one. The page's side is in pwa-share.js.
 *
 * The browser sends them as a POST that has no CSRF token, so it never reaches the server. It goes
 * to an address that only this worker answers: the app's own forms can use the page's address.
 * The worker keeps the files and opens the page with a GET, which says which files are its. */

(() => {
  const { settled, inStore, forgetWhoLeft } = karuStore;
  const MAX_SHARES = 5; // not picked up yet
  const MAX_SIZE = 50_000_000; // bytes of all files that are kept
  const MAX_TEXT = 2_000; // of what goes in the address

  const sizeOf = (files) => files.reduce((sum, { size }) => sum + size, 0);

  /** Keep the files, in place of older ones if there is no room for all. Returns their id. */
  async function keepFiles(files) {
    let size = sizeOf(files);
    if (size > MAX_SIZE) throw new Error("The shared files are too large.");
    await forgetWhoLeft(); // also deletes the old ones
    const share = { id: crypto.randomUUID(), created: Date.now(), files };
    await inStore("files", "readwrite", async (store) => {
      const before = await settled(store.getAll());
      before.sort((a, b) => b.created - a.created);
      for (const [index, old] of before.entries()) {
        size += sizeOf(old.files);
        if (index >= MAX_SHARES - 1 || size > MAX_SIZE) store.delete(old.id);
      }
      store.add(share);
    });
    return share.id;
  }

  async function receive(request) {
    const page = new URL(karu.share.opens, self.location.origin);
    try {
      const shared = await request.formData();
      for (const name of ["title", "text", "url"]) {
        const value = String(shared.get(name) ?? "").slice(0, MAX_TEXT);
        if (value) page.searchParams.set(name, value);
      }
      const files = shared.getAll("files").filter((file) => file instanceof File && file.name);
      if (files.length) page.searchParams.set("shared", await keepFiles(files));
    } catch (error) {
      console.debug("Karu PWA:", error); // no room, for example. The page opens without files.
    }
    return Response.redirect(page.href, 303);
  }

  /** Hand the files over, once. */
  async function take(id) {
    await forgetWhoLeft();
    return inStore("files", "readwrite", async (store) => {
      const share = await settled(store.get(id));
      store.delete(id);
      return share?.files ?? [];
    });
  }

  self.addEventListener("fetch", (event) => {
    const { method, mode, url } = event.request;
    const { origin, pathname } = new URL(url);
    if (method !== "POST" || mode !== "navigate") return;
    if (origin === self.location.origin && pathname === karu.share.at) {
      event.respondWith(receive(event.request));
    }
  });

  self.addEventListener("message", (event) => {
    const { type, id } = event.data || {};
    if (type !== "karu:shared-files" || typeof id !== "string") return;
    const [port] = event.ports;
    event.waitUntil(
      take(id).then(
        (result) => port.postMessage({ result }),
        (error) => port.postMessage({ error: String(error) }),
      ),
    );
  });
})();
