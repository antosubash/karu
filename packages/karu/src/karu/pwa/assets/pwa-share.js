/* Gives a page the files that another app shared with this one. See sw-share.js.
 *
 *   <input type="file" name="photos" multiple data-pwa-shared-files>    gets them by itself
 *
 * Other scripts use `karuPwa.sharedFiles()`. */

(() => {
  const pwa = window.karuPwa;
  let taken = null;

  /** The files of this page's address. The device keeps them no longer once they are here. */
  pwa.sharedFiles = async () => {
    const id = new URL(location.href).searchParams.get("shared");
    if (!id) return [];
    // A script may ask twice, as React does while developing.
    if (taken?.id !== id) taken = { id, files: pwa.ask({ type: "karu:shared-files", id }) };
    return taken.files;
  };

  const fill = async () => {
    const input = document.querySelector('input[type="file"][data-pwa-shared-files]');
    if (!input) return;
    const files = await pwa.sharedFiles();
    if (!files.length) return;
    const list = new DataTransfer();
    for (const file of input.multiple ? files : files.slice(0, 1)) list.items.add(file);
    input.files = list.files;
    for (const type of ["input", "change"]) input.dispatchEvent(new Event(type, { bubbles: true }));
  };
  fill().catch((error) => console.debug("Karu PWA:", error));
})();
