/* karu-pages structured 2-level navigation menu editor (zero build, strict CSP compatible). */
(() => {
  "use strict";

  const bootEl = document.getElementById("kp-menu-bootstrap");
  if (!bootEl) return;

  const data = JSON.parse(bootEl.textContent || "{}");
  const labels = data.labels || {};
  const urls = data.urls || {};
  const pages = Array.isArray(data.pages) ? data.pages : [];

  const csrfToken =
    (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  const state = {
    menu: {
      id: data.menu.id,
      name: data.menu.name || "",
      slug: data.menu.slug || "",
      locale: data.menu.locale || "en",
      description: data.menu.description || "",
    },
    items: clone(data.menu.items || []),
    dirty: false,
    saving: false,
  };

  const headingEl = document.getElementById("kp-menu-heading");
  const saveStateEl = document.getElementById("kp-menu-save-state");
  const saveBtn = document.getElementById("kp-menu-save-btn");
  const errorEl = document.getElementById("kp-menu-error");
  const nameInput = document.getElementById("kp-menu-name");
  const slugInput = document.getElementById("kp-menu-slug");
  const localeInput = document.getElementById("kp-menu-locale");
  const descInput = document.getElementById("kp-menu-description");
  const addBtn = document.getElementById("kp-menu-add-btn");
  const listEl = document.getElementById("kp-menu-items-list");

  function clone(val) {
    return JSON.parse(JSON.stringify(val));
  }

  function newId() {
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      const bytes = new Uint8Array(4);
      window.crypto.getRandomValues(bytes);
      return "nav_" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    }
    return "nav_" + Date.now().toString(16);
  }

  function blankItem() {
    return {
      id: newId(),
      label: "",
      kind: "url",
      url: "/",
      page_slug: "",
      target: "",
      children: [],
    };
  }

  function setDirty(flag) {
    state.dirty = Boolean(flag);
    if (!saveStateEl) return;
    saveStateEl.classList.remove("is-error");
    if (state.saving) {
      saveStateEl.textContent = labels.saving || "Saving…";
    } else if (state.dirty) {
      saveStateEl.textContent = labels.unsaved || "Unsaved changes";
    } else {
      saveStateEl.textContent = labels.saved || "Saved";
    }
  }

  function showError(msg) {
    if (!errorEl) return;
    if (!msg) {
      errorEl.textContent = "";
      errorEl.classList.add("kp-hidden");
    } else {
      errorEl.textContent = msg;
      errorEl.classList.remove("kp-hidden");
    }
  }

  // A labelled field of a link, with room below it for what is wrong.
  function addField(wrap, label, control, field, item) {
    const error = document.createElement("p");
    error.className = "kp-field-error";
    error.id = `kp-${field}-error-${item.id}`;
    control.id = `kp-${field}-${item.id}`;
    label.htmlFor = control.id;
    control.setAttribute("aria-describedby", error.id);
    const clear = () => {
      control.removeAttribute("aria-invalid");
      error.textContent = "";
    };
    control.addEventListener("input", clear);
    control.addEventListener("change", clear);
    wrap.append(label, control, error);
  }

  function renderItemRow(item, list, idx, depth) {
    const card = document.createElement("div");
    card.className = depth === 0 ? "kp-menu-item-card" : "kp-menu-child-card";

    const row = document.createElement("div");
    row.className = "kp-menu-item-row";

    const labelWrap = document.createElement("div");
    labelWrap.className = "kp-menu-field";
    const lbl = document.createElement("label");
    lbl.textContent = labels.label || "Label";
    const labelInput = document.createElement("input");
    labelInput.type = "text";
    labelInput.maxLength = 120;
    labelInput.placeholder = labels.label_example || "e.g. Pricing";
    labelInput.value = item.label || "";
    labelInput.addEventListener("input", () => {
      item.label = labelInput.value;
      setDirty(true);
    });
    addField(labelWrap, lbl, labelInput, "label", item);

    const kindWrap = document.createElement("div");
    kindWrap.className = "kp-menu-field";
    const kindLbl = document.createElement("label");
    kindLbl.textContent = labels.link_type || "Link target";
    const kindSelect = document.createElement("select");
    const optUrl = document.createElement("option");
    optUrl.value = "url";
    optUrl.textContent = labels.type_url || "Custom URL";
    const optPage = document.createElement("option");
    optPage.value = "page";
    optPage.textContent = labels.type_page || "Published page";
    kindSelect.append(optUrl, optPage);
    kindSelect.value = item.kind === "page" ? "page" : "url";
    kindSelect.addEventListener("change", () => {
      item.kind = kindSelect.value;
      if (item.kind === "page" && !item.page_slug && pages.length) {
        item.page_slug = pages[0].slug;
        if (!item.label) item.label = pages[0].title;
      }
      setDirty(true);
      renderList();
    });
    addField(kindWrap, kindLbl, kindSelect, "kind", item);

    const destWrap = document.createElement("div");
    destWrap.className = "kp-menu-field kp-menu-field-wide";
    const destLbl = document.createElement("label");
    if (item.kind === "page") {
      destLbl.textContent = labels.page || "Page";
      const pageSelect = document.createElement("select");
      const blankOpt = document.createElement("option");
      blankOpt.value = "";
      blankOpt.textContent = labels.select_page || "Choose a page…";
      pageSelect.appendChild(blankOpt);
      for (const p of pages) {
        const opt = document.createElement("option");
        opt.value = p.slug;
        const suffix = p.status !== "published" ? ` (${labels.draft || "draft"})` : "";
        opt.textContent = `${p.title} — /${p.slug} [${p.locale}]${suffix}`;
        pageSelect.appendChild(opt);
      }
      if (item.page_slug && !pages.some((p) => p.slug === item.page_slug)) {
        const customOpt = document.createElement("option");
        customOpt.value = item.page_slug;
        customOpt.textContent = `/${item.page_slug}`;
        pageSelect.appendChild(customOpt);
      }
      pageSelect.value = item.page_slug || "";
      pageSelect.addEventListener("change", () => {
        item.page_slug = pageSelect.value;
        if (!item.label && item.page_slug) {
          const match = pages.find((p) => p.slug === item.page_slug);
          if (match) {
            item.label = match.title;
            labelInput.value = match.title;
            labelInput.dispatchEvent(new Event("input"));
          }
        }
        setDirty(true);
      });
      addField(destWrap, destLbl, pageSelect, "page_slug", item);
    } else {
      destLbl.textContent = labels.url || "URL";
      const urlInput = document.createElement("input");
      urlInput.type = "text";
      urlInput.maxLength = 500;
      urlInput.placeholder = "/about or https://…";
      urlInput.value = item.url || "";
      urlInput.addEventListener("input", () => {
        item.url = urlInput.value;
        setDirty(true);
      });
      addField(destWrap, destLbl, urlInput, "url", item);
    }

    row.append(labelWrap, kindWrap, destWrap);

    const bar = document.createElement("div");
    bar.className = "kp-menu-item-bar";

    const tabLabel = document.createElement("label");
    tabLabel.className = "kp-check kp-menu-check";
    const tabInput = document.createElement("input");
    tabInput.type = "checkbox";
    tabInput.checked = item.target === "_blank";
    tabInput.addEventListener("change", () => {
      item.target = tabInput.checked ? "_blank" : "";
      setDirty(true);
    });
    const tabText = document.createElement("span");
    tabText.textContent = labels.new_tab || "Open in new tab";
    tabLabel.append(tabInput, tabText);

    const actions = document.createElement("div");
    actions.className = "kp-menu-item-actions";

    if (depth === 0) {
      const addChildBtn = document.createElement("button");
      addChildBtn.type = "button";
      addChildBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
      addChildBtn.textContent = labels.add_sublink || "+ Sublink";
      addChildBtn.addEventListener("click", () => {
        if (!Array.isArray(item.children)) item.children = [];
        item.children.push(blankItem());
        setDirty(true);
        renderList();
      });
      actions.appendChild(addChildBtn);
    }

    const upBtn = document.createElement("button");
    upBtn.type = "button";
    upBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
    upBtn.textContent = "↑";
    upBtn.title = labels.move_up || "Move up";
    upBtn.disabled = idx === 0;
    upBtn.addEventListener("click", () => {
      if (idx <= 0) return;
      const [moved] = list.splice(idx, 1);
      list.splice(idx - 1, 0, moved);
      setDirty(true);
      renderList();
    });

    const downBtn = document.createElement("button");
    downBtn.type = "button";
    downBtn.className = "kp-ui-btn kp-ui-btn-ghost kp-ui-btn-sm";
    downBtn.textContent = "↓";
    downBtn.title = labels.move_down || "Move down";
    downBtn.disabled = idx >= list.length - 1;
    downBtn.addEventListener("click", () => {
      if (idx >= list.length - 1) return;
      const [moved] = list.splice(idx, 1);
      list.splice(idx + 1, 0, moved);
      setDirty(true);
      renderList();
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "kp-ui-btn kp-ui-btn-danger kp-ui-btn-sm";
    delBtn.textContent = labels.remove || "Remove";
    delBtn.addEventListener("click", () => {
      list.splice(idx, 1);
      setDirty(true);
      renderList();
    });

    actions.append(upBtn, downBtn, delBtn);
    bar.append(tabLabel, actions);
    card.append(row, bar);

    if (depth === 0 && Array.isArray(item.children) && item.children.length > 0) {
      const childWrap = document.createElement("div");
      childWrap.className = "kp-menu-children";
      item.children.forEach((child, cIdx) => {
        childWrap.appendChild(renderItemRow(child, item.children, cIdx, 1));
      });
      card.appendChild(childWrap);
    }

    return card;
  }

  function renderList() {
    if (!listEl) return;
    listEl.textContent = "";
    if (!state.items.length) {
      const empty = document.createElement("p");
      empty.className = "kp-muted";
      empty.textContent =
        labels.empty || "No links yet. Add a top-level link to start building this menu.";
      listEl.appendChild(empty);
      return;
    }
    state.items.forEach((item, idx) => {
      listEl.appendChild(renderItemRow(item, state.items, idx, 0));
    });
  }

  // Say at a field what is wrong with it.
  function markField(field, item, message) {
    const input = document.getElementById(`kp-${field}-${item.id}`);
    if (!input) return null;
    input.setAttribute("aria-invalid", "true");
    document.getElementById(`kp-${field}-error-${item.id}`).textContent = message;
    return input;
  }

  // Mark every link without a label where it is, and say whether there was one.
  function markMissingLabels() {
    const all = state.items.flatMap((item) => [item, ...(item.children || [])]);
    const missing = all.filter((item) => !(item.label || "").trim());
    const message = labels.label_required || "Give this link a label.";
    const marked = missing.map((item) => markField("label", item, message));
    if (marked[0]) marked[0].focus();
    return missing.length > 0;
  }

  // Mark the field the server refused, named like "items.2.children.0.url".
  function markRefused(sent, path, message) {
    const match = /^items\.(\d+)(?:\.children\.(\d+))?\.(\w+)$/.exec(path || "");
    if (!match) return;
    let item = sent[match[1]];
    if (item && match[2] !== undefined) item = (item.children || [])[match[2]];
    const input = item && markField(match[3], item, message);
    if (input) input.focus();
  }

  async function saveMenu() {
    if (state.saving) return;
    showError("");
    if (markMissingLabels()) {
      if (saveStateEl) {
        saveStateEl.textContent = labels.save_failed || "Could not save changes";
        saveStateEl.classList.add("is-error");
      }
      return;
    }
    for (const input of listEl.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
    for (const note of listEl.querySelectorAll(".kp-field-error")) note.textContent = "";
    state.saving = true;
    setDirty(state.dirty);
    showError("");
    // The list as sent: links can be moved while the request is on its way.
    const sent = state.items.map((item) => ({ ...item, children: [...(item.children || [])] }));
    try {
      const res = await fetch(urls.save, {
        method: "PUT",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-CSRF-TOKEN": csrfToken,
        },
        body: JSON.stringify({
          name: state.menu.name,
          slug: state.menu.slug,
          locale: state.menu.locale,
          description: state.menu.description,
          items: state.items,
        }),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok) {
        markRefused(sent, payload.field, payload.error);
        throw new Error(payload.error || labels.save_failed || "Could not save changes");
      }
      state.menu.name = payload.name || state.menu.name;
      state.menu.slug = payload.slug || state.menu.slug;
      state.menu.locale = payload.locale || state.menu.locale;
      state.menu.description = payload.description || "";
      state.items = Array.isArray(payload.items) ? payload.items : state.items;
      if (headingEl) headingEl.textContent = state.menu.name;
      if (nameInput) nameInput.value = state.menu.name;
      if (slugInput) slugInput.value = state.menu.slug;
      if (localeInput) localeInput.value = state.menu.locale;
      if (descInput) descInput.value = state.menu.description;
      state.saving = false;
      setDirty(false);
      renderList();
    } catch (err) {
      state.saving = false;
      if (saveStateEl) {
        saveStateEl.textContent = labels.save_failed || "Could not save changes";
        saveStateEl.classList.add("is-error");
      }
      showError(err.message);
    }
  }

  if (nameInput) {
    nameInput.addEventListener("input", () => {
      state.menu.name = nameInput.value;
      if (headingEl) headingEl.textContent = state.menu.name;
      setDirty(true);
    });
  }
  if (slugInput) {
    slugInput.addEventListener("input", () => {
      state.menu.slug = slugInput.value;
      setDirty(true);
    });
  }
  if (localeInput) {
    localeInput.addEventListener("input", () => {
      state.menu.locale = localeInput.value;
      setDirty(true);
    });
  }
  if (descInput) {
    descInput.addEventListener("input", () => {
      state.menu.description = descInput.value;
      setDirty(true);
    });
  }
  if (addBtn) {
    addBtn.addEventListener("click", () => {
      state.items.push(blankItem());
      setDirty(true);
      renderList();
    });
  }
  if (saveBtn) {
    saveBtn.addEventListener("click", () => saveMenu());
  }
  document.addEventListener("keydown", (ev) => {
    if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      saveMenu();
    }
  });

  renderList();
  setDirty(false);
})();
