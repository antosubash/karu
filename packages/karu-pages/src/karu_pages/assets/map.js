/* Interactive Web Mercator slippy-tile Map widget for karu-pages (zero deps, strict CSP). */
(() => {
  "use strict";

  const TILE_SIZE = 256;
  const MIN_ZOOM = 1;
  const MAX_ZOOM = 18;

  const TILE_STYLES = {
    osm: {
      url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      attribution: "© OpenStreetMap contributors",
    },
    humanitarian: {
      url: "https://a.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png",
      attribution: "© OpenStreetMap contributors · HOT",
    },
    topo: {
      url: "https://tile.opentopomap.org/{z}/{x}/{y}.png",
      attribution: "© OpenStreetMap contributors · OpenTopoMap",
    },
    grid: {
      url: null,
      attribution: "Offline coordinate grid",
    },
  };

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function toNumber(val, fallback) {
    const n = Number(val);
    return Number.isFinite(n) ? n : fallback;
  }

  // Standard Web Mercator projection (pixel coordinates at zoom z)
  function project(lat, lng, zoom) {
    const clampedLat = clamp(lat, -85.05112878, 85.05112878);
    const sinLat = Math.sin((clampedLat * Math.PI) / 180);
    const scale = TILE_SIZE * Math.pow(2, zoom);
    const x = ((lng + 180) / 360) * scale;
    const y = (0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI)) * scale;
    return { x, y };
  }

  function unproject(x, y, zoom) {
    const scale = TILE_SIZE * Math.pow(2, zoom);
    const lng = (x / scale) * 360 - 180;
    const n = Math.PI - (2 * Math.PI * y) / scale;
    const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
    return { lat: clamp(lat, -85.05112878, 85.05112878), lng: ((lng + 540) % 360) - 180 };
  }

  function formatCoord(lat, lng) {
    const ns = lat >= 0 ? "N" : "S";
    const ew = lng >= 0 ? "E" : "W";
    return `${Math.abs(lat).toFixed(4)}° ${ns}, ${Math.abs(lng).toFixed(4)}° ${ew}`;
  }

  function createPinSvg() {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 32");
    svg.setAttribute("width", "26");
    svg.setAttribute("height", "34");
    svg.setAttribute("aria-hidden", "true");
    const pin = document.createElementNS(ns, "path");
    pin.setAttribute(
      "d",
      "M12 1C5.9 1 1 5.9 1 12c0 7.7 11 19 11 19s11-11.3 11-19C23 5.9 18.1 1 12 1z"
    );
    pin.setAttribute("class", "kp-map-pin-shape");
    const dot = document.createElementNS(ns, "circle");
    dot.setAttribute("cx", "12");
    dot.setAttribute("cy", "12");
    dot.setAttribute("r", "4.2");
    dot.setAttribute("class", "kp-map-pin-dot");
    svg.appendChild(pin);
    svg.appendChild(dot);
    return svg;
  }

  function mountMap(container, props, ctx) {
    const initialLat = clamp(toNumber(props.latitude, 48.2082), -85, 85);
    const initialLng = clamp(toNumber(props.longitude, 16.3738), -180, 180);
    const initialZoom = clamp(Math.round(toNumber(props.zoom, 13)), MIN_ZOOM, MAX_ZOOM);
    const heightPx = clamp(Math.round(toNumber(props.height, 420)), 200, 900);
    const styleKey = TILE_STYLES[props.style] ? props.style : "osm";
    const tileCfg = TILE_STYLES[styleKey];
    const rawTileUrl = typeof props.tile_url === "string" ? props.tile_url.trim() : "";
    const customTileUrl =
      /^https?:\/\//i.test(rawTileUrl) &&
      /\{z\}/i.test(rawTileUrl) &&
      /\{x\}/i.test(rawTileUrl) &&
      /\{y\}/i.test(rawTileUrl)
        ? rawTileUrl
        : null;
    const tileTemplate = customTileUrl || tileCfg.url;
    const rawMarkers = Array.isArray(props.markers) ? props.markers : [];
    const markers = rawMarkers.map((m, idx) => ({
      id: idx,
      title: String(m.title || ""),
      description: String(m.description || ""),
      lat: clamp(toNumber(m.lat, initialLat), -85, 85),
      lng: clamp(toNumber(m.lng, initialLng), -180, 180),
    }));

    const state = {
      lat: initialLat,
      lng: initialLng,
      zoom: initialZoom,
      activeMarker: markers.length > 0 && props.open_popup ? 0 : null,
      dragging: false,
      dragStartX: 0,
      dragStartY: 0,
      dragOriginCenter: null,
    };

    // Clear fallback/script safely while keeping the props script if needed
    const savedScript = container.querySelector(":scope > script.kp-client-props");
    container.textContent = "";
    if (savedScript) container.appendChild(savedScript);

    const viewport = document.createElement("div");
    viewport.className = "kp-map-viewport";
    viewport.setAttribute("role", "region");
    viewport.setAttribute("aria-label", String(props.aria_label || props.heading || "Interactive map"));
    viewport.tabIndex = 0;
    viewport.style.height = `${heightPx}px`;

    // Prevent HTML5 block drag inside the editor when panning the map itself.
    viewport.addEventListener("dragstart", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
    });

    const tileLayer = document.createElement("div");
    tileLayer.className = "kp-map-tiles";
    const markerLayer = document.createElement("div");
    markerLayer.className = "kp-map-markers";
    const popupLayer = document.createElement("div");
    popupLayer.className = "kp-map-popups";

    // Controls
    const controls = document.createElement("div");
    controls.className = "kp-map-controls";

    const zoomInBtn = document.createElement("button");
    zoomInBtn.type = "button";
    zoomInBtn.className = "kp-map-ctrl-btn";
    zoomInBtn.textContent = "+";
    zoomInBtn.setAttribute("aria-label", "Zoom in");
    zoomInBtn.title = "Zoom in";

    const zoomOutBtn = document.createElement("button");
    zoomOutBtn.type = "button";
    zoomOutBtn.className = "kp-map-ctrl-btn";
    zoomOutBtn.textContent = "−";
    zoomOutBtn.setAttribute("aria-label", "Zoom out");
    zoomOutBtn.title = "Zoom out";

    const resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.className = "kp-map-ctrl-btn";
    resetBtn.textContent = "⌖";
    resetBtn.setAttribute("aria-label", "Reset view");
    resetBtn.title = "Reset view";

    controls.append(zoomInBtn, zoomOutBtn, resetBtn);

    const hud = document.createElement("div");
    hud.className = "kp-map-hud";
    const coordsBadge = document.createElement("span");
    coordsBadge.className = "kp-map-coords";
    const attribution = document.createElement("span");
    attribution.className = "kp-map-attr";
    attribution.textContent = customTileUrl ? "Custom tiles" : tileCfg.attribution;
    hud.append(coordsBadge, attribution);

    viewport.append(tileLayer, markerLayer, popupLayer, controls, hud);
    container.appendChild(viewport);

    const tileCache = new Map();

    function render() {
      const width = viewport.clientWidth || 640;
      const height = viewport.clientHeight || heightPx;
      const centerPx = project(state.lat, state.lng, state.zoom);
      const topLeftX = centerPx.x - width / 2;
      const topLeftY = centerPx.y - height / 2;
      const worldTiles = Math.pow(2, state.zoom);

      // Render visible tiles (skipped in offline grid mode)
      const neededKeys = new Set();
      if (tileTemplate) {
        const minTileX = Math.floor(topLeftX / TILE_SIZE) - 1;
        const maxTileX = Math.floor((topLeftX + width) / TILE_SIZE) + 1;
        const minTileY = Math.max(0, Math.floor(topLeftY / TILE_SIZE) - 1);
        const maxTileY = Math.min(worldTiles - 1, Math.floor((topLeftY + height) / TILE_SIZE) + 1);

        for (let tx = minTileX; tx <= maxTileX; tx += 1) {
          const wrappedX = ((tx % worldTiles) + worldTiles) % worldTiles;
          for (let ty = minTileY; ty <= maxTileY; ty += 1) {
            const key = `${state.zoom}/${tx}/${ty}`;
            neededKeys.add(key);
            let img = tileCache.get(key);
            if (!img) {
              img = document.createElement("img");
              img.className = "kp-map-tile";
              img.alt = "";
              img.decoding = "async";
              img.draggable = false;
              img.src = tileTemplate
                .replace(/\{z\}/gi, String(state.zoom))
                .replace(/\{x\}/gi, String(wrappedX))
                .replace(/\{y\}/gi, String(ty));
              img.addEventListener("load", () => img.classList.add("is-loaded"));
              img.addEventListener("error", () => img.classList.add("is-error"));
              tileCache.set(key, img);
              tileLayer.appendChild(img);
            }
            const left = Math.round(tx * TILE_SIZE - topLeftX);
            const top = Math.round(ty * TILE_SIZE - topLeftY);
            img.style.transform = `translate3d(${left}px, ${top}px, 0)`;
          }
        }
      }
      for (const [key, img] of tileCache.entries()) {
        if (!neededKeys.has(key)) {
          img.remove();
          tileCache.delete(key);
        }
      }

      // Render markers
      markerLayer.textContent = "";
      popupLayer.textContent = "";

      markers.forEach((m, index) => {
        const pt = project(m.lat, m.lng, state.zoom);
        const mx = Math.round(pt.x - topLeftX);
        const my = Math.round(pt.y - topLeftY);
        if (mx < -40 || mx > width + 40 || my < -40 || my > height + 40) return;

        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "kp-map-pin" + (state.activeMarker === index ? " is-active" : "");
        btn.style.transform = `translate3d(${mx}px, ${my}px, 0)`;
        btn.setAttribute("aria-label", m.title || `Marker ${index + 1}`);
        btn.appendChild(createPinSvg());
        if (m.title) {
          const tag = document.createElement("span");
          tag.className = "kp-map-pin-label";
          tag.textContent = m.title;
          btn.appendChild(tag);
        }
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          state.activeMarker = state.activeMarker === index ? null : index;
          render();
        });
        markerLayer.appendChild(btn);

        if (state.activeMarker === index) {
          const pop = document.createElement("div");
          pop.className = "kp-map-popup";
          pop.style.transform = `translate3d(${mx}px, ${my - 38}px, 0)`;

          const close = document.createElement("button");
          close.type = "button";
          close.className = "kp-map-popup-close";
          close.textContent = "×";
          close.setAttribute("aria-label", "Close popup");
          close.addEventListener("click", (ev) => {
            ev.stopPropagation();
            state.activeMarker = null;
            render();
          });
          pop.appendChild(close);

          if (m.title) {
            const h = document.createElement("strong");
            h.className = "kp-map-popup-title";
            h.textContent = m.title;
            pop.appendChild(h);
          }
          if (m.description) {
            const p = document.createElement("p");
            p.className = "kp-map-popup-desc";
            p.textContent = m.description;
            pop.appendChild(p);
          }
          const c = document.createElement("div");
          c.className = "kp-map-popup-coord";
          c.textContent = formatCoord(m.lat, m.lng);
          pop.appendChild(c);

          popupLayer.appendChild(pop);
        }
      });

      coordsBadge.textContent = `${formatCoord(state.lat, state.lng)} · z${state.zoom}`;
      zoomInBtn.disabled = state.zoom >= MAX_ZOOM;
      zoomOutBtn.disabled = state.zoom <= MIN_ZOOM;
    }

    function setZoom(nextZoom) {
      const clamped = clamp(nextZoom, MIN_ZOOM, MAX_ZOOM);
      if (clamped === state.zoom) return;
      state.zoom = clamped;
      render();
    }

    const onZoomIn = (ev) => {
      ev.stopPropagation();
      setZoom(state.zoom + 1);
    };
    const onZoomOut = (ev) => {
      ev.stopPropagation();
      setZoom(state.zoom - 1);
    };
    const onReset = (ev) => {
      ev.stopPropagation();
      state.lat = initialLat;
      state.lng = initialLng;
      state.zoom = initialZoom;
      render();
    };

    zoomInBtn.addEventListener("click", onZoomIn);
    zoomOutBtn.addEventListener("click", onZoomOut);
    resetBtn.addEventListener("click", onReset);

    const onPointerDown = (ev) => {
      if (ev.target.closest("button")) return;
      if (ev.button !== 0) return;
      state.dragging = true;
      state.dragStartX = ev.clientX;
      state.dragStartY = ev.clientY;
      state.dragOriginCenter = project(state.lat, state.lng, state.zoom);
      viewport.classList.add("is-panning");
      if (viewport.setPointerCapture) {
        try {
          viewport.setPointerCapture(ev.pointerId);
        } catch {
          // Ignore synthetic events without active pointerId
        }
      }
    };

    const onPointerMove = (ev) => {
      if (!state.dragging || !state.dragOriginCenter) return;
      const dx = ev.clientX - state.dragStartX;
      const dy = ev.clientY - state.dragStartY;
      const next = unproject(
        state.dragOriginCenter.x - dx,
        state.dragOriginCenter.y - dy,
        state.zoom
      );
      state.lat = next.lat;
      state.lng = next.lng;
      render();
    };

    const onPointerUp = () => {
      if (!state.dragging) return;
      state.dragging = false;
      state.dragOriginCenter = null;
      viewport.classList.remove("is-panning");
    };

    const onDblClick = (ev) => {
      if (ev.target.closest("button")) return;
      ev.stopPropagation();
      setZoom(state.zoom + 1);
    };

    const onKeyDown = (ev) => {
      if (ev.key === "+" || ev.key === "=") {
        ev.preventDefault();
        setZoom(state.zoom + 1);
      } else if (ev.key === "-" || ev.key === "_") {
        ev.preventDefault();
        setZoom(state.zoom - 1);
      }
    };

    viewport.addEventListener("pointerdown", onPointerDown);
    viewport.addEventListener("pointermove", onPointerMove);
    viewport.addEventListener("pointerup", onPointerUp);
    viewport.addEventListener("pointercancel", onPointerUp);
    viewport.addEventListener("dblclick", onDblClick);
    viewport.addEventListener("keydown", onKeyDown);

    let resizeObserver = null;
    if (typeof ResizeObserver === "function") {
      resizeObserver = new ResizeObserver(() => render());
      resizeObserver.observe(viewport);
    }

    render();

    return () => {
      if (resizeObserver) resizeObserver.disconnect();
      viewport.removeEventListener("pointerdown", onPointerDown);
      viewport.removeEventListener("pointermove", onPointerMove);
      viewport.removeEventListener("pointerup", onPointerUp);
      viewport.removeEventListener("pointercancel", onPointerUp);
      viewport.removeEventListener("dblclick", onDblClick);
      viewport.removeEventListener("keydown", onKeyDown);
      zoomInBtn.removeEventListener("click", onZoomIn);
      zoomOutBtn.removeEventListener("click", onZoomOut);
      resetBtn.removeEventListener("click", onReset);
      tileCache.clear();
    };
  }

  if (window.KaruPages) {
    window.KaruPages.register("map", mountMap);
  }
})();
