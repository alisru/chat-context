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

      // 3. ProseMirror / rich document canvas
      const proseMirror = panel.querySelector(
        "immersive-editor .ProseMirror[contenteditable='true'], .doc-preview [contenteditable='true'], [contenteditable='true']"
      );
      if (proseMirror) {
        return { type: "prosemirror", element: proseMirror };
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
      if (!titleEl) return true;

      const activeTitle = (titleEl.textContent || "").trim().toLowerCase();
      const target = expectedTitle.trim().toLowerCase();
      return activeTitle === target || activeTitle.includes(target) || target.includes(activeTitle);
    }

    injectIntoMonaco(monacoEl, newContent) {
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

        const inputArea = monacoEl.querySelector("textarea.inputarea");
        if (!inputArea) return false;
        inputArea.focus();

        const isMac = /MAC|IPAD|IPHONE/i.test(navigator.platform || navigator.userAgent);
        inputArea.dispatchEvent(
          new KeyboardEvent("keydown", {
            key: "a",
            code: "KeyA",
            keyCode: 65,
            which: 65,
            ctrlKey: !isMac,
            metaKey: isMac,
            bubbles: true,
            cancelable: true,
          })
        );

        const dataTransfer = new DataTransfer();
        dataTransfer.setData("text/plain", newContent);
        const pasteEvent = new ClipboardEvent("paste", {
          clipboardData: dataTransfer,
          bubbles: true,
          cancelable: true,
        });
        inputArea.dispatchEvent(pasteEvent);
        return true;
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

        const handled = !editableEl.dispatchEvent(pasteEvent);
        if (!handled) {
          document.execCommand("insertText", false, newContent);
        }

        editableEl.dispatchEvent(
          new InputEvent("input", {
            inputType: "insertReplacementText",
            data: newContent,
            bubbles: true,
          })
        );
        return true;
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
          success = this.injectIntoMonaco(editor.element, content);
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
