/**
 * ============================================================================
 * Canvas Patch Bridge (Content Script Module) — Chat Context v2.10.0
 * ============================================================================
 * Receives surgical canvas updates pushed from the local Chat Context MCP
 * server (via background.js) and writes them directly into Gemini's open
 * side-by-side Canvas editor DOM without forcing the LLM to re-stream the
 * entire document.
 *
 * Verified against live Gemini DOM:
 *   - Scoped strictly to `chat-window.immersives-mode immersive-panel`
 *   - Supports `<xap-code-editor>` Monaco (Isolated World Ctrl+A + paste),
 *     CodeMirror 6, ProseMirror / contenteditable docs, and fallback textarea
 *   - SHA-256 hash + timed suppression window prevents capture echo loops
 * ============================================================================
 */
(() => {
  if (window.__chatContextCanvasBridge) return;

  class CanvasPatchBridge {
    constructor(options = {}) {
      this.injectedHashes = new Map(); // sha256_hex -> timestamp_ms
      this.echoSuppressionMs = options.echoSuppressionMs || 4000;
      this.isInjecting = false;
      this.onInjectedCallback = options.onInjected || null;
    }

    async computeHash(text) {
      const data = new TextEncoder().encode(String(text || ""));
      if (crypto && crypto.subtle && typeof crypto.subtle.digest === "function") {
        const buf = await crypto.subtle.digest("SHA-256", data);
        return Array.from(new Uint8Array(buf))
          .map((b) => b.toString(16).padStart(2, "0"))
          .join("");
      }
      // Fallback lightweight deterministic digest if subtle crypto unavailable
      let h = 2166136261;
      for (let i = 0; i < data.length; i++) {
        h ^= data[i];
        h = Math.imul(h, 16777619);
      }
      return "fnv_" + (h >>> 0).toString(16);
    }

    _pruneHashes() {
      const now = Date.now();
      for (const [h, ts] of this.injectedHashes.entries()) {
        if (now - ts > this.echoSuppressionMs) {
          this.injectedHashes.delete(h);
        }
      }
    }

    /**
     * Called by content.js before auto-capturing a Canvas mutation so the
     * extension never re-ingests its own MCP-injected patch.
     */
    async shouldIgnoreCapture(scrapedText) {
      if (this.isInjecting) return true;
      this._pruneHashes();
      if (this.injectedHashes.size === 0) return false;
      const h = await this.computeHash(scrapedText);
      return this.injectedHashes.has(h);
    }

    findActiveCanvasEditor() {
      const panel = document.querySelector(
        "chat-window.immersives-mode immersive-panel, immersive-panel"
      );
      if (!panel) return null;

      // 1. Gemini XAP Monaco code/HTML editor
      const monacoContainer = panel.querySelector(
        "xap-code-editor .monaco-editor, .xap-monaco-container .monaco-editor, immersive-editor .monaco-editor"
      );
      if (monacoContainer) {
        return { type: "monaco", element: monacoContainer };
      }

      // 2. CodeMirror 6 editor
      const cmContent = panel.querySelector(
        "immersive-editor .cm-content[contenteditable='true'], .cm-content[contenteditable='true']"
      );
      if (cmContent) {
        return { type: "codemirror", element: cmContent };
      }

      // 3. ProseMirror / rich document canvas (restricted to editor containers)
      const candidates = panel.querySelectorAll(
        "immersive-editor .ProseMirror[contenteditable='true'], .doc-preview [contenteditable='true'], immersive-editor [contenteditable='true']"
      );
      for (const el of candidates) {
        if (el.closest("header, .title-wrapper, [data-test-id='immersive-title'], [data-test-id='canvas-title'], .comment-input, .chat-input")) {
          continue;
        }
        return { type: "prosemirror", element: el };
      }

      // 4. Plain textarea fallback
      const textarea = panel.querySelector("immersive-editor textarea");
      if (textarea) {
        return { type: "textarea", element: textarea };
      }
      return null;
    }

    verifyCanvasTitle(expectedTitle) {
      if (!expectedTitle) return true;
      const panel = document.querySelector(
        "chat-window.immersives-mode immersive-panel, immersive-panel"
      );
      if (!panel) return false;

      const titleEl = panel.querySelector(
        ".title-wrapper .title, [data-test-id='immersive-title'], [data-test-id='canvas-title'], h1"
      );
      if (!titleEl) return false;

      const norm = (v) => String(v || "").replace(/\s+/g, " ").trim().toLowerCase();
      const activeTitle = norm(titleEl.textContent);
      const target = norm(expectedTitle);
      if (!activeTitle || !target) return false;
      return activeTitle === target;
    }

    _requestMainMonacoSet(newContent, timeoutMs = 1500) {
      return new Promise((resolve) => {
        const CHANNEL = "CHAT_CONTEXT_GEMINI_MAIN_V1";
        const reqId = `cc_set_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
        let done = false;
        const finish = (ok, reason) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          window.removeEventListener("message", onMsg);
          resolve({ ok: !!ok, reason: reason || "" });
        };
        const onMsg = (ev) => {
          if (
            ev.source !== window ||
            ev.origin !== window.location.origin ||
            !ev.data ||
            ev.data.__cc_channel !== CHANNEL ||
            ev.data.dir !== "main->iso" ||
            ev.data.type !== "CC_SET_MONACO_RESULT" ||
            ev.data.payload?.reqId !== reqId
          ) {
            return;
          }
          finish(ev.data.payload.ok, ev.data.payload.reason);
        };
        const timer = setTimeout(() => finish(false, "main_hook_timeout"), timeoutMs);
        window.addEventListener("message", onMsg);
        try {
          window.postMessage(
            {
              __cc_channel: CHANNEL,
              dir: "iso->main",
              type: "CC_SET_MONACO",
              payload: { content: newContent },
              reqId,
            },
            window.location.origin
          );
        } catch (err) {
          finish(false, String(err));
        }
      });
    }

    async injectIntoMonaco(monacoEl, newContent) {
      try {
        if (window.monaco && window.monaco.editor) {
          const models = window.monaco.editor.getModels();
          if (models && models.length > 0) {
            const targetModel = models[models.length - 1];
            targetModel.pushEditOperations(
              [],
              [{ range: targetModel.getFullModelRange(), text: newContent }],
              () => null
            );
            return true;
          }
        }

        const res = await this._requestMainMonacoSet(newContent);
        if (res.ok) return true;
        console.warn("[CanvasPatchBridge] MAIN-world Monaco patch unavailable:", res.reason);
        return false;
      } catch (err) {
        console.error("[CanvasPatchBridge] Monaco injection failed:", err);
        return false;
      }
    }

    injectIntoContentEditable(editableEl, newContent) {
      try {
        editableEl.focus();
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(editableEl);
        selection.removeAllRanges();
        selection.addRange(range);

        const dataTransfer = new DataTransfer();
        dataTransfer.setData("text/plain", newContent);
        const pasteEvent = new ClipboardEvent("paste", {
          clipboardData: dataTransfer,
          bubbles: true,
          cancelable: true,
        });

        const beforeText = editableEl.innerText ?? editableEl.textContent ?? "";
        const handled = !editableEl.dispatchEvent(pasteEvent);
        let execOk = true;
        if (!handled) {
          execOk = document.execCommand("insertText", false, newContent);
        }

        editableEl.dispatchEvent(
          new InputEvent("input", {
            inputType: "insertReplacementText",
            data: newContent,
            bubbles: true,
          })
        );
        if (handled) return true;
        const afterText = editableEl.innerText ?? editableEl.textContent ?? "";
        return Boolean(execOk && (afterText !== beforeText || afterText === newContent));
      } catch (err) {
        console.error("[CanvasPatchBridge] ContentEditable injection failed:", err);
        return false;
      }
    }

    async applyServerPatch(payload) {
      const { canvas_id, title, content, force = false } = payload || {};
      if (typeof content !== "string") {
        return { ok: false, reason: "invalid_content_payload" };
      }
      const editor = this.findActiveCanvasEditor();
      if (!editor) {
        return { ok: false, reason: "no_open_canvas_found" };
      }
      if (!force && !this.verifyCanvasTitle(title)) {
        return { ok: false, reason: "canvas_title_mismatch" };
      }

      const contentHash = await this.computeHash(content);
      this.injectedHashes.set(contentHash, Date.now());
      this.isInjecting = true;

      let success = false;
      try {
        if (editor.type === "monaco") {
          success = await this.injectIntoMonaco(editor.element, content);
        } else if (editor.type === "codemirror" || editor.type === "prosemirror") {
          success = this.injectIntoContentEditable(editor.element, content);
        } else if (editor.type === "textarea") {
          editor.element.value = content;
          editor.element.dispatchEvent(new Event("input", { bubbles: true }));
          success = true;
        }
        if (success && typeof this.onInjectedCallback === "function") {
          this.onInjectedCallback({ canvas_id, title, hash: contentHash });
        }
      } finally {
        setTimeout(() => {
          this.isInjecting = false;
        }, 250);
      }
      return success ? { ok: true } : { ok: false, reason: "dom_injection_rejected" };
    }
  }

  const canvasBridge = new CanvasPatchBridge({
    echoSuppressionMs: 4000,
    onInjected: ({ canvas_id, title }) => {
      console.debug(`[ChatContext] Synced surgical MCP patch to Canvas: ${title} (${canvas_id})`);
    },
  });

  if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message && message.type === "CHAT_CONTEXT_CANVAS_PATCH") {
        canvasBridge
          .applyServerPatch(message.payload)
          .then((result) => sendResponse(result))
          .catch((err) => sendResponse({ ok: false, reason: String(err) }));
        return true;
      }
    });
  }

  window.__chatContextCanvasBridge = canvasBridge;
})();
