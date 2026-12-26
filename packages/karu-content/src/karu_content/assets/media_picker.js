/* Puts a picture of the page builder's media library into the Markdown body. */
(() => {
  "use strict";

  const dialog = document.querySelector("dialog[data-kc-media]");
  const opener = document.querySelector("[data-kc-media-open]");
  const body = document.querySelector("#body_markdown");
  if (!dialog || !opener || !body) return;

  const { library, offline, signedOut, session: sessionUrl } = dialog.dataset;
  const session = window.KaruEditorSafety.connect({
    sessionUrl,
    labels: { offline, session_ended: signedOut },
    onSignedOut: () => {},
  });
  const part = (name) => dialog.querySelector(`[data-kc-media-${name}]`);
  const file = dialog.querySelector('input[type="file"]');
  let page = 0;

  function fail(error) {
    part("error").textContent = error.message;
    part("error").hidden = false;
  }

  async function ask(url, options) {
    part("error").hidden = true;
    const response = await session.send(url, options);
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || payload.message || response.statusText);
    return payload;
  }

  function insert(item) {
    const alt = (item.alt || "").replace(/[\\`*_[\]<&|]/g, "\\$&").replace(/\s+/g, " ");
    body.setRangeText(`![${alt}](${item.url})`, body.selectionStart, body.selectionEnd, "end");
    // Kept in the browser's draft like typed text.
    body.dispatchEvent(new Event("input", { bubbles: true }));
    dialog.close();
    body.focus();
  }

  function tile(item) {
    const button = document.createElement("button");
    button.type = "button";
    const image = document.createElement("img");
    image.src = item.url;
    image.alt = item.alt || item.filename;
    image.loading = "lazy";
    button.append(image);
    button.addEventListener("click", () => insert(item));
    return button;
  }

  async function load(next) {
    part("more").disabled = true;
    try {
      const found = await ask(`${library}?page=${next}`);
      if (next === 1) part("grid").replaceChildren();
      part("grid").append(...found.items.map(tile));
      page = next;
      part("more").hidden = next >= found.last_page;
      part("empty").hidden = found.total > 0;
    } catch (error) {
      fail(error);
    } finally {
      part("more").disabled = false;
    }
  }

  opener.addEventListener("click", () => {
    dialog.showModal();
    load(1);
  });
  part("more").addEventListener("click", () => load(page + 1));
  file.addEventListener("change", async () => {
    if (!file.files.length) return;
    const data = new FormData();
    data.append("file", file.files[0]);
    // A new picture is described by its file name until the text is changed.
    data.append("alt", file.files[0].name.replace(/\.[^.]*$/, ""));
    try {
      // A token is needed for sending, and this page may have none that is still good.
      await session.renew();
      const { item } = await ask(library, { method: "POST", body: data });
      // Closed while it was on its way: the picture is in the library for later.
      if (dialog.open) insert(item);
    } catch (error) {
      fail(error);
    }
    file.value = "";
  });
})();
