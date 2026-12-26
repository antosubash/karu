/* What keeps an editor's work safe in the Studio: signing in again and local drafts. */
(() => {
  "use strict";

  const SIGNED_OUT = [401, 419];
  const DRAFT_DELAY_MS = 400;

  // Every request to the builder goes through here. A request refused because the session ended
  // did nothing on the server, so it is sent again once a new token is available.
  function connect({ sessionUrl, labels, onSignedOut }) {
    const meta = document.querySelector('meta[name="csrf-token"]');
    let token = meta ? meta.getAttribute("content") || "" : "";

    async function reach(url, options) {
      try {
        return await fetch(url, options);
      } catch (_err) {
        throw new Error(labels.offline || "Could not reach the server.");
      }
    }

    async function renew() {
      if (!sessionUrl) return false;
      const res = await reach(sessionUrl, { headers: { Accept: "application/json" } });
      if (!res.ok) return false;
      const payload = await res.json().catch(() => ({}));
      if (!payload.csrf_token) return false;
      token = payload.csrf_token;
      for (const input of document.querySelectorAll('input[name="_token"]')) input.value = token;
      return true;
    }

    async function send(url, options = {}) {
      const attempt = () =>
        reach(url, {
          ...options,
          headers: { Accept: "application/json", ...options.headers, "X-CSRF-Token": token },
        });
      let res = await attempt();
      if (SIGNED_OUT.includes(res.status) && (await renew())) res = await attempt();
      if (SIGNED_OUT.includes(res.status)) {
        onSignedOut();
        const error = new Error(labels.session_ended || "You are signed out.");
        error.signedOut = true;
        throw error;
      }
      return res;
    }

    return { send, renew };
  }

  const isPageDraft = (found) => Array.isArray(found.blocks) && Boolean(found.page);

  // Unsaved work, kept in this browser until the server has it. `isDraft` tells whether what
  // was read back has the shape that `snapshot` writes.
  function draft(key, snapshot, isDraft = isPageDraft) {
    let timer = null;

    function cancel() {
      if (timer) clearTimeout(timer);
      timer = null;
    }

    function write() {
      cancel();
      try {
        window.localStorage.setItem(key, JSON.stringify({ ...snapshot(), time: Date.now() }));
      } catch (_err) {
        // A full or blocked store: the warning on leaving the page still applies.
      }
    }

    return {
      // Not restarted by later edits, so that continuous typing is written too.
      schedule() {
        if (key && !timer) timer = setTimeout(write, DRAFT_DELAY_MS);
      },
      flush() {
        if (timer) write();
      },
      clear() {
        cancel();
        try {
          window.localStorage.removeItem(key);
        } catch (_err) {
          // Nothing was stored.
        }
      },
      read() {
        try {
          const found = JSON.parse(window.localStorage.getItem(key) || "null");
          return found && isDraft(found) ? found : null;
        } catch (_err) {
          return null;
        }
      },
    };
  }

  window.KaruEditorSafety = { connect, draft };
})();
