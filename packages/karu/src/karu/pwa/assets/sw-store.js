/* What the other parts of the worker keep on the device: forms that wait, and shared files.
 *
 * Both belong to somebody. When that user logs out, the server leaves a cookie with their mark,
 * and the next one to look, a page or this worker, deletes what it names. */

const karuStore = (() => {
  const LEFT = "karu-pwa-left-"; // cookies that name who has logged out
  const FILES_AGE = 3_600_000;

  const settled = (request) =>
    new Promise((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });

  const openDatabase = () => {
    const request = indexedDB.open("karu-pwa", 3);
    request.onupgradeneeded = () => {
      const database = request.result;
      for (const name of ["forms", "files", "left"]) {
        if (!database.objectStoreNames.contains(name)) {
          database.createObjectStore(name, { keyPath: "id" });
        }
      }
    };
    return settled(request);
  };

  /** Do `work` with a store in one transaction, and return its result once that is saved. */
  async function inStore(name, mode, work) {
    const database = await openDatabase();
    try {
      const transaction = database.transaction(name, mode);
      const saved = new Promise((resolve, reject) => {
        transaction.oncomplete = resolve;
        transaction.onabort = () => reject(transaction.error);
      });
      saved.catch(() => {}); // `work` may fail first, with the same error
      const result = await work(transaction.objectStore(name));
      await saved;
      return result;
    } finally {
      database.close(); // an open one would keep sw-remove.js from deleting the database
    }
  }

  /** Delete the entries that `stays` is false for, and return the others. */
  const keep = (name, stays) =>
    inStore(name, "readwrite", async (store) => {
      const entries = await settled(store.getAll());
      for (const entry of entries) if (!stays(entry)) store.delete(entry.id);
      return entries.filter(stays);
    });

  /** Delete the forms of users who logged out: pairs of a mark and the server's time of that.
   *  The time is kept, because a page of theirs can still be open in another tab, and must not
   *  store another form. Shared files name no user, so any logout deletes them. */
  async function forget(left) {
    const owners = left.map(([mark]) => mark);
    if (owners.length) {
      await inStore("left", "readwrite", (store) => {
        for (const [id, at] of left) store.put({ id, at: Number(at) });
      });
      await keep("forms", ({ owner }) => !owners.includes(owner));
    }
    await keep("files", ({ created }) => !owners.length && created > Date.now() - FILES_AGE);
  }

  /** Delete what users left who logged out. Where a worker can't read cookies, a page does it. */
  async function forgetWhoLeft() {
    const all = self.cookieStore ? await cookieStore.getAll() : [];
    const left = all.filter(({ name }) => name.startsWith(LEFT));
    await forget(left.map(({ name, value }) => [name.slice(LEFT.length), value]));
    for (const { name } of left) await cookieStore.delete(name);
  }

  /** Whether this user has logged out after `since`, a time of the server. */
  const hasLeft = async (owner, since) => {
    const last = await inStore("left", "readonly", (store) => settled(store.get(owner)));
    return last !== undefined && last.at > since;
  };

  return { settled, inStore, keep, forget, forgetWhoLeft, hasLeft };
})();
