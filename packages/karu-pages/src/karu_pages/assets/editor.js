/* karu-pages drag-and-drop visual studio engine (zero build, strict CSP compatible). */
(() => {
  "use strict";

  const bootstrapEl = document.getElementById("kp-bootstrap");
  if (!bootstrapEl) return;

  const data = JSON.parse(bootstrapEl.textContent || "{}");
  // Synced sections and header/footer chrome share the Studio without publishing or history.
  const isSynced = data.kind === "synced";
  const isChrome = data.kind === "header" || data.kind === "footer";
  const isSection = isSynced || isChrome;
  const DRAFT_FIELDS = isSynced
    ? ["title", "slug", "description"]
    : isChrome
      ? ["title", "slug", "locale", "description", "is_default"]
      : [
          "title",
          "slug",
          "locale",
          "description",
          "og_image",
          "canonical_url",
          "noindex",
          "is_homepage",
          "header_slug",
          "footer_slug",
          "publish_at",
          "unpublish_at",
        ];
  const toVersion = (value) => (isSection ? String(value || "") : Number(value || 1));

  const componentsByType = new Map();
  for (const comp of data.components || []) {
    componentsByType.set(comp.type, comp);
  }

  const labels = data.labels || {};
  const urls = data.urls || {};

  const state = {
    page: {
      id: data.page.id,
      title: data.page.title || "",
      slug: data.page.slug || "",
      locale: data.page.locale || "en",
      description: data.page.description || "",
      og_image: data.page.og_image || "",
      canonical_url: data.page.canonical_url || "",
      noindex: Boolean(data.page.noindex),
      is_homepage: Boolean(data.page.is_homepage),
      is_default: Boolean(data.page.is_default),
      header_slug: data.page.header_slug || "__default__",
      footer_slug: data.page.footer_slug || "__default__",
      status: data.page.status || "draft",
      is_published: Boolean(data.page.is_published),
      has_unpublished_changes: Boolean(data.page.has_unpublished_changes),
      publish_at: data.page.publish_at || "",
      unpublish_at: data.page.unpublish_at || "",
      version: toVersion(data.page.version),
      public_url: data.page.public_url || null,
    },
    blocks: deepClone(data.page.blocks || []),
    selectedId: null,
    activeTab: "block",
    dirty: false,
    saving: false,
    history: [],
    future: [],
    typingHistoryTimer: null,
    typingHistoryArmed: true,
    drag: null, // { kind: 'palette', type } | { kind: 'block', id }
    renderTimer: null,
    renderSeq: 0,
    blockRenderSeq: 0,
    editSeq: 0,
    canvasStale: false,
    errors: new Map(), // block id -> [{ prop, error }] for values the server refuses
    retrySave: false,
    focusAfterRender: null,
  };

  const server = window.KaruEditorSafety.connect({
    sessionUrl: urls.session,
    labels,
    onSignedOut: () => showSessionBanner(true),
  });
  const draft = window.KaruEditorSafety.draft(data.draft_key, () => ({
    version: state.page.version,
    page: Object.fromEntries(DRAFT_FIELDS.map((name) => [name, state.page[name]])),
    blocks: state.blocks,
  }));

  // DOM references
  const paletteListEl = document.getElementById("kp-palette-list");
  const paletteSearchEl = document.getElementById("kp-palette-search");
  const canvasStageEl = document.getElementById("kp-canvas-stage");
  const canvasRootEl = document.getElementById("kp-canvas-root");
  const tabBlockEl = document.getElementById("kp-tab-block");
  const tabLayersEl = document.getElementById("kp-tab-layers");
  const tabHistoryEl = document.getElementById("kp-tab-history");
  const tabPageEl = document.getElementById("kp-tab-page");
  const historyListEl = document.getElementById("kp-history-list");
  const snapshotNoteInput = document.getElementById("kp-snapshot-note");
  const snapshotBtn = document.getElementById("kp-snapshot-btn");
  const toolbarTitleEl = document.getElementById("kp-toolbar-title");
  const toolbarSlugEl = document.getElementById("kp-toolbar-slug");
  const statusPillEl = document.getElementById("kp-status-pill");
  const stagedPillEl = document.getElementById("kp-staged-pill");
  const saveStateEl = document.getElementById("kp-save-state");
  const errorBannerEl = document.getElementById("kp-error-banner");
  const undoBtn = document.getElementById("kp-undo-btn");
  const redoBtn = document.getElementById("kp-redo-btn");
  const saveBtn = document.getElementById("kp-save-btn");
  const publishBtn = document.getElementById("kp-publish-btn");
  const unpublishBtn = document.getElementById("kp-unpublish-btn");
  const liveLinkEl = document.getElementById("kp-live-link");
  const pageTitleInput = document.getElementById("kp-page-title");
  const pageSlugInput = document.getElementById("kp-page-slug");
  const pageLocaleInput = document.getElementById("kp-page-locale");
  const pageDescInput = document.getElementById("kp-page-description");
  const pageOgImageInput = document.getElementById("kp-page-og-image");
  const pageCanonicalInput = document.getElementById("kp-page-canonical");
  const pageNoindexInput = document.getElementById("kp-page-noindex");
  const pageHomepageInput = document.getElementById("kp-page-homepage");
  const pageHeaderSelect = document.getElementById("kp-page-header-slug");
  const pageFooterSelect = document.getElementById("kp-page-footer-slug");
  const chromeDefaultInput = document.getElementById("kp-chrome-default");
  const pagePublishAtInput = document.getElementById("kp-page-publish-at");
  const pageUnpublishAtInput = document.getElementById("kp-page-unpublish-at");
  const sharePreviewBtn = document.getElementById("kp-share-preview-btn");
  const sharePreviewOutput = document.getElementById("kp-share-preview-output");
  const allSnapshotsLinkEl = document.getElementById("kp-all-snapshots-link");
  const deletePageForm = document.getElementById("kp-delete-page-form");
  const mediaModalEl = document.getElementById("kp-media-modal");
  const mediaModalBodyEl = document.getElementById("kp-media-modal-body");
  const mediaModalCloseBtn = document.getElementById("kp-media-modal-close");
  // What a block can show by name: filled once loaded, null until then.
  const choices = { synced: null, menus: null };
  const editorEl = document.getElementById("kp-editor");
  const sessionBannerEl = document.getElementById("kp-session-banner");
  const sessionMessageEl = document.getElementById("kp-session-message");
  const sessionRetryBtn = document.getElementById("kp-session-retry");
  const draftModalEl = document.getElementById("kp-draft-modal");
  const draftMessageEl = document.getElementById("kp-draft-message");
  const draftStaleEl = document.getElementById("kp-draft-stale");
  const draftRestoreBtn = document.getElementById("kp-draft-restore");
  const draftDiscardBtn = document.getElementById("kp-draft-discard");

  // Curated inline SVG icon paths + any custom paths contributed by packages via extend(r).icon().
  const ICON_PATHS = {
    section: "M3 5h18v14H3zM3 9h18",
    columns: "M3 5h18v14H3zM9 5v14M15 5v14",
    divider: "M3 12h18M8 8l4-3 4 3M8 16l4 3 4-3",
    heading: "M5 5v14M14 5v14M5 12h9M18 11v8",
    text: "M4 6h16M4 10h16M4 14h12M4 18h9",
    richtext: "M4 6h10M4 10h16M4 14h14M4 18h9M17 5l2 2-5 5-2 .5.5-2z",
    quote: "M6 17h3l2-4V7H5v6h3zm8 0h3l2-4V7h-6v6h3z",
    faq: "M4 7h16M4 12h16M4 17h10M18 15v4M16 17h4",
    image: "M3 5h18v14H3zM8 10a1.5 1.5 0 1 0 0-.01M4 17l5-5 4 4 3-3 4 4",
    video: "M3 6h14v12H3zM17 10l4-2v8l-4-2",
    map: "M12 21s-6-5.2-6-10a6 6 0 1 1 12 0c0 4.8-6 10-6 10zm0-7a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
    hero: "M3 5h18v14H3zM7 9h10M9 13h6",
    button: "M4 8h16a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2zm4 4h8",
    form: "M4 4h16v16H4zM8 8h8M8 12h8M8 16h5",
    synced: "M4 12a8 8 0 0 1 13.7-5.6L20 4v6h-6l2.3-2.3A6 6 0 1 0 18 12",
    navbar: "M3 5h18v5H3zM6 7.5h3M12 7.5h6M3 13h18M3 18h12",
    languages: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18",
    footer: "M3 13h18v6H3zM6 16h4M12 16h6M3 6h18M3 9.5h12",
    cards: "M3 6h8v12H3zM13 6h8v12h-8z",
    stats: "M4 18V12M10 18V7M16 18V10M21 18H3",
    cta: "M3 7h18v10H3zM7 12h6M15 12h2",
    box: "M4 6l8-3 8 3v12l-8 3-8-3zM12 3v18",
    "site-menu": "M4 6h16M4 12h16M4 18h16",
    ...(data.icons || {}),
  };

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function newBlockId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return "blk_" + window.crypto.randomUUID().replace(/-/g, "").slice(0, 12);
    }
    return "blk_" + Math.random().toString(16).slice(2, 14);
  }

  // The texts of new blocks in the page's language. The server matches languages.
  let pageDefaults = data.defaults || {};

  function localDefaults(type) {
    return pageDefaults[type] || null;
  }

  function makeBlock(type) {
    const schema = componentsByType.get(type);
    if (!schema) return null;
    const slots = {};
    for (const slot of schema.slots || []) {
      slots[slot.name] = [];
    }
    return {
      id: newBlockId(),
      type: schema.type,
      props: deepClone((localDefaults(type) || {}).props || schema.defaults || {}),
      slots,
    };
  }

  function createIconSvg(iconName) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", ICON_PATHS[iconName] || ICON_PATHS.box);
    svg.appendChild(path);
    return svg;
  }

  // ===================== TREE UTILITIES =====================

  function findLocation(blocks, targetId, parentId = null, slotName = null) {
    for (let i = 0; i < blocks.length; i += 1) {
      const blk = blocks[i];
      if (blk.id === targetId) {
        return { list: blocks, index: i, block: blk, parentId, slotName };
      }
      const slots = blk.slots || {};
      for (const name of Object.keys(slots)) {
        const hit = findLocation(slots[name], targetId, blk.id, name);
        if (hit) return hit;
      }
    }
    return null;
  }

  function containsId(block, targetId) {
    if (block.id === targetId) return true;
    const slots = block.slots || {};
    for (const name of Object.keys(slots)) {
      for (const child of slots[name]) {
        if (containsId(child, targetId)) return true;
      }
    }
    return false;
  }

  function getSlotList(parentId, slotName) {
    if (!parentId) return state.blocks;
    const loc = findLocation(state.blocks, parentId);
    if (!loc) return null;
    if (!loc.block.slots) loc.block.slots = {};
    if (!Array.isArray(loc.block.slots[slotName])) loc.block.slots[slotName] = [];
    return loc.block.slots[slotName];
  }

  function cloneWithFreshIds(block) {
    const copy = deepClone(block);
    const assignIds = (node) => {
      node.id = newBlockId();
      if (node.slots) {
        for (const name of Object.keys(node.slots)) {
          for (const child of node.slots[name]) assignIds(child);
        }
      }
    };
    assignIds(copy);
    return copy;
  }

  // ===================== HISTORY & DIRTY STATE =====================

  function resetTypingHistory() {
    state.typingHistoryArmed = true;
    if (state.typingHistoryTimer) {
      clearTimeout(state.typingHistoryTimer);
      state.typingHistoryTimer = null;
    }
  }

  function pushHistory() {
    state.history.push(deepClone(state.blocks));
    if (state.history.length > 60) state.history.shift();
    state.future = [];
    resetTypingHistory();
    updateHistoryButtons();
  }

  function pushTypingHistory() {
    if (state.typingHistoryArmed) {
      pushHistory();
      state.typingHistoryArmed = false;
    }
    if (state.typingHistoryTimer) clearTimeout(state.typingHistoryTimer);
    state.typingHistoryTimer = setTimeout(() => {
      state.typingHistoryArmed = true;
      state.typingHistoryTimer = null;
    }, 600);
  }

  function updateHistoryButtons() {
    if (undoBtn) undoBtn.disabled = state.history.length === 0;
    if (redoBtn) redoBtn.disabled = state.future.length === 0;
  }

  function markDirty(isDirty, { bumpSeq = true } = {}) {
    if (isDirty && bumpSeq) state.editSeq += 1;
    state.dirty = isDirty;
    if (isDirty) draft.schedule();
    else draft.clear();
    syncPublishButton();
    if (!saveStateEl) return;
    saveStateEl.classList.remove("is-dirty", "is-error");
    if (state.saving) {
      saveStateEl.textContent = labels.saving || "Saving…";
    } else if (isDirty) {
      saveStateEl.textContent = labels.unsaved || "Unsaved changes";
      saveStateEl.classList.add("is-dirty");
    } else {
      saveStateEl.textContent = labels.saved || "Saved";
    }
  }

  function showError(message) {
    if (!errorBannerEl) return;
    // The sign-in banner already says this.
    if (!message || message === labels.session_ended) {
      errorBannerEl.textContent = "";
      errorBannerEl.classList.add("kp-hidden");
      return;
    }
    errorBannerEl.textContent = message;
    errorBannerEl.classList.remove("kp-hidden");
  }

  // ===================== SERVER RENDER & API =====================

  async function readJson(res) {
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      const error = new Error(payload.error || `Request failed (${res.status})`);
      error.data = payload;
      throw error;
    }
    return payload;
  }

  async function apiJson(url, method, body) {
    return readJson(
      await server.send(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: body !== undefined ? JSON.stringify(body) : undefined,
      })
    );
  }

  async function getJson(url) {
    return readJson(await server.send(url));
  }

  function showSessionBanner(visible) {
    if (!sessionBannerEl) return;
    if (sessionMessageEl) sessionMessageEl.textContent = labels.session_ended || "";
    sessionBannerEl.classList.toggle("kp-hidden", !visible);
  }

  async function retryAfterSignIn() {
    try {
      if (!(await server.renew())) return;
    } catch (err) {
      showError(err.message);
      return;
    }
    showSessionBanner(false);
    showError("");
    const save = state.retrySave;
    state.retrySave = false;
    // A refused save keeps its message on screen.
    if (save && !(await savePage())) return;
    syncCanvasFromServer();
  }

  // ===================== REFUSED VALUES =====================

  function blockIds(block) {
    const ids = [block.id];
    for (const children of Object.values(block.slots || {})) {
      for (const child of children) ids.push(...blockIds(child));
    }
    return ids;
  }

  // Replace what is known about the blocks in ``scope`` (all of them by default).
  function setErrors(errors, scope = null) {
    if (scope) for (const id of scope) state.errors.delete(id);
    else state.errors.clear();
    for (const item of errors || []) {
      if (!state.errors.has(item.block_id)) state.errors.set(item.block_id, []);
      state.errors.get(item.block_id).push(item);
    }
    markErrors();
  }

  function markErrors() {
    for (const el of canvasRootEl.querySelectorAll(".kp-canvas-block")) {
      const found = state.errors.get(el.dataset.blockId);
      el.classList.toggle("kp-has-error", Boolean(found));
      if (found) el.dataset.error = found.map((item) => item.error).join(" ");
      else delete el.dataset.error;
    }
    if (!tabBlockEl) return;
    const found = state.errors.get(state.selectedId) || [];
    for (const group of tabBlockEl.querySelectorAll("[data-prop]")) {
      const old = group.querySelector(":scope > .kp-field-error");
      if (old) old.remove();
      const item = found.find((entry) => entry.prop === group.dataset.prop);
      for (const input of group.querySelectorAll(":scope > input, :scope > textarea")) {
        input.setAttribute("aria-invalid", item ? "true" : "false");
      }
      if (!item) continue;
      const message = document.createElement("p");
      message.className = "kp-field-error";
      message.setAttribute("role", "alert");
      message.textContent = item.error;
      group.appendChild(message);
    }
  }

  // Point at the block a refused save is about, and say which it is.
  function showRefusedBlock(details) {
    const loc = details.block_id ? findLocation(state.blocks, details.block_id) : null;
    if (!loc) return;
    const schema = componentsByType.get(loc.block.type);
    selectBlock(details.block_id);
    setErrors([details], [details.block_id]);
    showError(`${schema ? schema.label : loc.block.type}: ${details.error}`);
    revealBlock(details.block_id);
  }

  function canvasBlock(blockId) {
    return canvasRootEl.querySelector(`[data-block-id="${CSS.escape(blockId)}"]`);
  }

  function revealBlock(blockId) {
    const el = blockId ? canvasBlock(blockId) : null;
    if (el && el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
  }

  // ===================== DRAWERS (SMALL SCREENS) =====================

  function isNarrow() {
    return Boolean(window.matchMedia && window.matchMedia("(max-width: 64rem)").matches);
  }

  function openDrawer(name) {
    if (!editorEl) return;
    editorEl.dataset.drawer = name;
    if (name === "palette" && paletteListEl) paletteListEl.scrollTop = 0;
    for (const btn of document.querySelectorAll("[data-drawer]")) {
      if (btn !== editorEl) {
        btn.setAttribute("aria-expanded", btn.dataset.drawer === name ? "true" : "false");
      }
    }
  }

  function cancelPendingBlockRender() {
    if (state.renderTimer) {
      clearTimeout(state.renderTimer);
      state.renderTimer = null;
    }
    state.blockRenderSeq += 1;
  }

  // A synced section has no language of its own.
  function canvasLocale() {
    return isSynced ? undefined : state.page.locale;
  }

  async function syncCanvasFromServer() {
    cancelPendingBlockRender();
    const seq = ++state.renderSeq;
    const reqEditSeq = state.editSeq;
    state.canvasStale = true;
    try {
      const payload = await apiJson(urls.render, "POST", {
        blocks: state.blocks,
        locale: canvasLocale(),
      });
      if (seq !== state.renderSeq) return;
      // Refused values are drawn as their defaults: keep what was typed.
      if (reqEditSeq === state.editSeq && !(payload.errors || []).length) {
        state.blocks = payload.blocks;
      }
      if (payload.defaults) pageDefaults = payload.defaults;
      drawCanvas(payload.html);
      setErrors(payload.errors);
      state.canvasStale = false;
      renderLayers();
      showError("");
    } catch (err) {
      showError(err.message);
    }
  }

  function drawCanvas(html) {
    const active = document.activeElement;
    const hadFocus = Boolean(active && canvasRootEl.contains && canvasRootEl.contains(active));
    if (window.KaruPages) window.KaruPages.unmountWithin(canvasRootEl);
    canvasRootEl.innerHTML = html || "";
    ensureEmptyCanvasPlaceholder();
    applySelectionHighlight();
    if (window.KaruPages) window.KaruPages.mountAll(canvasRootEl);
    const next = state.focusAfterRender || state.selectedId;
    state.focusAfterRender = null;
    const target = next ? canvasBlock(next) : null;
    if (target && hadFocus && target.focus) target.focus();
  }

  function scheduleSingleBlockRender(blockId) {
    cancelPendingBlockRender();
    const reqSeq = state.blockRenderSeq;
    const canvasSeq = state.renderSeq;
    state.renderTimer = setTimeout(async () => {
      state.renderTimer = null;
      const loc = findLocation(state.blocks, blockId);
      if (!loc) return;
      // A canvas that could not be drawn may miss other blocks too.
      if (state.canvasStale) {
        syncCanvasFromServer();
        return;
      }
      try {
        const payload = await apiJson(urls.render_block, "POST", {
          block: loc.block,
          locale: canvasLocale(),
        });
        if (reqSeq !== state.blockRenderSeq || canvasSeq !== state.renderSeq) return;
        const existingEl = canvasRootEl.querySelector(
          `[data-block-id="${CSS.escape(blockId)}"]`
        );
        if (existingEl && payload.html) {
          if (window.KaruPages) window.KaruPages.unmountWithin(existingEl);
          const tpl = document.createElement("template");
          tpl.innerHTML = payload.html.trim();
          const replacement = tpl.content.firstElementChild;
          if (replacement) {
            existingEl.replaceWith(replacement);
            applySelectionHighlight();
            if (window.KaruPages) window.KaruPages.mountAll(replacement);
          }
        }
        setErrors(payload.errors, blockIds(loc.block));
        showError("");
      } catch (err) {
        showError(err.message);
      }
    }, 120);
  }

  let pendingSave = null;

  // A caller that arrives during a save waits for it, then saves what was edited since.
  function savePage() {
    if (pendingSave) return pendingSave.then((ok) => (ok && state.dirty ? savePage() : ok));
    pendingSave = sendSave().finally(() => {
      pendingSave = null;
    });
    return pendingSave;
  }

  async function sendSave() {
    state.saving = true;
    const savedEditSeq = state.editSeq;
    markDirty(state.dirty, { bumpSeq: false });
    showError("");
    try {
      const payload = await apiJson(urls.save, "PUT", {
        title: state.page.title,
        slug: state.page.slug,
        locale: state.page.locale,
        description: state.page.description,
        og_image: state.page.og_image,
        canonical_url: state.page.canonical_url,
        noindex: state.page.noindex,
        is_homepage: state.page.is_homepage,
        is_default: state.page.is_default,
        header_slug: state.page.header_slug,
        footer_slug: state.page.footer_slug,
        publish_at: state.page.publish_at || null,
        unpublish_at: state.page.unpublish_at || null,
        version: state.page.version,
        blocks: state.blocks,
      });
      state.saving = false;
      if (payload.version !== undefined) state.page.version = toVersion(payload.version);
      showSessionBanner(false);
      if (state.editSeq === savedEditSeq) {
        state.page.title = payload.title;
        state.page.slug = payload.slug;
        state.page.locale = payload.locale || state.page.locale;
        state.page.description = payload.description || "";
        state.page.og_image = payload.og_image || "";
        state.page.canonical_url = payload.canonical_url || "";
        state.page.noindex = Boolean(payload.noindex);
        state.page.is_homepage = Boolean(payload.is_homepage);
        if (payload.is_default !== undefined) state.page.is_default = Boolean(payload.is_default);
        if (payload.header_slug !== undefined) {
          state.page.header_slug = payload.header_slug || "__default__";
        }
        if (payload.footer_slug !== undefined) {
          state.page.footer_slug = payload.footer_slug || "__default__";
        }
        state.page.publish_at = payload.publish_at || "";
        state.page.unpublish_at = payload.unpublish_at || "";
        state.page.has_unpublished_changes = Boolean(payload.has_unpublished_changes);
        state.page.public_url = payload.public_url;
        state.blocks = payload.blocks;
        syncPageMetaUI();
        markDirty(false, { bumpSeq: false });
      } else {
        // User made newer edits while the save was in flight; preserve them and stay dirty.
        markDirty(true, { bumpSeq: false });
      }
      refreshHistoryIfVisible();
      return true;
    } catch (err) {
      state.saving = false;
      if (saveStateEl) {
        saveStateEl.textContent = labels.save_failed || "Could not save";
        saveStateEl.classList.add("is-error");
      }
      showError(err.message);
      state.retrySave = Boolean(err.signedOut);
      if (err.data) showRefusedBlock(err.data);
      return false;
    }
  }

  async function togglePublish() {
    // Decided before the save: the server does not count every edit (a setting, say) as an
    // unpublished change, and a click on "Publish changes" must never take the page offline.
    const edited = state.dirty;
    if (edited) {
      const ok = await savePage();
      if (!ok) return;
    }
    const shouldPublish =
      !state.page.is_published || state.page.has_unpublished_changes || edited;
    const targetUrl = shouldPublish ? urls.publish : urls.unpublish;
    try {
      const payload = await apiJson(targetUrl, "POST", {});
      state.page.status = payload.status;
      state.page.is_published = Boolean(payload.is_published);
      state.page.has_unpublished_changes = Boolean(payload.has_unpublished_changes);
      if (payload.publish_at !== undefined) state.page.publish_at = payload.publish_at || "";
      if (payload.unpublish_at !== undefined) state.page.unpublish_at = payload.unpublish_at || "";
      if (payload.version !== undefined) state.page.version = toVersion(payload.version);
      state.page.public_url = payload.public_url;
      syncPageMetaUI();
      refreshHistoryIfVisible();
      showError("");
    } catch (err) {
      showError(err.message);
    }
  }

  async function unpublishPage() {
    if (!urls.unpublish) return;
    // The answer carries the stored schedule, which would replace unsaved dates.
    if (state.dirty && !(await savePage())) return;
    try {
      const payload = await apiJson(urls.unpublish, "POST", {});
      state.page.status = payload.status;
      state.page.is_published = Boolean(payload.is_published);
      state.page.has_unpublished_changes = Boolean(payload.has_unpublished_changes);
      if (payload.publish_at !== undefined) state.page.publish_at = payload.publish_at || "";
      if (payload.unpublish_at !== undefined) state.page.unpublish_at = payload.unpublish_at || "";
      if (payload.version !== undefined) state.page.version = toVersion(payload.version);
      state.page.public_url = payload.public_url;
      syncPageMetaUI();
      refreshHistoryIfVisible();
      showError("");
    } catch (err) {
      showError(err.message);
    }
  }

  // The page keeps its dates in UTC. The date fields show them in the app's zone, as the
  // content studio does, whatever zone the browser is in.
  const timeZone = data.time_zone || "UTC";

  // The clock in the app's zone at `time`, as milliseconds of the same reading in UTC.
  function wallClock(time) {
    const parts = {};
    const format = new Intl.DateTimeFormat("en-US", {
      timeZone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
    for (const part of format.formatToParts(time)) parts[part.type] = Number(part.value);
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute);
  }

  function toLocalInput(instant) {
    if (!instant) return "";
    const date = new Date(/(Z|[+-]\d\d:?\d\d)$/.test(instant) ? instant : instant + "Z");
    if (Number.isNaN(date.getTime())) return "";
    return new Date(wallClock(date)).toISOString().slice(0, 16);
  }

  function fromLocalInput(value) {
    const wanted = Date.parse(value + "Z");
    if (!value || Number.isNaN(wanted)) return "";
    // The zone's offset at the wanted time, which differs on each side of a clock change.
    const first = wanted - (wallClock(wanted) - wanted);
    let found = wanted - (wallClock(first) - first);
    // A time that the clocks skip moves forward, never back.
    if (wallClock(found) !== wanted) found = Math.max(first, found);
    return new Date(found).toISOString().slice(0, 16) + ":00Z";
  }

  function syncSchedulePill() {
    const pill = document.getElementById("kp-schedule-pill");
    if (!pill) return;
    const planned = [
      [state.page.publish_at, labels.publishes || "Publishes"],
      [state.page.unpublish_at, labels.unpublishes || "Unpublishes"],
    ]
      .filter(([instant]) => instant)
      .map(([instant, label]) => [new Date(instant), label])
      .sort(([first], [second]) => first - second);
    pill.classList.toggle("kp-hidden", !planned.length);
    const format = { dateStyle: "medium", timeStyle: "short", timeZone };
    const parts = planned.map(
      ([when, label]) => `${label} ${when.toLocaleString(undefined, format)}`
    );
    // The earliest date is the one a run that stopped would have missed.
    if (planned.length && Date.now() - planned[0][0].getTime() > data.overdue_after_ms) {
      parts.push(labels.overdue || "Overdue: scheduled tasks are not running");
    }
    pill.textContent = parts.join(" · ");
  }

  // The button says what a click does: unsaved edits are saved first, and then published.
  function syncPublishButton() {
    if (!publishBtn) return;
    const published = state.page.is_published;
    const changes = published && (state.page.has_unpublished_changes || state.dirty);
    if (changes) publishBtn.textContent = labels.publish_changes || "Publish changes";
    else if (published) publishBtn.textContent = labels.unpublish || "Unpublish";
    else publishBtn.textContent = labels.publish || "Publish";
    // Taking a page offline is never the button an editor reaches for by habit.
    const offline = published && !changes;
    publishBtn.classList.toggle("kp-ui-btn-primary", !offline);
    publishBtn.classList.toggle("kp-ui-btn-ghost", offline);
  }

  function syncPageMetaUI() {
    if (toolbarTitleEl) toolbarTitleEl.textContent = state.page.title;
    if (toolbarSlugEl) toolbarSlugEl.textContent = "/" + state.page.slug;
    if (pageTitleInput && pageTitleInput.value !== state.page.title) {
      pageTitleInput.value = state.page.title;
    }
    if (pageSlugInput && pageSlugInput.value !== state.page.slug) {
      pageSlugInput.value = state.page.slug;
    }
    if (pageLocaleInput && pageLocaleInput.value !== state.page.locale) {
      pageLocaleInput.value = state.page.locale;
    }
    if (pageDescInput && pageDescInput.value !== state.page.description) {
      pageDescInput.value = state.page.description;
    }
    if (pageOgImageInput && pageOgImageInput.value !== state.page.og_image) {
      pageOgImageInput.value = state.page.og_image;
    }
    if (pageCanonicalInput && pageCanonicalInput.value !== state.page.canonical_url) {
      pageCanonicalInput.value = state.page.canonical_url;
    }
    if (pageNoindexInput) pageNoindexInput.checked = Boolean(state.page.noindex);
    if (pageHomepageInput) pageHomepageInput.checked = Boolean(state.page.is_homepage);
    if (chromeDefaultInput) chromeDefaultInput.checked = Boolean(state.page.is_default);
    if (pageHeaderSelect && pageHeaderSelect.value !== state.page.header_slug) {
      pageHeaderSelect.value = state.page.header_slug;
    }
    if (pageFooterSelect && pageFooterSelect.value !== state.page.footer_slug) {
      pageFooterSelect.value = state.page.footer_slug;
    }
    // Only when it differs: assigning would wipe a date that is half typed.
    for (const [input, instant] of [
      [pagePublishAtInput, state.page.publish_at],
      [pageUnpublishAtInput, state.page.unpublish_at],
    ]) {
      const value = toLocalInput(instant);
      if (input && input.value !== value) input.value = value;
    }
    syncSchedulePill();
    if (statusPillEl) {
      statusPillEl.textContent = state.page.is_published
        ? labels.published || "Published"
        : labels.draft || "Draft";
      statusPillEl.className = "kp-pill kp-pill-" + state.page.status;
    }
    if (stagedPillEl) {
      stagedPillEl.classList.toggle("kp-hidden", !state.page.has_unpublished_changes);
    }
    syncPublishButton();
    if (unpublishBtn) {
      unpublishBtn.classList.toggle("kp-hidden", !state.page.is_published);
    }
    if (liveLinkEl) {
      if (state.page.public_url) {
        liveLinkEl.setAttribute("href", state.page.public_url);
        liveLinkEl.classList.remove("kp-hidden");
      } else {
        liveLinkEl.classList.add("kp-hidden");
      }
    }
    if (allSnapshotsLinkEl && urls.snapshots_page) {
      allSnapshotsLinkEl.setAttribute(
        "href",
        `${urls.snapshots_page}?slug=${encodeURIComponent(state.page.slug)}`
      );
    }
  }

  // ===================== PALETTE =====================

  function renderPalette(filterText = "") {
    if (!paletteListEl) return;
    const query = filterText.trim().toLowerCase();
    const groups = new Map();
    for (const comp of data.components || []) {
      const haystack = `${comp.label} ${comp.type} ${comp.category} ${comp.description}`.toLowerCase();
      if (query && !haystack.includes(query)) continue;
      if (!groups.has(comp.category)) groups.set(comp.category, []);
      groups.get(comp.category).push(comp);
    }

    paletteListEl.textContent = "";
    if (groups.size === 0) {
      const empty = document.createElement("p");
      empty.className = "kp-muted";
      empty.textContent = labels.no_matches || "No matching components";
      paletteListEl.appendChild(empty);
      return;
    }

    for (const [category, items] of groups.entries()) {
      const section = document.createElement("div");
      section.className = "kp-palette-category";

      const title = document.createElement("h3");
      title.className = "kp-palette-cat-title";
      title.textContent = category;
      section.appendChild(title);

      const grid = document.createElement("div");
      grid.className = "kp-palette-grid";

      for (const comp of items) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "kp-palette-item";
        btn.draggable = true;
        btn.dataset.paletteType = comp.type;
        btn.title = comp.description || comp.label;

        const iconWrap = document.createElement("span");
        iconWrap.className = "kp-palette-icon";
        iconWrap.appendChild(createIconSvg(comp.icon));
        btn.appendChild(iconWrap);

        const lbl = document.createElement("span");
        lbl.textContent = comp.label;
        btn.appendChild(lbl);

        btn.addEventListener("dragstart", (ev) => {
          state.drag = { kind: "palette", type: comp.type };
          if (ev.dataTransfer) {
            ev.dataTransfer.effectAllowed = "copy";
            ev.dataTransfer.setData("text/plain", "palette:" + comp.type);
          }
        });
        btn.addEventListener("dragend", clearDragState);
        btn.addEventListener("click", () => addBlockSmart(comp.type));

        grid.appendChild(btn);
      }

      section.appendChild(grid);
      paletteListEl.appendChild(section);
    }
  }

  function addBlockSmart(type) {
    const fresh = makeBlock(type);
    if (!fresh) return;
    pushHistory();
    let inserted = false;
    if (state.selectedId) {
      const loc = findLocation(state.blocks, state.selectedId);
      if (loc) {
        const selectedSchema = componentsByType.get(loc.block.type);
        if (selectedSchema && selectedSchema.slots && selectedSchema.slots.length > 0) {
          const firstSlot = selectedSchema.slots[0].name;
          if (!loc.block.slots) loc.block.slots = {};
          if (!Array.isArray(loc.block.slots[firstSlot])) loc.block.slots[firstSlot] = [];
          loc.block.slots[firstSlot].push(fresh);
          inserted = true;
        } else {
          loc.list.splice(loc.index + 1, 0, fresh);
          inserted = true;
        }
      }
    }
    if (!inserted) {
      state.blocks.push(fresh);
    }
    state.selectedId = fresh.id;
    markDirty(true);
    setActiveTab("block");
    renderInspector();
    openDrawer("");
    syncCanvasFromServer().then(() => revealBlock(fresh.id));
  }

  // ===================== DRAG & DROP ON CANVAS =====================

  function clearDropHighlights() {
    for (const el of canvasRootEl.querySelectorAll(".kp-drop-before, .kp-drop-after, .is-drag-over")) {
      el.classList.remove("kp-drop-before", "kp-drop-after", "is-drag-over");
    }
    canvasRootEl.classList.remove("is-drag-over");
  }

  function clearDragState() {
    state.drag = null;
    clearDropHighlights();
    for (const el of canvasRootEl.querySelectorAll(".is-dragging")) {
      el.classList.remove("is-dragging");
    }
  }

  function canDropInto(dragPayload, targetParentId) {
    if (!dragPayload) return false;
    if (dragPayload.kind === "palette") return true;
    if (!targetParentId) return true;
    const loc = findLocation(state.blocks, dragPayload.id);
    if (!loc) return false;
    return !containsId(loc.block, targetParentId);
  }

  function performDrop(dragPayload, targetParentId, targetSlotName, targetIndex) {
    if (!canDropInto(dragPayload, targetParentId)) return;
    const destList = getSlotList(targetParentId, targetSlotName);
    if (!destList) return;

    pushHistory();
    let blockToPlace = null;

    if (dragPayload.kind === "palette") {
      blockToPlace = makeBlock(dragPayload.type);
      if (!blockToPlace) return;
      const clamped = Math.max(0, Math.min(targetIndex, destList.length));
      destList.splice(clamped, 0, blockToPlace);
    } else if (dragPayload.kind === "block") {
      const src = findLocation(state.blocks, dragPayload.id);
      if (!src) return;
      let insertAt = targetIndex;
      if (src.list === destList && src.index < insertAt) {
        insertAt -= 1;
      }
      const [moved] = src.list.splice(src.index, 1);
      blockToPlace = moved;
      const clamped = Math.max(0, Math.min(insertAt, destList.length));
      destList.splice(clamped, 0, blockToPlace);
    }

    if (blockToPlace) {
      state.selectedId = blockToPlace.id;
      markDirty(true);
      setActiveTab("block");
      renderInspector();
      syncCanvasFromServer();
    }
  }

  function resolveDropTarget(ev) {
    const blockEl = ev.target.closest(".kp-canvas-block");
    const slotEl = ev.target.closest(".kp-slot");

    // If hovering a slot that is *inside* the hovered block, drop into that slot.
    if (slotEl && (!blockEl || blockEl.contains(slotEl))) {
      const parentId = slotEl.dataset.slotParent;
      const slotName = slotEl.dataset.slotName;
      const list = getSlotList(parentId, slotName);
      return {
        kind: "slot",
        el: slotEl,
        parentId,
        slotName,
        index: list ? list.length : 0,
      };
    }

    if (blockEl) {
      const blockId = blockEl.dataset.blockId;
      const loc = findLocation(state.blocks, blockId);
      if (!loc) return null;
      const rect = blockEl.getBoundingClientRect();
      const before = ev.clientY < rect.top + rect.height / 2;
      return {
        kind: "block",
        el: blockEl,
        before,
        parentId: loc.parentId,
        slotName: loc.slotName,
        index: before ? loc.index : loc.index + 1,
      };
    }

    return {
      kind: "root",
      el: canvasRootEl,
      parentId: null,
      slotName: null,
      index: state.blocks.length,
    };
  }

  function bindCanvasEvents() {
    canvasRootEl.addEventListener("dragstart", (ev) => {
      const blockEl = ev.target.closest(".kp-canvas-block");
      if (!blockEl) return;
      ev.stopPropagation();
      const blockId = blockEl.dataset.blockId;
      state.drag = { kind: "block", id: blockId };
      blockEl.classList.add("is-dragging");
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = "move";
        ev.dataTransfer.setData("text/plain", "block:" + blockId);
      }
    });

    canvasRootEl.addEventListener("dragend", clearDragState);

    canvasRootEl.addEventListener("dragover", (ev) => {
      if (!state.drag) return;
      const target = resolveDropTarget(ev);
      if (!target || !canDropInto(state.drag, target.parentId)) return;
      ev.preventDefault();
      if (ev.dataTransfer) {
        ev.dataTransfer.dropEffect = state.drag.kind === "palette" ? "copy" : "move";
      }
      clearDropHighlights();
      if (target.kind === "block") {
        target.el.classList.add(target.before ? "kp-drop-before" : "kp-drop-after");
      } else {
        target.el.classList.add("is-drag-over");
      }
    });

    canvasRootEl.addEventListener("dragleave", (ev) => {
      if (!canvasRootEl.contains(ev.relatedTarget)) {
        clearDropHighlights();
      }
    });

    canvasRootEl.addEventListener("drop", (ev) => {
      if (!state.drag) return;
      ev.preventDefault();
      const dragPayload = state.drag;
      const target = resolveDropTarget(ev);
      clearDragState();
      if (!target) return;
      performDrop(dragPayload, target.parentId, target.slotName, target.index);
    });

    // The canvas shows the page: following a link there would leave the editor.
    canvasRootEl.addEventListener("submit", (ev) => ev.preventDefault());
    canvasRootEl.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" && ev.key !== " ") return;
      const target = ev.target;
      if (!target.classList || !target.classList.contains("kp-canvas-block")) return;
      ev.preventDefault();
      selectBlock(target.dataset.blockId);
      if (isNarrow()) openDrawer("inspector");
    });

    canvasRootEl.addEventListener("click", (ev) => {
      if (ev.target.closest("a[href]")) ev.preventDefault();
      const actionBtn = ev.target.closest("[data-action]");
      if (actionBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        const blockEl = actionBtn.closest(".kp-canvas-block");
        if (!blockEl) return;
        handleBlockAction(blockEl.dataset.blockId, actionBtn.dataset.action);
        return;
      }

      const blockEl = ev.target.closest(".kp-canvas-block");
      if (blockEl) {
        ev.stopPropagation();
        selectBlock(blockEl.dataset.blockId);
        if (isNarrow()) {
          openDrawer("inspector");
          revealBlock(blockEl.dataset.blockId);
        }
      } else {
        selectBlock(null);
      }
    });

    // Inline double-click editing for heading and plain-text blocks directly on the canvas.
    canvasRootEl.addEventListener("dblclick", (ev) => {
      const blockEl = ev.target.closest(".kp-canvas-block");
      if (!blockEl) return;
      const blockType = blockEl.dataset.blockType;
      if (blockType !== "heading" && blockType !== "text") return;
      const propName = blockType === "heading" ? "text" : "body";
      const target =
        blockType === "heading"
          ? blockEl.querySelector("h1, h2, h3")
          : blockEl.querySelector(".kp-text");
      if (!target || target.isContentEditable) return;
      ev.stopPropagation();
      const blockId = blockEl.dataset.blockId;
      selectBlock(blockId);
      const originalHtml = target.innerHTML;
      const originalText = target.innerText || "";
      let cancelled = false;
      target.contentEditable = "true";
      target.focus();
      const finish = () => {
        target.contentEditable = "false";
        target.removeEventListener("blur", finish);
        target.removeEventListener("keydown", onKey);
        if (cancelled) {
          if (originalHtml) target.innerHTML = originalHtml;
          else target.textContent = originalText;
          return;
        }
        const live = findLocation(state.blocks, blockId);
        if (!live) return;
        const nextText = (target.innerText || "").trim();
        if (nextText && nextText !== live.block.props[propName]) {
          pushHistory();
          live.block.props[propName] = nextText;
          markDirty(true);
          renderInspector();
          scheduleSingleBlockRender(blockId);
        }
      };
      const onKey = (keyEv) => {
        if (keyEv.key === "Escape") {
          cancelled = true;
          keyEv.preventDefault();
          keyEv.stopPropagation();
          target.blur();
          return;
        }
        if (blockType === "heading" && keyEv.key === "Enter") {
          keyEv.preventDefault();
          target.blur();
        }
      };
      target.addEventListener("blur", finish);
      target.addEventListener("keydown", onKey);
    });

    // Touch-friendly pointer drag fallback when grabbing the block drag handle.
    let touchDrag = null;
    const cancelTouchDrag = () => {
      if (!touchDrag) return;
      touchDrag = null;
      clearDragState();
    };
    canvasRootEl.addEventListener("pointerdown", (ev) => {
      if (ev.pointerType !== "touch") return;
      const handle = ev.target.closest(".kp-block-handle");
      if (!handle) return;
      const blockEl = handle.closest(".kp-canvas-block");
      if (!blockEl) return;
      ev.preventDefault();
      touchDrag = { kind: "block", id: blockEl.dataset.blockId };
      blockEl.classList.add("is-dragging");
    });
    canvasRootEl.addEventListener("pointermove", (ev) => {
      if (!touchDrag || ev.pointerType !== "touch") return;
      const el = document.elementFromPoint(ev.clientX, ev.clientY);
      if (!el) return;
      const fakeEv = { target: el, clientY: ev.clientY };
      const target = resolveDropTarget(fakeEv);
      clearDropHighlights();
      if (target && canDropInto(touchDrag, target.parentId)) {
        if (target.kind === "block") {
          target.el.classList.add(target.before ? "kp-drop-before" : "kp-drop-after");
        } else {
          target.el.classList.add("is-drag-over");
        }
      }
    });
    canvasRootEl.addEventListener("pointerup", (ev) => {
      if (!touchDrag || ev.pointerType !== "touch") return;
      const el = document.elementFromPoint(ev.clientX, ev.clientY);
      const payload = touchDrag;
      touchDrag = null;
      clearDragState();
      if (!el) return;
      const target = resolveDropTarget({ target: el, clientY: ev.clientY });
      if (target && canDropInto(payload, target.parentId)) {
        performDrop(payload, target.parentId, target.slotName, target.index);
      }
    });
    canvasRootEl.addEventListener("pointercancel", cancelTouchDrag);
    if (typeof window.addEventListener === "function") {
      window.addEventListener("pointerup", cancelTouchDrag);
      window.addEventListener("pointercancel", cancelTouchDrag);
    }
  }

  function handleBlockAction(blockId, action) {
    const loc = findLocation(state.blocks, blockId);
    if (!loc) return;
    if (action === "move-up" && loc.index > 0) {
      pushHistory();
      const [item] = loc.list.splice(loc.index, 1);
      loc.list.splice(loc.index - 1, 0, item);
      state.selectedId = item.id;
    } else if (action === "move-down" && loc.index < loc.list.length - 1) {
      pushHistory();
      const [item] = loc.list.splice(loc.index, 1);
      loc.list.splice(loc.index + 1, 0, item);
      state.selectedId = item.id;
    } else if (action === "duplicate") {
      pushHistory();
      const copy = cloneWithFreshIds(loc.block);
      loc.list.splice(loc.index + 1, 0, copy);
      state.selectedId = copy.id;
    } else if (action === "delete") {
      pushHistory();
      const neighbour = loc.list[loc.index + 1] || loc.list[loc.index - 1];
      state.focusAfterRender = neighbour ? neighbour.id : null;
      loc.list.splice(loc.index, 1);
      if (state.selectedId === blockId) state.selectedId = null;
    } else {
      return;
    }
    markDirty(true);
    renderInspector();
    syncCanvasFromServer();
  }

  function selectBlock(blockId) {
    state.selectedId = blockId;
    applySelectionHighlight();
    if (blockId) setActiveTab("block");
    renderInspector();
    renderLayers();
  }

  function applySelectionHighlight() {
    for (const el of canvasRootEl.querySelectorAll(".kp-canvas-block.is-selected")) {
      el.classList.remove("is-selected");
    }
    if (!state.selectedId) return;
    const target = canvasRootEl.querySelector(
      `[data-block-id="${CSS.escape(state.selectedId)}"]`
    );
    if (target) target.classList.add("is-selected");
  }

  function ensureEmptyCanvasPlaceholder() {
    if (state.blocks.length > 0) return;
    canvasRootEl.textContent = "";
    const empty = document.createElement("div");
    empty.className = "kp-canvas-empty";
    empty.textContent =
      labels.empty_canvas || "Drag a component from the left or click one to start building.";
    canvasRootEl.appendChild(empty);
  }

  // ===================== INSPECTOR =====================

  function setActiveTab(tabName) {
    state.activeTab = tabName;
    for (const btn of document.querySelectorAll(".kp-tab-btn")) {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    }
    if (tabBlockEl) tabBlockEl.classList.toggle("kp-hidden", tabName !== "block");
    if (tabLayersEl) tabLayersEl.classList.toggle("kp-hidden", tabName !== "layers");
    if (tabHistoryEl) tabHistoryEl.classList.toggle("kp-hidden", tabName !== "history");
    if (tabPageEl) tabPageEl.classList.toggle("kp-hidden", tabName !== "page");
    if (tabName === "history") loadSnapshots();
  }

  function renderInspector() {
    if (!tabBlockEl) return;
    tabBlockEl.textContent = "";
    if (!state.selectedId) {
      const p = document.createElement("p");
      p.className = "kp-muted";
      p.textContent = labels.select_block || "Select a block on the canvas to edit its properties.";
      tabBlockEl.appendChild(p);
      return;
    }

    const loc = findLocation(state.blocks, state.selectedId);
    if (!loc) {
      state.selectedId = null;
      renderInspector();
      return;
    }

    const blockId = loc.block.id;
    const schema = componentsByType.get(loc.block.type);
    if (!schema) return;

    const title = document.createElement("h3");
    title.className = "kp-inspector-title";
    title.textContent = schema.label;
    tabBlockEl.appendChild(title);

    if (schema.description) {
      const desc = document.createElement("p");
      desc.className = "kp-inspector-desc";
      desc.textContent = schema.description;
      tabBlockEl.appendChild(desc);
    }

    for (const prop of schema.props || []) {
      if (prop.kind === "items") {
        tabBlockEl.appendChild(buildItemsControl(blockId, loc.block.props[prop.name], prop));
      } else {
        tabBlockEl.appendChild(
          buildScalarControl(prop, loc.block.props[prop.name], (nextVal) => {
            const live = findLocation(state.blocks, blockId);
            if (!live) return;
            pushTypingHistory();
            live.block.props[prop.name] = nextVal;
            markDirty(true);
            scheduleSingleBlockRender(blockId);
          })
        );
      }
    }

    const rule = document.createElement("hr");
    rule.className = "kp-inspector-rule";
    tabBlockEl.appendChild(rule);

    const actionsRow = document.createElement("div");
    actionsRow.className = "kp-form-actions";

    const dupBtn = document.createElement("button");
    dupBtn.type = "button";
    dupBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
    dupBtn.textContent = labels.duplicate || "Duplicate";
    dupBtn.addEventListener("click", () => handleBlockAction(blockId, "duplicate"));
    actionsRow.appendChild(dupBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "kp-ui-btn kp-ui-btn-danger kp-ui-btn-sm";
    delBtn.textContent = labels.delete || "Delete";
    delBtn.addEventListener("click", () => handleBlockAction(blockId, "delete"));
    actionsRow.appendChild(delBtn);

    tabBlockEl.appendChild(actionsRow);
    markErrors();
  }

  let activeMediaCallback = null;

  async function openMediaModal(onSelect) {
    if (!mediaModalEl || !mediaModalBodyEl || !urls.media) return;
    activeMediaCallback = onSelect;
    mediaModalEl.classList.remove("kp-hidden");
    mediaModalBodyEl.textContent = labels.uploading || "Loading…";
    try {
      const payload = await getJson(urls.media);
      const items = payload.items || [];
      mediaModalBodyEl.textContent = "";
      if (!items.length) {
        const p = document.createElement("p");
        p.className = "kp-muted";
        p.textContent = labels.no_matches || "No images uploaded yet";
        mediaModalBodyEl.appendChild(p);
        return;
      }
      for (const item of items) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "kp-modal-item";
        const img = document.createElement("img");
        img.src = item.url;
        img.alt = item.alt || item.filename;
        const name = document.createElement("span");
        name.textContent = item.filename;
        btn.appendChild(img);
        btn.appendChild(name);
        btn.addEventListener("click", () => {
          if (activeMediaCallback) activeMediaCallback(item.url);
          closeMediaModal();
        });
        mediaModalBodyEl.appendChild(btn);
      }
    } catch (err) {
      showError(err.message);
      closeMediaModal();
    }
  }

  function closeMediaModal() {
    if (mediaModalEl) mediaModalEl.classList.add("kp-hidden");
    activeMediaCallback = null;
  }

  async function uploadImageFile(file) {
    if (!urls.media_upload) throw new Error("Media upload endpoint is unavailable.");
    const formData = new FormData();
    formData.append("file", file);
    const res = await server.send(urls.media_upload, { method: "POST", body: formData });
    return (await readJson(res)).item;
  }

  function wrapTextareaSelection(ta, before, after, placeholder, onChange) {
    const start = ta.selectionStart || 0;
    const end = ta.selectionEnd || 0;
    const selected = ta.value.slice(start, end) || placeholder;
    ta.value = ta.value.slice(0, start) + before + selected + after + ta.value.slice(end);
    ta.focus();
    ta.setSelectionRange(start + before.length, start + before.length + selected.length);
    onChange(ta.value);
  }

  function buildScalarControl(prop, currentVal, onChange, idSuffix = "", path = "") {
    const group = document.createElement("div");
    group.className = "kp-prop-group";
    // Where the server says a refused value is, such as "stars" or "items.0.url".
    group.dataset.prop = path || prop.name;
    const inputId = idSuffix ? `kp-prop-${prop.name}-${idSuffix}` : `kp-prop-${prop.name}`;

    if (prop.kind === "boolean") {
      const lbl = document.createElement("label");
      lbl.className = "kp-check";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = Boolean(currentVal);
      input.addEventListener("change", () => onChange(input.checked));
      const span = document.createElement("span");
      span.textContent = prop.label;
      lbl.appendChild(input);
      lbl.appendChild(span);
      group.appendChild(lbl);
      return group;
    }

    const lbl = document.createElement("label");
    lbl.setAttribute("for", inputId);
    lbl.textContent = prop.label;
    group.appendChild(lbl);

    if (prop.kind === "richtext") {
      const toolbar = document.createElement("div");
      toolbar.className = "kp-rt-toolbar";
      const ta = document.createElement("textarea");
      ta.id = inputId;
      ta.rows = 6;
      ta.value = currentVal == null ? "" : String(currentVal);
      if (prop.placeholder) ta.placeholder = prop.placeholder;
      ta.addEventListener("input", () => onChange(ta.value));
      const tools = [
        ["B", "**", "**", "bold"],
        ["I", "*", "*", "italic"],
        ["Code", "`", "`", "code"],
        ["Link", "[", "](https://example.com)", "link text"],
        ["List", "\n- ", "", "list item"],
        ["Quote", "\n> ", "", "quote"],
      ];
      for (const [text, pre, post, ph] of tools) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "kp-rt-btn";
        b.textContent = text;
        b.addEventListener("click", () => wrapTextareaSelection(ta, pre, post, ph, onChange));
        toolbar.appendChild(b);
      }
      group.appendChild(toolbar);
      group.appendChild(ta);
      return group;
    }

    if (prop.kind === "textarea") {
      const ta = document.createElement("textarea");
      ta.id = inputId;
      ta.rows = 4;
      ta.value = currentVal == null ? "" : String(currentVal);
      if (prop.placeholder) ta.placeholder = prop.placeholder;
      ta.addEventListener("input", () => onChange(ta.value));
      group.appendChild(ta);
      return group;
    }

    if (prop.kind === "image") {
      const input = document.createElement("input");
      input.id = inputId;
      input.type = "url";
      input.value = currentVal == null ? "" : String(currentVal);
      if (prop.placeholder) input.placeholder = prop.placeholder;
      input.addEventListener("input", () => onChange(input.value));
      group.appendChild(input);

      const row = document.createElement("div");
      row.className = "kp-image-actions";

      const fileInput = document.createElement("input");
      fileInput.type = "file";
      fileInput.accept = "image/png,image/jpeg,image/gif,image/webp";
      fileInput.className = "kp-hidden";

      const uploadBtn = document.createElement("button");
      uploadBtn.type = "button";
      uploadBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
      uploadBtn.textContent = labels.upload_image || "Upload";
      uploadBtn.addEventListener("click", () => fileInput.click());

      fileInput.addEventListener("change", async () => {
        const file = fileInput.files && fileInput.files[0];
        if (!file) return;
        uploadBtn.disabled = true;
        uploadBtn.textContent = labels.uploading || "Uploading…";
        try {
          const item = await uploadImageFile(file);
          input.value = item.url;
          onChange(item.url);
          showError("");
        } catch (err) {
          showError(err.message);
        } finally {
          fileInput.value = "";
          uploadBtn.disabled = false;
          uploadBtn.textContent = labels.upload_image || "Upload";
        }
      });

      const pickBtn = document.createElement("button");
      pickBtn.type = "button";
      pickBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
      pickBtn.textContent = labels.choose_media || "Library";
      pickBtn.addEventListener("click", () => {
        openMediaModal((selectedUrl) => {
          input.value = selectedUrl;
          onChange(selectedUrl);
        });
      });

      row.appendChild(fileInput);
      row.appendChild(uploadBtn);
      row.appendChild(pickBtn);
      group.appendChild(row);
      return group;
    }

    if (prop.kind === "select") {
      const sel = document.createElement("select");
      sel.id = inputId;
      for (const opt of prop.options || []) {
        const option = document.createElement("option");
        option.value = opt.value;
        option.textContent = opt.label;
        if (String(currentVal) === String(opt.value)) option.selected = true;
        sel.appendChild(option);
      }
      sel.addEventListener("change", () => onChange(sel.value));
      group.appendChild(sel);
      return group;
    }

    if (prop.kind === "color") {
      const row = document.createElement("div");
      row.className = "kp-color-row";
      const picker = document.createElement("input");
      picker.type = "color";
      picker.value = /^#[0-9a-fA-F]{6}$/.test(String(currentVal || ""))
        ? String(currentVal)
        : "#2257bf";
      const text = document.createElement("input");
      text.id = inputId;
      text.type = "text";
      text.value = currentVal == null ? "" : String(currentVal);
      text.placeholder = "#2257bf";
      picker.addEventListener("input", () => {
        text.value = picker.value;
        onChange(picker.value);
      });
      text.addEventListener("input", () => {
        if (/^#[0-9a-fA-F]{6}$/.test(text.value)) picker.value = text.value;
        onChange(text.value);
      });
      row.appendChild(picker);
      row.appendChild(text);
      group.appendChild(row);
      return group;
    }

    const listed =
      prop.name === "synced_slug"
        ? choices.synced
        : prop.name === "menu_slug" || prop.name === "bottom_menu_slug"
          ? choices.menus
          : null;
    if (listed) {
      group.appendChild(buildSlugSelect(inputId, currentVal, listed, onChange));
      return group;
    }

    const input = document.createElement("input");
    input.id = inputId;
    input.type = prop.kind === "number" ? "number" : prop.kind === "url" ? "url" : "text";
    if (prop.kind === "number") input.step = "any";
    input.value = currentVal == null ? "" : String(currentVal);
    if (prop.placeholder) input.placeholder = prop.placeholder;
    if (prop.min_value !== undefined) input.min = String(prop.min_value);
    if (prop.max_value !== undefined) input.max = String(prop.max_value);
    input.addEventListener("input", () => {
      if (prop.kind === "number") {
        const raw = input.value.trim();
        if (raw === "") return;
        const parsed = Number(raw);
        if (!Number.isFinite(parsed)) return;
        onChange(parsed);
        return;
      }
      onChange(input.value);
    });
    group.appendChild(input);
    return group;
  }

  // A list to pick from, so that nobody has to type an address name.
  function buildSlugSelect(id, current, listed, onChange) {
    const sel = document.createElement("select");
    sel.id = id;
    const value = current == null ? "" : String(current);
    const add = (slug, text) => {
      const option = document.createElement("option");
      option.value = slug;
      option.textContent = text;
      option.selected = slug === value;
      sel.appendChild(option);
    };
    add("", listed.length ? labels.choose_one || "Choose…" : labels.nothing_to_choose || "None yet");
    for (const item of listed) add(item.slug, item.label);
    if (value && !listed.some((item) => item.slug === value)) {
      add(value, `${value} (${labels.not_found || "not found"})`);
    }
    sel.addEventListener("change", () => onChange(sel.value));
    return sel;
  }

  function buildItemsControl(blockId, initialItems, prop) {
    const wrap = document.createElement("div");
    wrap.className = "kp-prop-group";
    wrap.dataset.prop = prop.name;

    const head = document.createElement("div");
    head.className = "kp-items-head";
    const lbl = document.createElement("label");
    lbl.textContent = prop.label;
    head.appendChild(lbl);

    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
    addBtn.textContent = "+ " + (labels.add_item || "Add item");
    addBtn.addEventListener("click", () => {
      const live = findLocation(state.blocks, blockId);
      if (!live) return;
      pushHistory();
      const freshItem = {};
      const local = ((localDefaults(live.block.type) || {}).items || {})[prop.name] || {};
      for (const field of prop.item_fields || []) {
        freshItem[field.name] = local[field.name] ?? field.default ?? "";
      }
      if (!Array.isArray(live.block.props[prop.name])) live.block.props[prop.name] = [];
      live.block.props[prop.name].push(freshItem);
      markDirty(true);
      renderInspector();
      scheduleSingleBlockRender(blockId);
    });
    head.appendChild(addBtn);
    wrap.appendChild(head);

    const items = Array.isArray(initialItems) ? initialItems : [];
    items.forEach((item, index) => {
      const card = document.createElement("div");
      card.className = "kp-item-card";

      const cardHead = document.createElement("div");
      cardHead.className = "kp-item-card-head";
      const title = document.createElement("span");
      title.textContent = `${labels.item || "Item"} ${index + 1}`;
      cardHead.appendChild(title);

      const btns = document.createElement("div");
      btns.className = "kp-item-card-btns";

      if (index > 0) {
        const up = document.createElement("button");
        up.type = "button";
        up.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
        up.textContent = "↑";
        up.title = labels.move_up || "Move up";
        up.addEventListener("click", () => {
          const live = findLocation(state.blocks, blockId);
          if (!live) return;
          const liveItems = live.block.props[prop.name];
          if (!Array.isArray(liveItems) || index <= 0 || index >= liveItems.length) return;
          pushHistory();
          const [moved] = liveItems.splice(index, 1);
          liveItems.splice(index - 1, 0, moved);
          markDirty(true);
          renderInspector();
          scheduleSingleBlockRender(blockId);
        });
        btns.appendChild(up);
      }

      if (index < items.length - 1) {
        const down = document.createElement("button");
        down.type = "button";
        down.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
        down.textContent = "↓";
        down.title = labels.move_down || "Move down";
        down.addEventListener("click", () => {
          const live = findLocation(state.blocks, blockId);
          if (!live) return;
          const liveItems = live.block.props[prop.name];
          if (!Array.isArray(liveItems) || index < 0 || index >= liveItems.length - 1) return;
          pushHistory();
          const [moved] = liveItems.splice(index, 1);
          liveItems.splice(index + 1, 0, moved);
          markDirty(true);
          renderInspector();
          scheduleSingleBlockRender(blockId);
        });
        btns.appendChild(down);
      }

      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "kp-ui-btn kp-ui-btn-danger kp-ui-btn-sm";
      rm.textContent = "×";
      rm.title = labels.remove || "Remove";
      rm.addEventListener("click", () => {
        const live = findLocation(state.blocks, blockId);
        if (!live) return;
        const liveItems = live.block.props[prop.name];
        if (!Array.isArray(liveItems) || index < 0 || index >= liveItems.length) return;
        pushHistory();
        liveItems.splice(index, 1);
        markDirty(true);
        renderInspector();
        scheduleSingleBlockRender(blockId);
      });
      btns.appendChild(rm);

      cardHead.appendChild(btns);
      card.appendChild(cardHead);

      for (const field of prop.item_fields || []) {
        card.appendChild(
          buildScalarControl(
            field,
            item[field.name],
            (nextVal) => {
              const live = findLocation(state.blocks, blockId);
              if (!live) return;
              const liveItems = live.block.props[prop.name];
              if (!Array.isArray(liveItems) || !liveItems[index]) return;
              pushTypingHistory();
              liveItems[index][field.name] = nextVal;
              markDirty(true);
              scheduleSingleBlockRender(blockId);
            },
            `${prop.name}-${index}`,
            `${prop.name}.${index}.${field.name}`
          )
        );
      }

      wrap.appendChild(card);
    });

    return wrap;
  }

  // ===================== LAYERS TREE =====================

  function renderLayers() {
    if (!tabLayersEl) return;
    tabLayersEl.textContent = "";
    if (state.blocks.length === 0) {
      const p = document.createElement("p");
      p.className = "kp-muted";
      p.textContent = labels.layers_empty || "No blocks yet";
      tabLayersEl.appendChild(p);
      return;
    }
    tabLayersEl.appendChild(buildLayerList(state.blocks));
  }

  function buildLayerList(blocks) {
    const ul = document.createElement("ul");
    ul.className = "kp-layers-list";
    for (const blk of blocks) {
      const li = document.createElement("li");
      const schema = componentsByType.get(blk.type);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "kp-layer-btn" + (blk.id === state.selectedId ? " is-selected" : "");
      btn.textContent = schema ? schema.label : blk.type;
      btn.addEventListener("click", () => selectBlock(blk.id));
      li.appendChild(btn);

      if (schema && schema.slots && schema.slots.length > 0 && blk.slots) {
        for (const slot of schema.slots) {
          const children = blk.slots[slot.name] || [];
          if (children.length === 0) continue;
          const slotLbl = document.createElement("div");
          slotLbl.className = "kp-layer-slot-label";
          slotLbl.textContent = slot.label;
          li.appendChild(slotLbl);
          li.appendChild(buildLayerList(children));
        }
      }
      ul.appendChild(li);
    }
    return ul;
  }

  // ===================== TOOLBAR & SHORTCUTS =====================

  // Fills ``choices`` and draws the settings again, unless someone is typing in them.
  async function loadChoices(kind, url, label) {
    if (!url) return;
    try {
      const items = [];
      let page = 0;
      let last = 1;
      // Every page of the list: what is left out could not be picked at all.
      while (page < last) {
        page += 1;
        const payload = await getJson(`${url}?page=${page}`);
        items.push(...(payload.items || []));
        last = payload.last_page || 1;
      }
      // One entry for each address name, named in the page's language if it has that one.
      const bySlug = new Map();
      for (const item of items) {
        if (!bySlug.has(item.slug) || item.locale === state.page.locale) {
          bySlug.set(item.slug, { slug: item.slug, label: label(item) });
        }
      }
      choices[kind] = [...bySlug.values()];
      if (!document.getElementById("kp-inspector").contains(document.activeElement)) {
        renderInspector();
      }
    } catch (_err) {
      // The field stays a text box.
    }
  }

  async function generateSharePreview() {
    if (!urls.share_preview || !sharePreviewBtn) return;
    sharePreviewBtn.disabled = true;
    try {
      if (state.dirty) {
        const ok = await savePage();
        if (!ok) return;
      }
      const payload = await apiJson(urls.share_preview, "POST", { hours: 48 });
      if (sharePreviewOutput && payload.url) {
        sharePreviewOutput.value = payload.url;
        sharePreviewOutput.classList.remove("kp-hidden");
        sharePreviewOutput.select();
      }
      if (navigator.clipboard && payload.url) {
        await navigator.clipboard.writeText(payload.url).catch(() => {});
      }
      if (saveStateEl && !state.dirty) {
        saveStateEl.textContent = labels.share_copied || "Preview link copied";
      }
      showError("");
    } catch (err) {
      showError(err.message);
    } finally {
      sharePreviewBtn.disabled = false;
    }
  }

  function copySelectedBlock() {
    if (!state.selectedId) return;
    const loc = findLocation(state.blocks, state.selectedId);
    if (!loc) return;
    try {
      window.localStorage.setItem("kp_clipboard_block", JSON.stringify(loc.block));
      if (saveStateEl && !state.dirty) {
        saveStateEl.textContent = labels.block_copied || "Block copied";
      }
    } catch (_err) {
      // Ignore storage quota / private mode errors.
    }
  }

  function pasteCopiedBlock() {
    let raw = null;
    try {
      raw = window.localStorage.getItem("kp_clipboard_block");
    } catch (_err) {
      return;
    }
    if (!raw) return;
    let parsed = null;
    try {
      parsed = JSON.parse(raw);
    } catch (_err) {
      return;
    }
    if (!parsed || typeof parsed.type !== "string" || !componentsByType.has(parsed.type)) return;
    pushHistory();
    const fresh = cloneWithFreshIds(parsed);
    const loc = state.selectedId ? findLocation(state.blocks, state.selectedId) : null;
    if (loc) {
      loc.list.splice(loc.index + 1, 0, fresh);
    } else {
      state.blocks.push(fresh);
    }
    state.selectedId = fresh.id;
    markDirty(true);
    renderInspector();
    syncCanvasFromServer();
  }

  function bindToolbarAndSettings() {
    if (paletteSearchEl) {
      paletteSearchEl.addEventListener("input", () => renderPalette(paletteSearchEl.value));
    }

    if (mediaModalCloseBtn) {
      mediaModalCloseBtn.addEventListener("click", closeMediaModal);
    }
    if (mediaModalEl) {
      mediaModalEl.addEventListener("click", (ev) => {
        if (ev.target === mediaModalEl) closeMediaModal();
      });
    }

    for (const btn of document.querySelectorAll("[data-viewport]")) {
      btn.addEventListener("click", () => {
        const vp = btn.dataset.viewport;
        if (canvasStageEl) canvasStageEl.dataset.viewport = vp;
        for (const other of document.querySelectorAll("[data-viewport]")) {
          other.classList.toggle("is-active", other === btn);
        }
      });
    }

    for (const btn of document.querySelectorAll("button[data-panel-toggle]")) {
      btn.addEventListener("click", () => {
        const panel = btn.dataset.panelToggle;
        const attr = panel === "palette" ? "hidePalette" : "hideInspector";
        const hidden = editorEl.dataset[attr] !== "true";
        editorEl.dataset[attr] = hidden ? "true" : "false";
        btn.classList.toggle("is-active", !hidden);
        btn.setAttribute("aria-pressed", hidden ? "false" : "true");
      });
    }

    for (const tabBtn of document.querySelectorAll(".kp-tab-btn")) {
      tabBtn.addEventListener("click", () => setActiveTab(tabBtn.dataset.tab));
    }

    if (undoBtn) {
      undoBtn.addEventListener("click", () => {
        if (state.history.length === 0) return;
        state.future.push(deepClone(state.blocks));
        state.blocks = state.history.pop();
        resetTypingHistory();
        updateHistoryButtons();
        markDirty(true);
        renderInspector();
        syncCanvasFromServer();
      });
    }

    if (redoBtn) {
      redoBtn.addEventListener("click", () => {
        if (state.future.length === 0) return;
        state.history.push(deepClone(state.blocks));
        state.blocks = state.future.pop();
        resetTypingHistory();
        updateHistoryButtons();
        markDirty(true);
        renderInspector();
        syncCanvasFromServer();
      });
    }

    if (saveBtn) saveBtn.addEventListener("click", () => savePage());
    if (publishBtn) publishBtn.addEventListener("click", () => togglePublish());
    if (unpublishBtn) unpublishBtn.addEventListener("click", () => unpublishPage());
    if (snapshotBtn) snapshotBtn.addEventListener("click", () => createManualSnapshot());
    if (sharePreviewBtn) sharePreviewBtn.addEventListener("click", () => generateSharePreview());

    if (pageTitleInput) {
      pageTitleInput.addEventListener("input", () => {
        state.page.title = pageTitleInput.value;
        if (toolbarTitleEl) toolbarTitleEl.textContent = state.page.title;
        markDirty(true);
      });
    }

    if (pageSlugInput) {
      pageSlugInput.addEventListener("input", () => {
        state.page.slug = pageSlugInput.value;
        if (toolbarSlugEl) toolbarSlugEl.textContent = "/" + state.page.slug;
        markDirty(true);
      });
    }

    if (pageLocaleInput) {
      pageLocaleInput.addEventListener("input", () => {
        state.page.locale = pageLocaleInput.value;
        markDirty(true);
      });
      // Blocks can show different things in each language.
      pageLocaleInput.addEventListener("change", syncCanvasFromServer);
    }

    if (pageDescInput) {
      pageDescInput.addEventListener("input", () => {
        state.page.description = pageDescInput.value;
        markDirty(true);
      });
    }

    if (pageOgImageInput) {
      pageOgImageInput.addEventListener("input", () => {
        state.page.og_image = pageOgImageInput.value;
        markDirty(true);
      });
    }

    if (pageCanonicalInput) {
      pageCanonicalInput.addEventListener("input", () => {
        state.page.canonical_url = pageCanonicalInput.value;
        markDirty(true);
      });
    }

    if (pageNoindexInput) {
      pageNoindexInput.addEventListener("change", () => {
        state.page.noindex = pageNoindexInput.checked;
        markDirty(true);
      });
    }

    if (pageHomepageInput) {
      pageHomepageInput.addEventListener("change", () => {
        state.page.is_homepage = pageHomepageInput.checked;
        markDirty(true);
      });
    }

    if (pageHeaderSelect) {
      pageHeaderSelect.addEventListener("change", () => {
        state.page.header_slug = pageHeaderSelect.value;
        markDirty(true);
      });
    }

    if (pageFooterSelect) {
      pageFooterSelect.addEventListener("change", () => {
        state.page.footer_slug = pageFooterSelect.value;
        markDirty(true);
      });
    }

    if (chromeDefaultInput) {
      chromeDefaultInput.addEventListener("change", () => {
        state.page.is_default = chromeDefaultInput.checked;
        markDirty(true);
      });
    }

    if (pagePublishAtInput) {
      pagePublishAtInput.addEventListener("change", () => {
        state.page.publish_at = fromLocalInput(pagePublishAtInput.value);
        markDirty(true);
      });
    }

    if (pageUnpublishAtInput) {
      pageUnpublishAtInput.addEventListener("change", () => {
        state.page.unpublish_at = fromLocalInput(pageUnpublishAtInput.value);
        markDirty(true);
      });
    }

    if (deletePageForm) {
      deletePageForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!window.confirm(labels.confirm_delete_page || "Delete this page permanently?")) return;
        try {
          // A form refused because the session ended would take the unsaved work with it.
          if (!(await server.renew())) {
            showSessionBanner(true);
            return;
          }
        } catch (err) {
          showError(err.message);
          return;
        }
        state.dirty = false;
        draft.clear();
        deletePageForm.submit();
      });
    }

    if (sessionRetryBtn) sessionRetryBtn.addEventListener("click", () => retryAfterSignIn());
    for (const btn of document.querySelectorAll("button[data-drawer]")) {
      btn.addEventListener("click", () => {
        openDrawer(editorEl.dataset.drawer === btn.dataset.drawer ? "" : btn.dataset.drawer);
      });
    }
    for (const btn of document.querySelectorAll("[data-drawer-close]")) {
      btn.addEventListener("click", () => openDrawer(""));
    }
    window.addEventListener("pagehide", () => draft.flush());

    // Warn before leaving the Studio with unsaved edits.
    if (typeof window.addEventListener === "function") {
      window.addEventListener("beforeunload", (ev) => {
        if (!state.dirty) return;
        draft.flush();
        ev.preventDefault();
        ev.returnValue = labels.leave_warning || "You have unsaved changes.";
      });
    }

    document.addEventListener("keydown", (ev) => {
      // Locked while restoring, and behind the question about unsaved changes.
      // Other keys stay native, so that the question can be answered with the keyboard.
      if (editorEl && editorEl.inert) {
        if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "s") ev.preventDefault();
        return;
      }
      const mod = ev.metaKey || ev.ctrlKey;
      if (mod && ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        savePage();
        return;
      }
      if (ev.key === "Escape" && mediaModalEl && !mediaModalEl.classList.contains("kp-hidden")) {
        closeMediaModal();
        return;
      }
      const inField =
        ev.target &&
        (["INPUT", "TEXTAREA", "SELECT"].includes(ev.target.tagName) || ev.target.isContentEditable);
      if (inField) return;

      // Shortcuts act on the block that has the focus, not on one selected earlier.
      const holder = ev.target.closest ? ev.target.closest(".kp-canvas-block") : null;
      const focused = holder ? holder.dataset.blockId : null;
      const moving = ["Tab", "Shift", "Control", "Meta", "Alt", "Escape"].includes(ev.key);
      if (focused && focused !== state.selectedId && !moving) selectBlock(focused);

      if (ev.key === "Escape") {
        openDrawer("");
        selectBlock(null);
        return;
      }

      if (mod && ev.key.toLowerCase() === "z") {
        ev.preventDefault();
        if (ev.shiftKey) {
          if (redoBtn && !redoBtn.disabled) redoBtn.click();
        } else if (undoBtn && !undoBtn.disabled) {
          undoBtn.click();
        }
        return;
      }
      if (mod && ev.key.toLowerCase() === "d" && state.selectedId) {
        ev.preventDefault();
        handleBlockAction(state.selectedId, "duplicate");
        return;
      }
      if (mod && ev.key.toLowerCase() === "c" && state.selectedId) {
        ev.preventDefault();
        copySelectedBlock();
        return;
      }
      if (mod && ev.key.toLowerCase() === "v") {
        ev.preventDefault();
        pasteCopiedBlock();
        return;
      }
      // Only on the canvas (or with nothing focused), never from a toolbar button.
      const onCanvas =
        ev.target === document.body ||
        Boolean(canvasRootEl.contains && canvasRootEl.contains(ev.target));
      if ((ev.key === "Delete" || ev.key === "Backspace") && state.selectedId && onCanvas) {
        ev.preventDefault();
        handleBlockAction(state.selectedId, "delete");
        return;
      }
      if (ev.altKey && ev.key === "ArrowUp" && state.selectedId) {
        ev.preventDefault();
        handleBlockAction(state.selectedId, "move-up");
        return;
      }
      if (ev.altKey && ev.key === "ArrowDown" && state.selectedId) {
        ev.preventDefault();
        handleBlockAction(state.selectedId, "move-down");
      }
    });
  }

  // ===================== SNAPSHOT HISTORY =====================

  function refreshHistoryIfVisible() {
    if (state.activeTab === "history") loadSnapshots();
  }

  function formatTimestamp(iso) {
    if (!iso) return "";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  }

  async function loadSnapshots() {
    if (!historyListEl || !urls.snapshots) return;
    try {
      const payload = await getJson(urls.snapshots);
      renderSnapshots(payload.snapshots || []);
    } catch (err) {
      showError(err.message);
    }
  }

  function renderSnapshots(items) {
    if (!historyListEl) return;
    historyListEl.textContent = "";
    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "kp-muted";
      empty.textContent =
        labels.history_empty || "No snapshots yet. Every save, publish, and import creates one.";
      historyListEl.appendChild(empty);
      return;
    }

    for (const snap of items) {
      const card = document.createElement("div");
      card.className = "kp-history-item";

      const head = document.createElement("div");
      head.className = "kp-history-head";

      const reason = document.createElement("span");
      reason.className = "kp-history-reason";
      reason.textContent = `#${snap.id} · ${snap.reason_label || snap.reason}`;
      head.appendChild(reason);

      const btns = document.createElement("div");
      btns.className = "kp-history-btns";

      if (snap.preview_url) {
        const previewLink = document.createElement("a");
        previewLink.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
        previewLink.href = snap.preview_url;
        previewLink.target = "_blank";
        previewLink.rel = "noopener";
        previewLink.textContent = labels.preview || "Preview";
        btns.appendChild(previewLink);
      }

      const restoreBtn = document.createElement("button");
      restoreBtn.type = "button";
      restoreBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
      restoreBtn.textContent = labels.restore || "Restore";
      restoreBtn.addEventListener("click", () => restoreFromSnapshot(snap, restoreBtn));
      btns.appendChild(restoreBtn);

      head.appendChild(btns);
      card.appendChild(head);

      const meta = document.createElement("div");
      meta.className = "kp-history-meta";
      const statusLabel = snap.status === "published"
        ? labels.published || "Published"
        : labels.draft || "Draft";
      meta.textContent =
        `${formatTimestamp(snap.created_at)} · ${statusLabel} · ${snap.block_count} ${labels.blocks_label || "blocks"}`;
      card.appendChild(meta);

      if (snap.note) {
        const noteEl = document.createElement("div");
        noteEl.className = "kp-history-note";
        noteEl.textContent = snap.note;
        card.appendChild(noteEl);
      }

      historyListEl.appendChild(card);
    }
  }

  async function createManualSnapshot() {
    if (!urls.create_snapshot || !snapshotBtn) return;
    snapshotBtn.disabled = true;
    try {
      const note = snapshotNoteInput ? snapshotNoteInput.value.trim() : "";
      await apiJson(urls.create_snapshot, "POST", { note });
      if (snapshotNoteInput) snapshotNoteInput.value = "";
      if (saveStateEl && !state.dirty) {
        saveStateEl.textContent = labels.snapshot_saved || "Snapshot saved";
      }
      await loadSnapshots();
      showError("");
    } catch (err) {
      showError(err.message);
    } finally {
      snapshotBtn.disabled = false;
    }
  }

  async function restoreFromSnapshot(snap, btn) {
    if (!snap.restore_url) return;
    const msg =
      snap.restore_confirm ||
      labels.confirm_restore ||
      "Restore this snapshot? Your current page state will be snapshotted first.";
    if (!window.confirm(msg)) return;
    // Restoring replaces everything on screen: nothing may be edited until it is done.
    if (editorEl) editorEl.inert = true;
    try {
      // Save first, so that the snapshot of the current state holds the latest edits.
      // A save already on its way must answer before the restore replaces the version.
      if (pendingSave) await pendingSave;
      if (state.dirty && !(await savePage())) return;
      await applySnapshot(snap, btn);
    } finally {
      if (editorEl) editorEl.inert = false;
    }
  }

  async function applySnapshot(snap, btn) {
    btn.disabled = true;
    btn.textContent = labels.restoring || "Restoring…";
    try {
      cancelPendingBlockRender();
      state.renderSeq += 1;
      const payload = await apiJson(snap.restore_url, "POST", {});
      cancelPendingBlockRender();
      state.renderSeq += 1;
      state.editSeq += 1;
      state.page.title = payload.title;
      state.page.slug = payload.slug;
      const oldLocale = state.page.locale;
      state.page.locale = payload.locale || state.page.locale;
      state.page.description = payload.description || "";
      state.page.og_image = payload.og_image || "";
      state.page.canonical_url = payload.canonical_url || "";
      state.page.noindex = Boolean(payload.noindex);
      state.page.is_homepage = Boolean(payload.is_homepage);
      if (payload.header_slug !== undefined) {
        state.page.header_slug = payload.header_slug || "__default__";
      }
      if (payload.footer_slug !== undefined) {
        state.page.footer_slug = payload.footer_slug || "__default__";
      }
      state.page.status = payload.status;
      state.page.is_published = Boolean(payload.is_published);
      state.page.has_unpublished_changes = Boolean(payload.has_unpublished_changes);
      if (payload.publish_at !== undefined) state.page.publish_at = payload.publish_at || "";
      if (payload.unpublish_at !== undefined) state.page.unpublish_at = payload.unpublish_at || "";
      if (payload.version !== undefined) state.page.version = toVersion(payload.version);
      state.page.public_url = payload.public_url || null;
      state.blocks = payload.blocks || [];
      state.selectedId = null;
      state.history = [];
      state.future = [];
      resetTypingHistory();
      updateHistoryButtons();

      drawCanvas(payload.html);
      setErrors([]);
      state.canvasStale = false;

      renderInspector();
      renderLayers();
      syncPageMetaUI();
      markDirty(false);
      if (state.page.locale !== oldLocale) syncCanvasFromServer();
      if (saveStateEl) {
        saveStateEl.textContent =
          (payload.has_unpublished_changes && labels.restored_unpublished) ||
          (!payload.is_published && labels.restored_draft) ||
          labels.restored ||
          "Restored from snapshot";
      }
      await loadSnapshots();
      showError("");
    } catch (err) {
      showError(err.message);
      btn.disabled = false;
      btn.textContent = labels.restore || "Restore";
    }
  }

  // ===================== UNSAVED DRAFT =====================

  function offerDraft() {
    const found = draft.read();
    if (!found || !draftModalEl) return;
    const same =
      JSON.stringify(found.blocks) === JSON.stringify(state.blocks) &&
      DRAFT_FIELDS.every((name) => found.page[name] === state.page[name]);
    if (same) {
      draft.clear();
      return;
    }
    const when = formatTimestamp(new Date(found.time).toISOString());
    draftMessageEl.textContent = (labels.draft_found || "Unsaved changes from {time}.").replace(
      "{time}",
      when
    );
    if (String(found.version) !== String(state.page.version)) {
      draftStaleEl.textContent = labels.draft_stale || "";
      draftStaleEl.classList.remove("kp-hidden");
    }
    const close = () => {
      draftModalEl.classList.add("kp-hidden");
      editorEl.inert = false;
    };
    draftRestoreBtn.addEventListener("click", () => {
      close();
      pushHistory();
      for (const name of DRAFT_FIELDS) {
        if (found.page[name] !== undefined) state.page[name] = found.page[name];
      }
      state.blocks = found.blocks;
      markDirty(true);
      syncPageMetaUI();
      renderInspector();
      renderLayers();
      syncCanvasFromServer();
    });
    draftDiscardBtn.addEventListener("click", () => {
      close();
      draft.clear();
    });
    editorEl.inert = true;
    draftModalEl.classList.remove("kp-hidden");
    draftRestoreBtn.focus();
  }

  // ===================== BOOTSTRAP =====================

  renderPalette();
  bindCanvasEvents();
  bindToolbarAndSettings();
  ensureEmptyCanvasPlaceholder();
  renderInspector();
  renderLayers();
  updateHistoryButtons();
  const zoneEl = document.getElementById("kp-time-zone");
  if (zoneEl) zoneEl.textContent = `${labels.time_zone || "Times are in"} ${timeZone}`;
  syncPageMetaUI();
  loadChoices("synced", urls.synced_blocks, (item) => item.name);
  loadChoices("menus", urls.menus, (item) => item.name);
  offerDraft();
})();
