// Content script for Gemini, Claude, ChatGPT & NotebookLM
(() => {
  if (window.__CHAT_CONTEXT_CONTENT_LOADED__) return;
  window.__CHAT_CONTEXT_CONTENT_LOADED__ = true;

  let lastSentHash = '';
  let lastDomFingerprint = '';
  let debounceTimer = null;
  let statusResetTimer = null;
  let isChatCensored = false;

  // v2.4.0 Live Extension Settings (Auto-Sync toggle synced with Toolbar Popup)
  const ccSettings = {
    autosync: true,
  };
  try {
    chrome.storage?.local?.get(['cc_autosync_enabled'], (res) => {
      if (chrome.runtime.lastError || !res) return;
      if (typeof res.cc_autosync_enabled === 'boolean') ccSettings.autosync = res.cc_autosync_enabled;
    });
    var onStorageChanged = (changes, area) => {
      if (area !== 'local' || !changes) return;
      if (changes.cc_autosync_enabled && typeof changes.cc_autosync_enabled.newValue === 'boolean') {
        ccSettings.autosync = changes.cc_autosync_enabled.newValue;
      }
    };
    chrome.storage?.onChanged?.addListener(onStorageChanged);
  } catch (_) {}

  function safeStorageGet(key, fallback = null) {
    try { return localStorage.getItem(key); } catch (_) { return fallback; }
  }
  function safeStorageSet(key, val) {
    try { localStorage.setItem(key, val); } catch (_) {}
  }

  // --- Context Drawer & Prompt Injection System ---
  let drawerEl = null;
  let currentTab = 'related'; // 'related' | 'search' | 'chats' | 'canvases' | 'topics'
  const MIN_CANVAS_CHARS = 30;
  let _cachedBaseUrl = 'http://127.0.0.1:8767';
  let _cachedArtifactFrames = [];
  function refreshArtifactFrames() {
    try {
      chrome.runtime.sendMessage({ action: 'GET_ARTIFACT_FRAMES' }, (r) => {
        if (chrome.runtime.lastError) return;
        if (r && r.success && Array.isArray(r.artifacts)) _cachedArtifactFrames = r.artifacts;
      });
    } catch (e) {}
  }

  function getActiveBaseUrl() {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ action: 'GET_BASE_URL' }, (res) => {
          if (!chrome.runtime.lastError && res && res.success && res.url) _cachedBaseUrl = res.url;
          resolve(_cachedBaseUrl);
        });
      } catch (e) {
        resolve(_cachedBaseUrl);
      }
    });
  }
  getActiveBaseUrl();
  let searchDebounceTimer = null;
  let searchSeq = 0;
  let relatedSeq = 0;
  let chatsSeq = 0;
  let canvasesSeq = 0;
  let topicsSeq = 0;
  let currentResults = [];
  const relatedScoreByChatId = new Map();
  const selectedCanvasItems = new Map();
  let currentQuery = '';
  let searchTotalCount = 0;
  let searchDegraded = null;
  const SEARCH_PAGE_SIZE = 30;
  let drawerRelatedIncludeWeak = safeStorageGet('chat_ctx_drawer_related_weak') === '1';
  let drawerChatSort = safeStorageGet('chat_ctx_drawer_chat_sort') || 'recent';
  let drawerChatSource = safeStorageGet('chat_ctx_drawer_chat_source') || '';
  const CHATS_PAGE_SIZE = 60;
  let drawerChatsLimit = CHATS_PAGE_SIZE;
  let drawerTopicSort = safeStorageGet('chat_ctx_drawer_topic_sort') || 'recent';
  let drawerCanvasSort = safeStorageGet('chat_ctx_drawer_canvas_sort') || 'related';
  let drawerSearchSort = safeStorageGet('chat_ctx_drawer_search_sort') || 'relevance';
  let drawerSearchMode = safeStorageGet('chat_ctx_drawer_search_mode') || 'hybrid';
  let drawerSearchGroup = safeStorageGet('chat_ctx_drawer_search_group') || 'chat';
  let drawerSearchSource = safeStorageGet('chat_ctx_drawer_search_source') || '';
  let drawerSearchRole = safeStorageGet('chat_ctx_drawer_search_role') || '';
  let drawerSearchIncludeWeak = safeStorageGet('chat_ctx_drawer_search_weak') === '1';
  let drawerSearchTopicId = null;
  let drawerSearchTopicName = '';
  let drawerSearchMustContain = '';
  let drawerTreeData = null;
  const searchResultCache = new Map();
  let lastSearchItems = [];
  let lastSearchBaseKey = '';
  let cachedRelated = null;
  let cachedCanvases = null;

  function getSearchBaseKey(q) {
    return JSON.stringify([q, drawerSearchMode, drawerSearchGroup, drawerSearchSource, drawerSearchRole, !!drawerSearchIncludeWeak, drawerSearchTopicId, drawerSearchMustContain]);
  }
  function getSearchCacheKey(q, sortVal = drawerSearchSort) {
    return JSON.stringify([q, drawerSearchMode, drawerSearchGroup, drawerSearchSource, drawerSearchRole, !!drawerSearchIncludeWeak, drawerSearchTopicId, drawerSearchMustContain, sortVal]);
  }
  function sortSearchItemsInPlace(items, sortVal) {
    if (!Array.isArray(items)) return items;
    if (sortVal === 'recent') {
      items.sort((a, b) => String(b.updated || '').localeCompare(String(a.updated || '')) || ((b.score || 0) - (a.score || 0)));
    } else {
      items.sort((a, b) => ((b.score || 0) - (a.score || 0)) || String(b.updated || '').localeCompare(String(a.updated || '')));
    }
    return items;
  }
  function sortCanvasItemsInPlace(items, sortVal) {
    if (!Array.isArray(items)) return items;
    if (sortVal === 'recent') {
      items.sort((a, b) => String(b.updated || '').localeCompare(String(a.updated || '')));
    } else if (sortVal === 'title' || sortVal === 'alpha') {
      items.sort((a, b) => String(a.title || '').toLowerCase().localeCompare(String(b.title || '').toLowerCase()) || String(a.updated || '').localeCompare(String(b.updated || '')));
    } else if (sortVal === 'size' || sortVal === 'largest') {
      items.sort((a, b) => ((b.char_len || 0) - (a.char_len || 0)) || String(b.updated || '').localeCompare(String(a.updated || '')));
    } else {
      items.sort((a, b) => ((b.is_current_chat ? 1 : 0) - (a.is_current_chat ? 1 : 0)) || ((b.score || 0) - (a.score || 0)) || String(b.updated || '').localeCompare(String(a.updated || '')));
    }
    return items;
  }

  function injectDrawerStyles() {
    if (document.getElementById('chat-context-drawer-styles')) return;
    const style = document.createElement('style');
    style.id = 'chat-context-drawer-styles';
    style.textContent = `
      #chat-context-drawer {
        position: fixed;
        top: 0;
        right: 0;
        width: 440px;
        max-width: 90vw;
        height: 100vh;
        background: #111419;
        border-left: 1px solid #232936;
        box-shadow: -10px 0 30px rgba(0, 0, 0, 0.65);
        z-index: 10000000;
        display: flex;
        flex-direction: column;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        color: #d1d5db;
        transition: transform 0.26s cubic-bezier(0.16, 1, 0.3, 1);
        transform: translateX(100%);
        box-sizing: border-box;
      }
      #chat-context-drawer.open {
        transform: translateX(0);
      }
      #chat-context-drawer * {
        box-sizing: border-box;
      }
      .ctx-drawer-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        padding: 10px 14px;
        border-bottom: 1px solid #232936;
        background: #151922;
      }
      .ctx-drawer-title {
        font-size: 14px;
        font-weight: 600;
        color: #f1f5f9;
        display: flex;
        align-items: center;
        gap: 6px;
        min-width: 0;
        white-space: nowrap;
      }
      .ctx-drawer-close {
        background: none;
        border: none;
        color: #94a3b8;
        font-size: 18px;
        cursor: pointer;
        padding: 4px 8px;
        border-radius: 4px;
        line-height: 1;
      }
      .ctx-drawer-close:hover {
        color: #fff;
        background: #232936;
      }
      .ctx-search-box {
        padding: 12px 16px;
        border-bottom: 1px solid #1e2430;
        background: #131720;
      }
      .ctx-search-input-wrap {
        position: relative;
        display: flex;
        align-items: center;
      }
      .ctx-search-input {
        width: 100%;
        background: #1b202c;
        border: 1px solid #2f3747;
        border-radius: 8px;
        padding: 8px 32px 8px 12px;
        color: #f1f5f9;
        font-size: 13px;
        outline: none;
        transition: border-color 0.2s;
      }
      .ctx-search-input:focus {
        border-color: #38bdf8;
      }
      #chat-context-drawer ::selection,
      #chat-context-drawer input::selection,
      #chat-context-drawer textarea::selection,
      .ctx-search-input::selection {
        background: #2563eb !important;
        color: #ffffff !important;
      }
      .ctx-search-clear {
        position: absolute;
        right: 8px;
        background: none;
        border: none;
        color: #64748b;
        cursor: pointer;
        font-size: 14px;
        padding: 2px 4px;
        display: none;
      }
      .ctx-search-clear:hover {
        color: #e2e8f0;
      }
      .ctx-tabs {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        padding: 8px 16px;
        background: #131720;
        border-bottom: 1px solid #1e2430;
      }
      .ctx-tab-btn {
        background: #181d27;
        border: 1px solid #283040;
        color: #94a3b8;
        padding: 5px 10px;
        border-radius: 6px;
        font-size: 12px;
        font-weight: 500;
        cursor: pointer;
        transition: all 0.15s ease;
      }
      .ctx-tab-btn:hover {
        background: #212836;
        color: #cbd5e1;
      }
      .ctx-tab-btn.active {
        background: #1e3a5f;
        border-color: #38bdf8;
        color: #7dd3fc;
      }
      .ctx-sort-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        padding: 6px 12px;
        background: #141822;
        border-bottom: 1px solid #1e2432;
        font-size: 11px;
        gap: 4px;
      }
      .ctx-sort-btn {
        background: none;
        border: none;
        color: #64748b;
        padding: 2px 6px;
        border-radius: 4px;
        font-size: 10.5px;
        cursor: pointer;
        transition: all 0.15s;
      }
      .ctx-sort-btn:hover {
        color: #e2e8f0;
        background: #1e2535;
      }
      .ctx-sort-btn.active {
        background: #0284c7;
        color: #fff;
        font-weight: 600;
      }
      .ctx-topic-group {
        border: 1px solid #232a38;
        border-radius: 8px;
        background: #161a23;
        overflow: hidden;
        margin-bottom: 8px;
        flex-shrink: 0;
      }
      .ctx-topic-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 8px 12px;
        background: #191f2b;
        cursor: pointer;
        gap: 6px;
      }
      .ctx-topic-header:hover {
        background: #1f2736;
      }
      .ctx-topic-title {
        font-size: 12px;
        font-weight: 600;
        color: #38bdf8;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        flex: 1;
      }
      .ctx-topic-body {
        display: flex;
        flex-direction: column;
        gap: 4px;
        padding: 6px 8px;
        background: #11141a;
      }
      .ctx-topic-chat-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 4px 6px;
        border-radius: 4px;
        font-size: 12px;
        background: #151820;
        cursor: pointer;
        gap: 6px;
      }
      .ctx-topic-chat-row:hover {
        background: #1e2330;
      }
      .ctx-bulk-bar {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        padding: 8px 14px;
        background: #161b24;
        border-bottom: 1px solid #222938;
        align-items: center;
      }
      .ctx-btn-primary {
        background: #0284c7;
        color: #fff;
        border: none;
        padding: 5px 10px;
        border-radius: 6px;
        font-size: 11px;
        font-weight: 600;
        cursor: pointer;
        display: flex;
        align-items: center;
        gap: 4px;
        transition: background 0.15s;
      }
      .ctx-btn-primary:hover {
        background: #0369a1;
      }
      .ctx-btn-secondary {
        background: #1e2533;
        border: 1px solid #333d52;
        color: #cbd5e1;
        padding: 5px 10px;
        border-radius: 6px;
        font-size: 11px;
        font-weight: 500;
        cursor: pointer;
        display: flex;
        align-items: center;
        gap: 4px;
        transition: background 0.15s;
      }
      .ctx-btn-secondary:hover {
        background: #273142;
      }
      .ctx-drawer-content {
        flex: 1;
        overflow-y: auto;
        padding: 12px 16px;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .ctx-drawer-content::-webkit-scrollbar {
        width: 6px;
      }
      .ctx-drawer-content::-webkit-scrollbar-thumb {
        background: #2b3345;
        border-radius: 3px;
      }
      .ctx-card {
        background: #171b24;
        border: 1px solid #232a38;
        border-radius: 8px;
        padding: 10px 12px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        flex-shrink: 0;
        transition: border-color 0.15s, background 0.15s;
      }
      .ctx-card:hover {
        border-color: #3b465c;
        background: #1c212c;
      }
      .ctx-card-header {
        display: flex;
        flex-direction: column;
        align-items: stretch;
        gap: 6px;
      }
      .ctx-badge-summarized {
        background: rgba(16, 185, 129, 0.16);
        color: #6ee7b7;
        border: 1px solid rgba(16, 185, 129, 0.35);
      }
      .ctx-badge-unsummarized {
        background: rgba(148, 163, 184, 0.1);
        color: #94a3b8;
        border: 1px solid rgba(148, 163, 184, 0.22);
      }
      .ctx-badge-project {
        background: rgba(99, 102, 241, 0.18);
        color: #c7d2fe;
        border: 1px solid rgba(99, 102, 241, 0.35);
      }
      .ctx-tag-row {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
        margin-top: 2px;
      }
      .ctx-tag-pill {
        font-size: 10px;
        padding: 1px 6px;
        border-radius: 999px;
        background: rgba(56, 189, 248, 0.12);
        color: #7dd3fc;
        border: 1px solid rgba(56, 189, 248, 0.25);
      }
      .ctx-card-title {
        font-size: 13px;
        font-weight: 600;
        color: #f1f5f9;
        line-height: 1.3;
        word-break: break-word;
        display: flex;
        align-items: baseline;
        min-width: 0;
        flex: 1;
        gap: 1px;
      }
      .ctx-card-title-text {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        min-width: 0;
      }
      .ctx-card-title-ext {
        flex-shrink: 0;
        font-size: 11px;
        font-weight: 500;
        color: #94a3b8;
      }
      .ctx-badge-in-nb {
        background: rgba(16, 185, 129, 0.14);
        color: #6ee7b7;
        border: 1px solid rgba(16, 185, 129, 0.4);
      }
      .ctx-badge-nb-stale {
        background: rgba(245, 158, 11, 0.18);
        color: #fcd34d;
        border: 1px solid rgba(245, 158, 11, 0.45);
      }
      .ctx-card-footer-meta {
        margin-left: auto;
        display: inline-flex;
        align-items: center;
        gap: 4px;
        flex-shrink: 0;
      }
      .ctx-card-badge {
        font-size: 10px;
        padding: 2px 6px;
        border-radius: 4px;
        font-weight: 600;
        white-space: nowrap;
      }
      .ctx-badge-score {
        background: #064e3b;
        color: #6ee7b7;
        border: 1px solid #059669;
      }
      .ctx-badge-canvas {
        background: #3b1d54;
        color: #d8b4fe;
        border: 1px solid #7e22ce;
      }
      .ctx-badge-date {
        background: #1e293b;
        color: #94a3b8;
        border: 1px solid #334155;
      }
      .ctx-badge-topic {
        background: #1e1b4b;
        color: #a5b4fc;
        border: 1px solid #3730a3;
        cursor: pointer;
        max-width: 140px;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .ctx-badge-topic:hover {
        background: #312e81;
        color: #c7d2fe;
      }
      .ctx-badge-source {
        background: #1f2937;
        color: #9ca3af;
        border: 1px solid #374151;
        text-transform: uppercase;
        font-size: 9px;
      }
      .ctx-badge-chunks {
        background: #142938;
        color: #7dd3fc;
        border: 1px solid #0284c7;
      }
      .ctx-card-meta {
        font-size: 11px;
        color: #64748b;
        display: flex;
        gap: 8px;
        align-items: center;
      }
      .ctx-card-snippet {
        font-size: 12px;
        color: #94a3b8;
        line-height: 1.4;
        background: #12151d;
        border: 1px solid #1c2230;
        border-radius: 5px;
        padding: 6px 8px;
        white-space: pre-wrap;
        word-break: break-word;
        max-height: 85px;
        overflow: hidden;
        position: relative;
        cursor: pointer;
      }
      .ctx-card-snippet.expanded {
        max-height: none;
      }
      .ctx-card-snippet mark {
        background: rgba(250, 204, 21, 0.25);
        color: #fef08a;
        padding: 0 2px;
        border-radius: 2px;
      }
      .ctx-degraded-notice {
        font-size: 11px;
        color: #fde68a;
        background: rgba(120, 53, 15, 0.35);
        border: 1px solid #92400e;
        border-radius: 6px;
        padding: 5px 9px;
        display: flex;
        align-items: center;
        gap: 6px;
        flex-shrink: 0;
      }
      .ctx-card-actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 5px;
        margin-top: 4px;
      }
      .ctx-card-btn {
        background: #202736;
        border: 1px solid #303b50;
        color: #cbd5e1;
        padding: 3px 8px;
        border-radius: 4px;
        font-size: 11px;
        font-weight: 500;
        cursor: pointer;
        transition: all 0.15s ease;
      }
      .ctx-card-btn:hover {
        background: #2c364c;
        color: #fff;
      }
      .ctx-card-btn.insert {
        background: #103859;
        border-color: #0284c7;
        color: #bae6fd;
      }
      .ctx-card-btn.insert:hover {
        background: #0369a1;
        color: #fff;
      }
      .ctx-card-btn.continue {
        background: #1e2246;
        border-color: #6366f1;
        color: #c7d2fe;
      }
      .ctx-card-btn.continue:hover {
        background: #4f46e5;
        color: #fff;
      }
      .ctx-card-btn.nlm-in-nb {
        background: rgba(6, 78, 59, 0.35);
        border-color: rgba(16, 185, 129, 0.4);
        color: #6ee7b7;
      }
      .ctx-card-btn.nlm-in-nb:hover {
        background: rgba(6, 78, 59, 0.35);
        color: #6ee7b7;
      }
      .ctx-card-btn.nlm-update {
        background: rgba(120, 53, 15, 0.55);
        border-color: #f59e0b;
        color: #fde68a;
      }
      .ctx-card-btn.nlm-update:hover {
        background: #b45309;
        color: #fff;
      }
      .ctx-card-btn:disabled {
        opacity: 0.6;
        cursor: wait;
      }
      .ctx-card-btn.nlm-in-nb:disabled {
        opacity: 0.78;
        cursor: default;
      }
      .ctx-empty-state {
        text-align: center;
        padding: 40px 16px;
        color: #64748b;
        font-size: 13px;
      }
      .ctx-spinner {
        display: inline-block;
        width: 20px;
        height: 20px;
        border: 2px solid #38bdf8;
        border-top-color: transparent;
        border-radius: 50%;
        animation: ctx-spin 0.8s linear infinite;
        margin-bottom: 8px;
      }
      @keyframes ctx-spin {
        to { transform: rotate(360deg); }
      }
    `;
    document.head.appendChild(style);
  }

  function showDrawerToast(msg, kind = 'info') {
    const toast = document.getElementById('ctx-drawer-toast');
    if (!toast) return;
    const palette = {
      ok: { bg: '#064e3b', border: '#10b981', fg: '#a7f3d0' },
      warn: { bg: '#451a03', border: '#f59e0b', fg: '#fde68a' },
      err: { bg: '#450a0a', border: '#ef4444', fg: '#fecaca' },
      info: { bg: '#0c4a6e', border: '#38bdf8', fg: '#bae6fd' },
    }[kind] || { bg: '#0c4a6e', border: '#38bdf8', fg: '#bae6fd' };
    toast.textContent = msg;
    toast.style.background = palette.bg;
    toast.style.borderColor = palette.border;
    toast.style.color = palette.fg;
    toast.style.display = 'block';
    clearTimeout(toast._hideTimer);
    toast._hideTimer = setTimeout(() => { toast.style.display = 'none'; }, 4500);
  }

  function insertIntoGeminiPrompt(text, title, opts = {}) {
    const visibleTextarea = Array.from(document.querySelectorAll('textarea')).find((t) => t.offsetParent !== null && !t.closest('#chat-context-drawer'));
    const editor = document.querySelector('rich-textarea .ql-editor') ||
                   document.querySelector('[data-test-id="prompt-input"]') ||
                   document.querySelector('div[contenteditable="true"][role="textbox"]') ||
                   document.querySelector('.ql-editor') ||
                   document.querySelector('textarea[placeholder*="Ask a question" i]') ||
                   document.querySelector('textarea[aria-label*="prompt" i]') ||
                   visibleTextarea ||
                   document.querySelector('div[contenteditable="true"]');

    const safeText = (text || '').trim().replace(/<\/context>/gi, '<\\/context>');
    const safeTitle = (title || '').replace(/<\/context>/gi, '<\\/context>');
    let rawPayload = opts.raw
      ? (text || '').trim()
      : `\n\n<context>\n${safeTitle ? `[Reference: ${safeTitle}]\n` : ''}${safeText}\n</context>\n\n`;
    const maxChars = Math.min(48000, Math.max(2000, Number(opts.maxChars) || 10000));
    let wasCapped = false;
    if (rawPayload.length > maxChars) {
      const origLen = rawPayload.length;
      rawPayload = rawPayload.slice(0, maxChars) + `\n\n[... truncated from ${origLen.toLocaleString()} chars to protect context window — use Copy or Pack as .md for full text]`;
      wasCapped = true;
    }
    const formatted = rawPayload;
    const insertedToast = wasCapped
      ? `Inserted (capped at ${maxChars.toLocaleString()} chars to protect context window).`
      : (opts.insertedToast || 'Inserted into prompt box.');
    const copiedToast = opts.copiedToast || 'No prompt input box found on page — copied to clipboard instead.';

    if (!editor) {
      copyTextToClipboard(formatted);
      showDrawerToast(copiedToast, 'warn');
      return 'copied';
    }

    editor.focus();
    const tag = editor.tagName.toLowerCase();
    if (tag === 'textarea' || tag === 'input') {
      const start = typeof editor.selectionStart === 'number' ? editor.selectionStart : editor.value.length;
      const end = typeof editor.selectionEnd === 'number' ? editor.selectionEnd : editor.value.length;
      const nextVal = editor.value.substring(0, start) + formatted + editor.value.substring(end);
      const proto = tag === 'textarea' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
      if (setter) setter.call(editor, nextVal); else editor.value = nextVal;
      editor.dispatchEvent(new Event('input', { bubbles: true }));
      editor.dispatchEvent(new Event('change', { bubbles: true }));
      editor.scrollTop = editor.scrollHeight;
      showDrawerToast(insertedToast, 'ok');
      return 'inserted';
    }

    let success = false;
    try {
      success = document.execCommand('insertText', false, formatted);
    } catch (e) {
      success = false;
    }

    if (!success) {
      let p = editor.querySelector('p:last-child');
      if (!p) {
        p = document.createElement('p');
        editor.appendChild(p);
      }
      if (p.textContent === editor.getAttribute('data-placeholder')) {
        p.textContent = '';
      }
      p.textContent += formatted;
      editor.dispatchEvent(new Event('input', { bubbles: true }));
      editor.dispatchEvent(new Event('change', { bubbles: true }));
    }

    editor.scrollTop = editor.scrollHeight;
    showDrawerToast(insertedToast, 'ok');
    return 'inserted';
  }

  function copyTextToClipboard(text, btnEl, successLabel = '✓ Copied') {
    const showCopied = () => {
      if (btnEl) {
        if (!btnEl.dataset.origLabel) btnEl.dataset.origLabel = btnEl.textContent;
        const orig = btnEl.dataset.origLabel;
        btnEl.textContent = successLabel;
        clearTimeout(btnEl._copyResetTimer);
        btnEl._copyResetTimer = setTimeout(() => { if (btnEl) btnEl.textContent = orig; }, 1500);
      }
      return true;
    };
    const fallbackCopy = () => {
      try {
        const ta = document.createElement('textarea');
        ta.value = String(text ?? '');
        ta.setAttribute('readonly', '');
        ta.style.cssText = 'position:fixed;left:-9999px;top:-9999px;opacity:0;';
        document.body.appendChild(ta);
        ta.select();
        const ok = document.execCommand('copy');
        ta.remove();
        if (ok) return showCopied();
      } catch (_) {}
      showDrawerToast('Copy failed — clipboard permission denied.', 'err');
      return false;
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return navigator.clipboard.writeText(String(text ?? '')).then(showCopied).catch(fallbackCopy);
    }
    return Promise.resolve(fallbackCopy());
  }

  function domEl(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'className') node.className = v;
        else if (k === 'style') node.style.cssText = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    }
    return node;
  }

  const CTX_BEHAVIOR_KEY = 'ctx_behavior_prefs_v1';
  const DEFAULT_BEHAVIOR_PREFS = {
    openDashboardMode: 'new_tab',
    openChatLinkMode: 'new_tab',
    defaultCanvasView: 'rendered',
    canvasExternalLinks: 'new_tab',
  };

  function getBehaviorPrefs() {
    try {
      const raw = localStorage.getItem(CTX_BEHAVIOR_KEY);
      if (!raw) return { ...DEFAULT_BEHAVIOR_PREFS };
      return { ...DEFAULT_BEHAVIOR_PREFS, ...JSON.parse(raw) };
    } catch (_) {
      return { ...DEFAULT_BEHAVIOR_PREFS };
    }
  }

  function saveBehaviorPrefs(patch) {
    const next = { ...getBehaviorPrefs(), ...patch };
    try { localStorage.setItem(CTX_BEHAVIOR_KEY, JSON.stringify(next)); } catch (_) {}
    return next;
  }

  function openExternalTarget(url, modeOverride = null) {
    if (!url || !/^https?:\/\//i.test(url)) return;
    const mode = modeOverride || getBehaviorPrefs().openChatLinkMode;
    if (mode === 'this_tab') {
      window.location.href = url;
    } else {
      window.open(url, '_blank', 'noopener');
    }
  }

  function openDashboardTarget(path = '/') {
    const prefs = getBehaviorPrefs();
    const useNewTab = prefs.openDashboardMode !== 'this_tab';
    const cleanPath = path.startsWith('/') ? path : `/${path}`;
    try {
      chrome.runtime.sendMessage({ action: 'OPEN_DASHBOARD', path: cleanPath, newTab: useNewTab }, () => {
        if (chrome.runtime.lastError) {
          getActiveBaseUrl().then((u) => {
            const target = `${u}${cleanPath}`;
            if (useNewTab) window.open(target, '_blank', 'noopener');
            else window.location.href = target;
          });
        }
      });
    } catch (_) {
      getActiveBaseUrl().then((u) => {
        const target = `${u}${cleanPath}`;
        if (useNewTab) window.open(target, '_blank', 'noopener');
        else window.location.href = target;
      });
    }
  }

  function createDrawer() {
    if (drawerEl) return;
    injectDrawerStyles();

    const dashLink = domEl('a', {
      href: 'http://127.0.0.1:8767/',
      id: 'cc-dash-link',
      target: '_blank',
      rel: 'noopener noreferrer',
      title: 'Open Full Dashboard & Export Suite',
      style: 'color:#94a3b8;font-size:11px;text-decoration:none;padding:3px 8px;border-radius:4px;border:1px solid #283040;transition:all 0.15s;',
      onclick: (e) => {
        e.preventDefault();
        openDashboardTarget('/');
      },
      onmouseenter: (e) => { e.currentTarget.style.color = '#38bdf8'; e.currentTarget.style.borderColor = '#38bdf8'; },
      onmouseleave: (e) => { e.currentTarget.style.color = '#94a3b8'; e.currentTarget.style.borderColor = '#283040'; },
    }, 'Dashboard ↗');
    try {
      chrome.runtime.sendMessage({ action: 'GET_BASE_URL' }, (res) => {
        if (!chrome.runtime.lastError && res && res.url) {
          dashLink.href = res.url.replace(/\/+$/, '') + '/';
        }
      });
    } catch (_) {}

    drawerEl = domEl('div', { id: 'chat-context-drawer' },
      domEl('div', { className: 'ctx-drawer-header' },
        domEl('div', { className: 'ctx-drawer-title' },
          domEl('span', null, '🔍'),
          domEl('span', null, 'Chat Context & Knowledge')
        ),
        domEl('div', { style: 'display:flex;align-items:center;gap:4px;flex-wrap:wrap;min-width:0;max-width:100%;' },
          domEl('button', { id: 'ctx-files-btn', title: 'Selectively download served files / ZIPs from this chat', style: 'background:#1e2733;color:#a5f3fc;font-size:11px;padding:3px 8px;border-radius:4px;border:1px solid #155e75;cursor:pointer;transition:all 0.15s;' }, '📦 Files'),
          domEl('button', { id: 'ctx-backfill-btn', title: 'Scan sidebar and sync all unrecorded chats (by ID only)', style: 'background:#1e2733;color:#93c5fd;font-size:11px;padding:3px 8px;border-radius:4px;border:1px solid #283040;cursor:pointer;transition:all 0.15s;' }, '🔄 Backfill'),
          domEl('button', { id: 'ctx-backfill-page-btn', title: 'Deep backfill current chat: patiently scrolls to the very top (handles multi-minute lazy loads) and syncs new turns as they appear', style: 'background:#1e2733;color:#6ee7b7;font-size:11px;padding:3px 8px;border-radius:4px;border:1px solid #065f46;cursor:pointer;transition:all 0.15s;' }, '⬆ Backfill Page'),
          domEl('button', { id: 'ctx-backfill-cancel-btn', title: 'Cancel and clear backfill queue', style: 'display:none;background:#450a0a;color:#fecaca;font-size:11px;padding:3px 7px;border-radius:4px;border:1px solid #991b1b;cursor:pointer;transition:all 0.15s;' }, '✕ Cancel'),
          dashLink,
          domEl('button', {
            id: 'ctx-settings-btn',
            title: 'Behavior & Link Options',
            style: 'background:#1e2733;color:#cbd5e1;font-size:11px;padding:3px 7px;border-radius:4px;border:1px solid #283040;cursor:pointer;',
            onclick: () => {
              const p = document.getElementById('ctx-settings-panel');
              if (p) p.style.display = p.style.display === 'none' ? 'block' : 'none';
            }
          }, '⚙️'),
          domEl('button', { className: 'ctx-drawer-close', id: 'ctx-drawer-close-btn', title: 'Close Drawer (Esc)' }, '✕')
        )
      ),
      (() => {
        const prefs = getBehaviorPrefs();
        const mkSelectRow = (label, key, options) => {
          const sel = domEl('select', {
            style: 'background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:4px;padding:2px 6px;font-size:11px;',
            onchange: (e) => saveBehaviorPrefs({ [key]: e.target.value })
          }, ...options.map(([val, txt]) => domEl('option', { value: val, selected: prefs[key] === val ? 'selected' : null }, txt)));
          return domEl('div', { style: 'display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px;color:#cbd5e1;' },
            domEl('span', null, label),
            sel
          );
        };
        return domEl('div', { id: 'ctx-settings-panel', style: 'display:none;background:#0f172a;border-bottom:1px solid #1e293b;padding:10px 12px;' },
          domEl('div', { style: 'display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;' },
            domEl('span', { style: 'font-size:12px;font-weight:600;color:#f8fafc;' }, '⚙️ Sidebar Behavior Options'),
            domEl('button', {
              style: 'background:none;border:none;color:#94a3b8;font-size:12px;cursor:pointer;',
              onclick: () => { const p = document.getElementById('ctx-settings-panel'); if (p) p.style.display = 'none'; }
            }, '✕')
          ),
          domEl('div', { style: 'display:flex;flex-direction:column;gap:6px;' },
            mkSelectRow('Open Dashboard in:', 'openDashboardMode', [['new_tab', 'New Tab'], ['this_tab', 'This Tab']]),
            mkSelectRow('Open Original Chat in:', 'openChatLinkMode', [['new_tab', 'New Tab'], ['this_tab', 'This Tab']]),
            mkSelectRow('Default Canvas View:', 'defaultCanvasView', [['rendered', 'Rendered'], ['source', 'Source / Raw']]),
            mkSelectRow('Canvas Markdown Links:', 'canvasExternalLinks', [['new_tab', 'New Tab'], ['this_tab', 'This Tab']])
          ),
          domEl('div', { style: 'margin-top:9px;padding-top:8px;border-top:1px solid #1e293b;display:flex;flex-direction:column;gap:6px;' },
            domEl('div', { style: 'font-size:11px;font-weight:600;color:#7dd3fc;' }, '✍️ Optional Auto-Scribe (Web & Forums)'),
            domEl('label', { style: 'display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px;color:#cbd5e1;cursor:pointer;' },
              domEl('span', null, 'Enable Auto-Scribe:'),
              domEl('input', { type: 'checkbox', id: 'ctx-opt-scribe-enabled', style: 'cursor:pointer;' })
            ),
            domEl('div', { style: 'display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px;color:#cbd5e1;' },
              domEl('span', null, 'Capture Mode:'),
              domEl('select', { id: 'ctx-opt-scribe-mode', style: 'background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:4px;padding:2px 6px;font-size:11px;' },
                domEl('option', { value: 'all' }, 'All drafts & posts'),
                domEl('option', { value: 'posted_only' }, 'Posted only')
              )
            ),
            domEl('div', { style: 'display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px;color:#cbd5e1;' },
              domEl('span', null, 'Min Chars:'),
              domEl('input', { type: 'number', id: 'ctx-opt-scribe-min', min: '10', max: '500', value: '30', style: 'width:68px;background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:4px;padding:2px 6px;font-size:11px;' })
            ),
            domEl('div', { style: 'display:flex;flex-direction:column;gap:3px;font-size:11px;color:#cbd5e1;' },
              domEl('span', null, 'Ignored Domains:'),
              domEl('input', { type: 'text', id: 'ctx-opt-scribe-ignored', placeholder: 'mail.google.com, docs.google.com', style: 'width:100%;background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:4px;padding:3px 6px;font-size:11px;box-sizing:border-box;' })
            )
          )
        );
      })(),
      domEl('div', { id: 'ctx-files-popup', style: 'display:none;background:#0f172a;border-bottom:1px solid #1e293b;padding:10px 12px;' },
        domEl('div', { style: 'display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;gap:8px;' },
          domEl('span', { style: 'font-size:12px;font-weight:600;color:#e2e8f0;' }, '📦 Files & Canvases in Chat'),
          domEl('button', { id: 'ctx-files-popup-close', title: 'Close', style: 'background:none;border:none;color:#94a3b8;font-size:14px;cursor:pointer;padding:0 4px;flex-shrink:0;' }, '✕')
        ),
        domEl('div', { style: 'display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:8px;' },
          domEl('button', { id: 'ctx-files-scan-btn', title: 'Scroll up through native or task chat turns to load off-screen files', style: 'font-size:10.5px;padding:3px 8px;border-radius:999px;border:1px solid #475569;background:#1e293b;color:#cbd5e1;cursor:pointer;' }, '🔼 Scan Older'),
          domEl('button', { id: 'ctx-files-filter-all', style: 'font-size:10.5px;padding:3px 9px;border-radius:999px;border:1px solid #38bdf8;background:#0c4a6e;color:#e0f2fe;cursor:pointer;' }, 'All'),
          domEl('button', { id: 'ctx-files-filter-zip', style: 'font-size:10.5px;padding:3px 9px;border-radius:999px;border:1px solid #334155;background:#1e293b;color:#94a3b8;cursor:pointer;' }, 'ZIPs')
        ),
        domEl('div', { id: 'ctx-files-pills', style: 'display:flex;flex-wrap:wrap;gap:6px;max-height:150px;overflow-y:auto;' }),
        domEl('div', { id: 'ctx-files-canvases-wrap', style: 'display:none;margin-top:8px;padding-top:7px;border-top:1px solid #1e293b;' },
          domEl('div', { style: 'font-size:10px;color:#94a3b8;margin-bottom:5px;' }, '🎨 Remembered Canvases'),
          domEl('div', { id: 'ctx-files-canvases', style: 'display:flex;flex-wrap:wrap;gap:5px;max-height:90px;overflow-y:auto;' })
        )
      ),
      domEl('div', { id: 'ctx-canvas-viewer', style: 'display:none;flex:1;flex-direction:column;min-height:0;background:#0b1120;border-top:1px solid #1e293b;' },
        domEl('div', { style: 'display:flex;align-items:center;justify-content:space-between;gap:6px;padding:8px 12px;border-bottom:1px solid #1e293b;background:#0f172a;flex-wrap:wrap;' },
          domEl('button', { id: 'ctx-cv-back', style: 'font-size:11px;padding:3px 8px;border-radius:4px;border:1px solid #334155;background:#1e293b;color:#e2e8f0;cursor:pointer;' }, '← Back'),
          domEl('span', { id: 'ctx-cv-title', style: 'font-size:12px;font-weight:600;color:#f8fafc;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;' }, 'Canvas'),
          domEl('div', { style: 'display:flex;align-items:center;gap:4px;' },
            domEl('button', { id: 'ctx-cv-mode', style: 'display:none;font-size:10px;padding:3px 7px;border-radius:4px;border:1px solid #0f766e;background:#134e4a;color:#99f6e4;cursor:pointer;' }, '💻 Source'),
            domEl('button', { id: 'ctx-cv-dashboard', style: 'font-size:10px;padding:3px 7px;border-radius:4px;border:1px solid #1d4ed8;background:#1e3a8a;color:#dbeafe;cursor:pointer;', title: 'Open this Canvas in the Dashboard' }, '🧭 Dashboard'),
            domEl('button', { id: 'ctx-cv-insert', style: 'font-size:10px;padding:3px 7px;border-radius:4px;border:1px solid #0369a1;background:#0c4a6e;color:#e0f2fe;cursor:pointer;' }, '📥 Insert Full'),
            domEl('button', { id: 'ctx-cv-summary', style: 'font-size:10px;padding:3px 7px;border-radius:4px;border:1px solid #6d28d9;background:#2e1065;color:#ddd6fe;cursor:pointer;' }, '✨ Summary'),
            domEl('button', { id: 'ctx-cv-copy', style: 'font-size:10px;padding:3px 7px;border-radius:4px;border:1px solid #334155;background:#1e293b;color:#cbd5e1;cursor:pointer;' }, '📋 Copy')
          )
        ),
        domEl('div', { id: 'ctx-cv-meta', style: 'font-size:10px;color:#94a3b8;padding:4px 12px;border-bottom:1px solid #1e293b;' }, ''),
        domEl('iframe', { id: 'ctx-cv-iframe', sandbox: 'allow-scripts', style: 'display:none;flex:1;width:100%;border:none;background:#ffffff;' }),
        domEl('div', { id: 'ctx-cv-rendered', style: 'display:none;flex:1;overflow:auto;padding:14px 16px;font-size:13px;line-height:1.65;color:#e2e8f0;background:#0b1120;' }),
        domEl('div', { id: 'ctx-cv-guard', style: 'display:none;flex:1;flex-direction:column;align-items:center;justify-content:center;gap:10px;padding:24px 16px;text-align:center;color:#cbd5e1;' }),
        domEl('pre', { id: 'ctx-cv-body', style: 'margin:0;padding:12px;flex:1;overflow:auto;font-size:11px;line-height:1.5;color:#e2e8f0;white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;' }, ''),
        domEl('button', { id: 'ctx-cv-more', style: 'display:none;margin:8px 12px;padding:6px;border-radius:6px;border:1px solid #334155;background:#1e293b;color:#93c5fd;font-size:11px;cursor:pointer;' }, 'Load more...')
      ),
      domEl('div', { className: 'ctx-search-box' },
        domEl('div', { className: 'ctx-search-input-wrap' },
          domEl('input', { type: 'text', className: 'ctx-search-input', id: 'ctx-search-input', placeholder: 'Search past chats, concepts, canvases...', autocomplete: 'off' }),
          domEl('button', { className: 'ctx-search-clear', id: 'ctx-search-clear-btn', title: 'Clear' }, '✕')
        )
      ),
      domEl('div', { className: 'ctx-tabs' },
        domEl('button', { className: 'ctx-tab-btn active', id: 'ctx-tab-related', 'data-tab': 'related' }, '📌 Related'),
        domEl('button', { className: 'ctx-tab-btn', id: 'ctx-tab-search', 'data-tab': 'search' }, '🔎 Search'),
        domEl('button', { className: 'ctx-tab-btn', id: 'ctx-tab-chats', 'data-tab': 'chats' }, '💬 Chats'),
        domEl('button', { className: 'ctx-tab-btn', id: 'ctx-tab-canvases', 'data-tab': 'canvases' }, '🎨 Canvases'),
        domEl('button', { className: 'ctx-tab-btn', id: 'ctx-tab-topics', 'data-tab': 'topics' }, '🗂️ Topics')
      ),
      domEl('div', { className: 'ctx-sort-bar', id: 'ctx-related-sort-bar', style: 'display:flex;' },
        domEl('span', { style: 'font-size:11px;color:#64748b;' }, 'Related matches:'),
        domEl('label', { style: 'display:flex;align-items:center;gap:5px;font-size:11px;color:#cbd5e1;cursor:pointer;user-select:none;' },
          domEl('input', { type: 'checkbox', id: 'ctx-related-weak-toggle', style: 'accent-color:#38bdf8;cursor:pointer;' }),
          domEl('span', null, 'Show Weak Matches')
        )
      ),
      domEl('div', { className: 'ctx-sort-bar', id: 'ctx-chats-sort-bar', style: 'display:none;gap:6px;' },
        domEl('div', { style: 'display:flex;gap:4px;flex-wrap:wrap;align-items:center;' },
          domEl('button', { className: 'ctx-sort-btn active', 'data-chat-sort': 'recent', title: 'Newest updated first' }, '🕒 Recent'),
          domEl('button', { className: 'ctx-sort-btn', 'data-chat-sort': 'title', title: 'Alphabetical A-Z' }, '🔤 A-Z'),
          domEl('button', { className: 'ctx-sort-btn', 'data-chat-sort': 'msgs', title: 'Most messages first' }, '💬 Msgs')
        ),
        domEl('div', { style: 'display:flex;gap:4px;flex-wrap:wrap;align-items:center;' },
          domEl('button', { className: 'ctx-sort-btn active', 'data-chat-source': '', title: 'All sources' }, 'All'),
          domEl('button', { className: 'ctx-sort-btn', 'data-chat-source': 'web', title: 'Gemini, Claude, ChatGPT, NotebookLM' }, '💬 Web'),
          domEl('button', { className: 'ctx-sort-btn', 'data-chat-source': 'coding', title: 'Antigravity & Coding CLIs' }, '💻 Code'),
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-chats-refresh-btn', title: 'Refresh chat list' }, '🔄')
        )
      ),
      domEl('div', { className: 'ctx-sort-bar', id: 'ctx-canvases-sort-bar', style: 'display:none;' },
        domEl('span', { style: 'font-size:11px;color:#64748b;' }, 'Order canvases:'),
        domEl('div', { style: 'display:flex;gap:4px;flex-wrap:wrap;' },
          domEl('button', { className: 'ctx-sort-btn active', 'data-canvas-sort': 'related', title: 'Current chat & related canvases first' }, '📌 Related'),
          domEl('button', { className: 'ctx-sort-btn', 'data-canvas-sort': 'recent', title: 'Newest updated first' }, '🕒 Recent'),
          domEl('button', { className: 'ctx-sort-btn', 'data-canvas-sort': 'title', title: 'Alphabetical A-Z' }, '🔤 A-Z'),
          domEl('button', { className: 'ctx-sort-btn', 'data-canvas-sort': 'size', title: 'Largest documents first' }, '📏 Largest')
        )
      ),
      domEl('div', { className: 'ctx-sort-bar', id: 'ctx-canvases-bulk-bar', style: 'display:none;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;background:#0f172a;' },
        domEl('div', { style: 'display:flex;align-items:center;gap:5px;flex-wrap:wrap;' },
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-cv-select-htmls-btn', title: 'Select/deselect all visible HTML & code Canvases' }, '☑️ Select HTMLs'),
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-cv-clear-sel-btn', style: 'display:none;', title: 'Clear selected Canvases' }, 'Clear')
        ),
        domEl('div', { style: 'display:flex;align-items:center;gap:5px;flex-wrap:wrap;' },
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-cv-sum-selected-btn', style: 'border-color:#6d28d9;background:#2e1065;color:#ddd6fe;display:none;' }, '✨ Summarize Selected (0)'),
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-cv-sum-chat-htmls-btn', style: 'border-color:#0369a1;background:#0c4a6e;color:#e0f2fe;display:none;', title: 'Insert a prompt to summarize all HTML/code Canvases from this chat' }, '✨ All HTMLs in Chat')
        )
      ),
      domEl('div', { className: 'ctx-sort-bar', id: 'ctx-topics-sort-bar', style: 'display:none;' },
        domEl('span', { style: 'font-size:11px;color:#64748b;' }, 'Sort topics:'),
        domEl('div', { style: 'display:flex;gap:4px;flex-wrap:wrap;align-items:center;' },
          domEl('button', { className: 'ctx-sort-btn', 'data-sort': 'related', title: 'Topics most relevant to this chat first' }, '📌 Related'),
          domEl('button', { className: 'ctx-sort-btn active', 'data-sort': 'recent', title: 'Topics with newest caught chats first' }, 'Recent'),
          domEl('button', { className: 'ctx-sort-btn', 'data-sort': 'name', title: 'Alphabetical A-Z' }, 'Name'),
          domEl('button', { className: 'ctx-sort-btn', 'data-sort': 'count', title: 'Topics with most chats first' }, 'Count'),
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-topics-recluster-btn', title: 'Rebuild clean semantic topic clusters' }, '🔄 Rebuild')
        )
      ),
      domEl('div', { className: 'ctx-sort-bar', id: 'ctx-search-sort-bar', style: 'display:none;flex-direction:column;gap:6px;padding:8px 16px;background:#141822;border-bottom:1px solid #1e2432;' },
        domEl('div', { style: 'display:flex;justify-content:space-between;align-items:center;width:100%;flex-wrap:wrap;gap:4px;' },
          domEl('div', { style: 'display:flex;align-items:center;gap:4px;' },
            domEl('span', { style: 'font-size:10px;color:#64748b;' }, 'Mode:'),
            domEl('button', { className: 'ctx-sort-btn active', 'data-search-mode': 'hybrid', title: 'Semantic + Keyword Hybrid' }, '⚡ Hybrid'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-mode': 'semantic', title: 'Pure Dense Vector' }, '🎯 Semantic'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-mode': 'exact', title: 'Exact Terms FTS5' }, '🔍 Exact')
          ),
          domEl('div', { style: 'display:flex;align-items:center;gap:4px;' },
            domEl('span', { style: 'font-size:10px;color:#64748b;' }, 'View:'),
            domEl('button', { className: 'ctx-sort-btn active', 'data-search-group': 'chat', title: '1 card per conversation' }, '💬 Chat'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-group': 'chunk', title: 'All chunk passages' }, '📄 Chunks')
          )
        ),
        domEl('div', { style: 'display:flex;justify-content:space-between;align-items:center;width:100%;flex-wrap:wrap;gap:4px;' },
          domEl('div', { style: 'display:flex;align-items:center;gap:4px;' },
            domEl('span', { style: 'font-size:10px;color:#64748b;' }, 'Sort:'),
            domEl('button', { className: 'ctx-sort-btn active', 'data-search-sort': 'relevance', title: 'Highest match score first' }, '🎯 Relevance'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-sort': 'recent', title: 'Newest caught first' }, '🕒 Recent')
          ),
          domEl('div', { style: 'display:flex;align-items:center;gap:4px;' },
            domEl('span', { style: 'font-size:10px;color:#64748b;' }, 'Src:'),
            domEl('button', { className: 'ctx-sort-btn active', 'data-search-source': '', title: 'All sources' }, 'All'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-source': 'web', title: 'Gemini, Claude, ChatGPT, NotebookLM' }, '💬 Web'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-source': 'coding', title: 'Antigravity & Coding CLIs' }, '💻 Code')
          ),
          domEl('div', { id: 'ctx-search-topic-filter-tag', style: 'display:none;align-items:center;gap:4px;font-size:10px;background:#1e1b4b;color:#a5b4fc;border:1px solid #3730a3;padding:1px 6px;border-radius:4px;cursor:pointer;', title: 'Click to clear topic filter' },
            domEl('span', { id: 'ctx-search-topic-filter-name' }, 'Topic'),
            domEl('span', null, '✕')
          )
        ),
        domEl('div', { style: 'display:flex;justify-content:space-between;align-items:center;width:100%;flex-wrap:wrap;gap:4px;' },
          domEl('div', { style: 'display:flex;align-items:center;gap:4px;' },
            domEl('span', { style: 'font-size:10px;color:#64748b;' }, 'Role:'),
            domEl('button', { className: 'ctx-sort-btn active', 'data-search-role': '', title: 'Both user and AI turns' }, 'All'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-role': 'user', title: 'Only your messages' }, '👤 Me'),
            domEl('button', { className: 'ctx-sort-btn', 'data-search-role': 'assistant', title: 'Only AI responses' }, '🤖 AI')
          ),
          domEl('button', { className: 'ctx-sort-btn', id: 'ctx-search-weak-btn', title: 'Include weak / broad matches' }, '🔓 Weak')
        )
      ),
      domEl('div', { id: 'ctx-drawer-toast', style: 'display:none;margin:8px 16px 0;padding:7px 10px;border-radius:6px;border:1px solid #38bdf8;font-size:12px;line-height:1.35;' }),
      domEl('div', { className: 'ctx-bulk-bar', id: 'ctx-bulk-bar', style: 'display:none;' },
        domEl('button', { className: 'ctx-btn-primary', id: 'ctx-bulk-insert-btn' }, '📥 Insert Context Pack'),
        (window.location.hostname.includes('notebooklm.google.com') || window.location.hostname.includes('notebook.google.com'))
          ? domEl('button', { className: 'ctx-btn-secondary', id: 'ctx-bulk-nlm-btn', title: 'Upload Context Pack as a named .md source file' }, '📄 Upload Pack (.md)')
          : null,
        domEl('button', { className: 'ctx-btn-secondary', id: 'ctx-bulk-copy-btn' }, '📋 Copy Pack'),
        domEl('button', { className: 'ctx-btn-secondary', id: 'ctx-chat-select-unsummarized-btn', title: 'Select all unsummarized chats shown below', style: 'border-color:#6d28d9;color:#ddd6fe;' }, '☑️ Unsummarized'),
        domEl('button', { className: 'ctx-btn-primary', id: 'ctx-chat-sum-selected-btn', style: 'display:none;background:#6d28d9;', title: 'Summarize & auto-save all selected chats in one prompt (works on Gemini Web & MCP)' }, '✨ Summarize Selected (0)')
      ),
      domEl('div', { className: 'ctx-drawer-content', id: 'ctx-drawer-content' },
        domEl('div', { className: 'ctx-empty-state' },
          domEl('div', { className: 'ctx-spinner' }),
          domEl('div', null, 'Loading related chats...')
        )
      )
    );

    document.body.appendChild(drawerEl);

    // Event listeners
    document.getElementById('ctx-drawer-close-btn').onclick = () => toggleDrawer(false);
    const backfillBtn = document.getElementById('ctx-backfill-btn');
    const backfillCancelBtn = document.getElementById('ctx-backfill-cancel-btn');
    if (backfillCancelBtn) {
      backfillCancelBtn.onclick = () => cancelBackfill();
    }
    if (backfillBtn) {
      backfillBtn.onclick = () => toggleBackfill();
      refreshBackfillButtonLabel(backfillBtn);
    }
    const backfillPageBtn = document.getElementById('ctx-backfill-page-btn');
    if (backfillPageBtn) {
      backfillPageBtn.onclick = () => toggleBackfillPage();
    }
    const filesBtn = document.getElementById('ctx-files-btn');
    const filesPopup = document.getElementById('ctx-files-popup');
    const filesPopupClose = document.getElementById('ctx-files-popup-close');
    const filesFilterAll = document.getElementById('ctx-files-filter-all');
    const filesFilterZip = document.getElementById('ctx-files-filter-zip');
    const filesScanBtn = document.getElementById('ctx-files-scan-btn');
    if (filesScanBtn) {
      filesScanBtn.onclick = () => {
        if (fileScrollRunning) {
          fileScrollRunning = false;
          filesScanBtn.textContent = '🔼 Scan Older';
        } else {
          scrollToLocateServedFile(null);
        }
      };
    }
    if (filesBtn && filesPopup) {
      filesBtn.onclick = () => {
        const open = filesPopup.style.display === 'none';
        filesPopup.style.display = open ? 'block' : 'none';
        if (open) {
          renderServedFilesPopup();
          loadActiveChatArtifacts(true).then(() => renderServedFilesPopup());
        }
      };
    }
    if (filesPopupClose && filesPopup) {
      filesPopupClose.onclick = () => { filesPopup.style.display = 'none'; };
    }
    if (filesFilterAll) {
      filesFilterAll.onclick = () => { servedFilesFilter = 'all'; renderServedFilesPopup(); };
    }
    if (filesFilterZip) {
      filesFilterZip.onclick = () => { servedFilesFilter = 'zip'; renderServedFilesPopup(); };
    }
    updateServedFilesBadge();
    loadActiveChatArtifacts(true);

    // Wire Auto-Scribe controls inside Sidebar ⚙️ Behavior Options
    const sbScribeEn = document.getElementById('ctx-opt-scribe-enabled');
    const sbScribeMode = document.getElementById('ctx-opt-scribe-mode');
    const sbScribeMin = document.getElementById('ctx-opt-scribe-min');
    const sbScribeIgn = document.getElementById('ctx-opt-scribe-ignored');
    const applySbScribe = (s) => {
      if (!s) return;
      if (sbScribeEn) sbScribeEn.checked = !!s.enabled;
      if (sbScribeMode) sbScribeMode.value = s.captureMode || 'all';
      if (sbScribeMin) sbScribeMin.value = String(s.minChars || 30);
      if (sbScribeIgn) sbScribeIgn.value = Array.isArray(s.ignoredDomains) ? s.ignoredDomains.join(', ') : '';
    };
    const saveSbScribe = (patch) => {
      try {
        chrome.runtime.sendMessage({ action: 'SCRIBE_SAVE_SETTINGS', settings: patch }, (res) => {
          if (!chrome.runtime.lastError && res && res.settings) applySbScribe(res.settings);
        });
      } catch (_) {}
    };
    try {
      chrome.runtime.sendMessage({ action: 'SCRIBE_GET_SETTINGS' }, (res) => {
        if (!chrome.runtime.lastError && res && res.settings) applySbScribe(res.settings);
      });
    } catch (_) {}
    if (sbScribeEn) sbScribeEn.onchange = () => saveSbScribe({ enabled: !!sbScribeEn.checked });
    if (sbScribeMode) sbScribeMode.onchange = () => saveSbScribe({ captureMode: sbScribeMode.value });
    if (sbScribeMin) sbScribeMin.onchange = () => saveSbScribe({ minChars: Math.max(10, Math.min(500, parseInt(sbScribeMin.value, 10) || 30)) });
    if (sbScribeIgn) sbScribeIgn.onchange = () => saveSbScribe({ ignoredDomains: sbScribeIgn.value.split(',').map(x => x.trim().toLowerCase()).filter(Boolean) });

    const searchInput = document.getElementById('ctx-search-input');
    const clearBtn = document.getElementById('ctx-search-clear-btn');

    const runInputQuery = (q) => {
      if (currentTab === 'canvases') {
        loadCanvases(q);
      } else if (currentTab === 'chats') {
        drawerChatsLimit = CHATS_PAGE_SIZE;
        if (drawerTreeData) renderChatsList(drawerTreeData, q);
        else loadChats();
      } else if (currentTab === 'topics') {
        if (drawerTreeData) renderTopicsTree(drawerTreeData, q);
      } else if (q) {
        if (currentTab !== 'search') switchTab('search', false);
        executeSearch(q);
      } else if (currentTab === 'search') {
        searchSeq++;
        showEmptyState('Type a query to search offline database');
      }
    };

    searchInput.oninput = () => {
      const q = searchInput.value.trim();
      clearBtn.style.display = q ? 'block' : 'none';
      if (q && currentTab !== 'canvases' && currentTab !== 'topics' && currentTab !== 'chats') {
        switchTab('search', false);
      }
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = setTimeout(() => runInputQuery(q), 300);
    };

    searchInput.onkeydown = (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        clearTimeout(searchDebounceTimer);
        runInputQuery(searchInput.value.trim());
      }
    };

    clearBtn.onclick = () => {
      clearTimeout(searchDebounceTimer);
      searchSeq++;
      searchInput.value = '';
      currentQuery = '';
      clearBtn.style.display = 'none';
      if (currentTab === 'canvases') {
        loadCanvases('');
      } else if (currentTab === 'chats') {
        drawerChatsLimit = CHATS_PAGE_SIZE;
        if (drawerTreeData) renderChatsList(drawerTreeData, '');
      } else if (currentTab === 'topics') {
        if (drawerTreeData) renderTopicsTree(drawerTreeData, '');
      } else if (currentTab === 'search') {
        showEmptyState('Type a query to search offline database');
      }
      searchInput.focus();
    };

    const weakToggle = document.getElementById('ctx-related-weak-toggle');
    if (weakToggle) {
      weakToggle.checked = drawerRelatedIncludeWeak;
      weakToggle.onchange = () => {
        drawerRelatedIncludeWeak = !!weakToggle.checked;
        safeStorageSet('chat_ctx_drawer_related_weak', drawerRelatedIncludeWeak ? '1' : '0');
        if (currentTab === 'related') loadRelatedChats();
      };
    }

    // Tab buttons
    drawerEl.querySelectorAll('.ctx-tab-btn').forEach(btn => {
      btn.onclick = () => switchTab(btn.dataset.tab);
    });

    // Chats sort/source buttons
    drawerEl.querySelectorAll('#ctx-chats-sort-bar .ctx-sort-btn[data-chat-sort]').forEach(btn => {
      btn.onclick = () => {
        drawerChatSort = btn.dataset.chatSort || 'recent';
        safeStorageSet('chat_ctx_drawer_chat_sort', drawerChatSort);
        drawerChatsLimit = CHATS_PAGE_SIZE;
        drawerEl.querySelectorAll('#ctx-chats-sort-bar .ctx-sort-btn[data-chat-sort]').forEach(b => {
          b.classList.toggle('active', b.dataset.chatSort === drawerChatSort);
        });
        if (drawerTreeData) {
          const q = document.getElementById('ctx-search-input')?.value.trim() || '';
          renderChatsList(drawerTreeData, q);
        }
      };
    });
    drawerEl.querySelectorAll('#ctx-chats-sort-bar .ctx-sort-btn[data-chat-source]').forEach(btn => {
      btn.onclick = () => {
        drawerChatSource = btn.dataset.chatSource || '';
        safeStorageSet('chat_ctx_drawer_chat_source', drawerChatSource);
        drawerChatsLimit = CHATS_PAGE_SIZE;
        drawerEl.querySelectorAll('#ctx-chats-sort-bar .ctx-sort-btn[data-chat-source]').forEach(b => {
          b.classList.toggle('active', (b.dataset.chatSource || '') === drawerChatSource);
        });
        if (drawerTreeData) {
          const q = document.getElementById('ctx-search-input')?.value.trim() || '';
          renderChatsList(drawerTreeData, q);
        }
      };
    });
    const chatsRefreshBtn = document.getElementById('ctx-chats-refresh-btn');
    if (chatsRefreshBtn) {
      chatsRefreshBtn.onclick = () => {
        drawerChatsLimit = CHATS_PAGE_SIZE;
        loadChats(true);
      };
    }

    // Canvas sort buttons
    drawerEl.querySelectorAll('#ctx-canvases-sort-bar .ctx-sort-btn').forEach(btn => {
      btn.onclick = () => {
        drawerCanvasSort = btn.dataset.canvasSort || 'related';
        safeStorageSet('chat_ctx_drawer_canvas_sort', drawerCanvasSort);
        drawerEl.querySelectorAll('#ctx-canvases-sort-bar .ctx-sort-btn').forEach(b => {
          b.classList.toggle('active', b.dataset.canvasSort === drawerCanvasSort);
        });
        const q = document.getElementById('ctx-search-input')?.value.trim() || '';
        const cacheKey = `${window.location.href}|${q}`;
        if (cachedCanvases && cachedCanvases.key === cacheKey && cachedCanvases.items.length < 40 && (drawerCanvasSort !== 'related' || cachedCanvases.hasScores)) {
          currentResults = sortCanvasItemsInPlace([...cachedCanvases.items], drawerCanvasSort);
          renderCards(currentResults, 'canvases');
          return;
        }
        loadCanvases(q);
      };
    });

    // Topic sort buttons
    drawerEl.querySelectorAll('#ctx-topics-sort-bar .ctx-sort-btn[data-sort]').forEach(btn => {
      btn.onclick = () => {
        drawerTopicSort = btn.dataset.sort;
        safeStorageSet('chat_ctx_drawer_topic_sort', drawerTopicSort);
        drawerEl.querySelectorAll('#ctx-topics-sort-bar .ctx-sort-btn[data-sort]').forEach(b => {
          b.classList.toggle('active', b.dataset.sort === drawerTopicSort);
        });
        if (drawerTreeData) {
          const q = document.getElementById('ctx-search-input')?.value.trim() || '';
          renderTopicsTree(drawerTreeData, q);
        }
      };
    });

    const rebuildBtn = document.getElementById('ctx-topics-recluster-btn');
    if (rebuildBtn) {
      rebuildBtn.onclick = () => {
        rebuildBtn.disabled = true;
        rebuildBtn.textContent = '⏳...';
        safeSendMessage({ action: 'RECLUSTER_TOPICS' }, (res) => {
          const ok = !chrome.runtime.lastError && res && res.success;
          rebuildBtn.disabled = false;
          rebuildBtn.textContent = ok ? '✓ Done' : '✕ Err';
          setTimeout(() => { rebuildBtn.textContent = '🔄 Rebuild'; }, 1500);
          if (ok) loadTopics(true);
        });
      };
    }

    // Search control buttons (Mode, Group, Sort, Source)
    drawerEl.querySelectorAll('#ctx-search-sort-bar .ctx-sort-btn').forEach(btn => {
      btn.onclick = () => {
        if (btn.dataset.searchMode) {
          drawerSearchMode = btn.dataset.searchMode;
          safeStorageSet('chat_ctx_drawer_search_mode', drawerSearchMode);
        } else if (btn.dataset.searchGroup) {
          drawerSearchGroup = btn.dataset.searchGroup;
          safeStorageSet('chat_ctx_drawer_search_group', drawerSearchGroup);
        } else if (btn.dataset.searchSort) {
          drawerSearchSort = btn.dataset.searchSort;
          safeStorageSet('chat_ctx_drawer_search_sort', drawerSearchSort);
        } else if ('searchSource' in btn.dataset) {
          drawerSearchSource = btn.dataset.searchSource || '';
          safeStorageSet('chat_ctx_drawer_search_source', drawerSearchSource);
        } else if ('searchRole' in btn.dataset) {
          drawerSearchRole = btn.dataset.searchRole || '';
          safeStorageSet('chat_ctx_drawer_search_role', drawerSearchRole);
        } else if (btn.id === 'ctx-search-weak-btn') {
          drawerSearchIncludeWeak = !drawerSearchIncludeWeak;
          safeStorageSet('chat_ctx_drawer_search_weak', drawerSearchIncludeWeak ? '1' : '0');
        }
        updateSearchControlUI();
        const q = document.getElementById('ctx-search-input')?.value.trim();
        if (q) {
          if (btn.dataset.searchSort && lastSearchBaseKey === getSearchBaseKey(q) && lastSearchItems.length > 0 && lastSearchItems.length >= searchTotalCount) {
            currentResults = sortSearchItemsInPlace([...lastSearchItems], drawerSearchSort);
            renderCards(currentResults, 'search', { degraded: searchDegraded, totalCount: searchTotalCount });
            return;
          }
          executeSearch(q);
        }
      };
    });

    // Topic filter tag clear button
    const topicTagEl = document.getElementById('ctx-search-topic-filter-tag');
    if (topicTagEl) {
      topicTagEl.onclick = () => {
        drawerSearchTopicId = null;
        drawerSearchTopicName = '';
        topicTagEl.style.display = 'none';
        const q = document.getElementById('ctx-search-input')?.value.trim();
        if (q) executeSearch(q);
      };
    }

    // Bulk buttons
    document.getElementById('ctx-bulk-insert-btn').onclick = (e) => executeBulkPack('insert', e.currentTarget);
    const bulkNlm = document.getElementById('ctx-bulk-nlm-btn');
    if (bulkNlm) bulkNlm.onclick = (e) => executeBulkPack('nlm-push', e.currentTarget);
    document.getElementById('ctx-bulk-copy-btn').onclick = (e) => executeBulkPack('copy', e.currentTarget);
  }

  function updateSearchControlUI() {
    const bar = document.getElementById('ctx-search-sort-bar');
    if (!bar) return;
    bar.querySelectorAll('[data-search-mode]').forEach(b => {
      b.classList.toggle('active', b.dataset.searchMode === drawerSearchMode);
    });
    bar.querySelectorAll('[data-search-group]').forEach(b => {
      b.classList.toggle('active', b.dataset.searchGroup === drawerSearchGroup);
    });
    bar.querySelectorAll('[data-search-sort]').forEach(b => {
      b.classList.toggle('active', b.dataset.searchSort === drawerSearchSort);
    });
    bar.querySelectorAll('[data-search-source]').forEach(b => {
      b.classList.toggle('active', (b.dataset.searchSource || '') === drawerSearchSource);
    });
    bar.querySelectorAll('[data-search-role]').forEach(b => {
      b.classList.toggle('active', (b.dataset.searchRole || '') === drawerSearchRole);
    });
    const weakBtn = document.getElementById('ctx-search-weak-btn');
    if (weakBtn) {
      weakBtn.classList.toggle('active', !!drawerSearchIncludeWeak);
    }
    const topicTagEl = document.getElementById('ctx-search-topic-filter-tag');
    const topicNameEl = document.getElementById('ctx-search-topic-filter-name');
    if (topicTagEl && topicNameEl) {
      if (drawerSearchTopicId && drawerSearchTopicName) {
        topicTagEl.style.display = 'flex';
        topicNameEl.textContent = `🏷️ ${drawerSearchTopicName.slice(0, 20)}`;
      } else {
        topicTagEl.style.display = 'none';
      }
    }
  }

  function toggleDrawer(forceOpen) {
    createDrawer();
    const isOpen = drawerEl.classList.contains('open');
    const shouldOpen = forceOpen !== undefined ? forceOpen : !isOpen;

    if (shouldOpen) {
      drawerEl.classList.add('open');
      drawerEl.style.transform = 'translateX(0)';
      const input = document.getElementById('ctx-search-input');
      if (input && currentTab === 'search') input.focus();
      if (isNotebookLMHost()) refreshActiveNotebookSources(false);
      loadActiveTab();
    } else {
      drawerEl.classList.remove('open');
      drawerEl.style.transform = 'translateX(100%)';
    }
  }

  function switchTab(tab, triggerLoad = true) {
    if (!drawerEl) createDrawer();
    closeInlineCanvasViewer();
    currentTab = tab;
    drawerEl.querySelectorAll('.ctx-tab-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.tab === tab);
    });
    const relatedSortBar = document.getElementById('ctx-related-sort-bar');
    if (relatedSortBar) {
      relatedSortBar.style.display = (tab === 'related') ? 'flex' : 'none';
    }
    const chatsSortBar = document.getElementById('ctx-chats-sort-bar');
    if (chatsSortBar) {
      chatsSortBar.style.display = (tab === 'chats') ? 'flex' : 'none';
      chatsSortBar.querySelectorAll('[data-chat-sort]').forEach(b => {
        b.classList.toggle('active', b.dataset.chatSort === drawerChatSort);
      });
      chatsSortBar.querySelectorAll('[data-chat-source]').forEach(b => {
        b.classList.toggle('active', (b.dataset.chatSource || '') === drawerChatSource);
      });
    }
    const canvasSortBar = document.getElementById('ctx-canvases-sort-bar');
    if (canvasSortBar) {
      canvasSortBar.style.display = (tab === 'canvases') ? 'flex' : 'none';
      canvasSortBar.querySelectorAll('[data-canvas-sort]').forEach(b => {
        b.classList.toggle('active', b.dataset.canvasSort === drawerCanvasSort);
      });
    }
    const canvasBulkBar = document.getElementById('ctx-canvases-bulk-bar');
    if (canvasBulkBar && tab !== 'canvases') canvasBulkBar.style.display = 'none';
    const topicSortBar = document.getElementById('ctx-topics-sort-bar');
    if (topicSortBar) topicSortBar.style.display = (tab === 'topics') ? 'flex' : 'none';
    const searchSortBar = document.getElementById('ctx-search-sort-bar');
    if (searchSortBar) {
      searchSortBar.style.display = (tab === 'search') ? 'flex' : 'none';
      updateSearchControlUI();
    }
    if (triggerLoad) {
      loadActiveTab();
    }
  }

  function showLoading(msg = 'Searching...') {
    const content = document.getElementById('ctx-drawer-content');
    if (!content) return;
    content.replaceChildren(
      domEl('div', { className: 'ctx-empty-state' },
        domEl('div', { className: 'ctx-spinner' }),
        domEl('div', null, msg)
      )
    );
    const bulkBar = document.getElementById('ctx-bulk-bar');
    if (bulkBar) bulkBar.style.display = 'none';
    const cvBulkBar = document.getElementById('ctx-canvases-bulk-bar');
    if (cvBulkBar) cvBulkBar.style.display = 'none';
  }

  function showEmptyState(msg = 'No results found') {
    const content = document.getElementById('ctx-drawer-content');
    if (!content) return;
    content.replaceChildren(domEl('div', { className: 'ctx-empty-state' }, msg));
    const bulkBar = document.getElementById('ctx-bulk-bar');
    if (bulkBar) bulkBar.style.display = 'none';
    const cvBulkBar = document.getElementById('ctx-canvases-bulk-bar');
    if (cvBulkBar) cvBulkBar.style.display = 'none';
  }

  function loadActiveTab() {
    if (currentTab === 'related') {
      loadRelatedChats();
    } else if (currentTab === 'search') {
      const q = document.getElementById('ctx-search-input')?.value.trim();
      if (q) executeSearch(q);
      else showEmptyState('Type a query to search offline database');
    } else if (currentTab === 'chats') {
      loadChats();
    } else if (currentTab === 'canvases') {
      const q = document.getElementById('ctx-search-input')?.value.trim() || '';
      loadCanvases(q);
    } else if (currentTab === 'topics') {
      loadTopics();
    }
  }

  function formatRuntimeError(response, fallback = 'Server offline') {
    const runtimeMsg = chrome.runtime?.lastError?.message;
    if (runtimeMsg) return runtimeMsg;
    if (response && response.error) return String(response.error);
    if (response && response.status) return `HTTP ${response.status}`;
    return fallback;
  }

  function safeSendMessage(msg, cb) {
    try {
      chrome.runtime.sendMessage(msg, cb);
    } catch (err) {
      if (typeof cb === 'function') {
        cb({ ok: false, success: false, error: err?.message || 'Extension context invalidated — reload tab' });
      }
    }
  }

  function loadRelatedChats(forceRefresh = false) {
    const seq = ++relatedSeq;
    let chat = null;
    try { chat = extractChat(); } catch (e) {}
    const relCacheKey = `${window.location.href}|${(chat?.messages || []).length}|${drawerRelatedIncludeWeak ? '1' : '0'}`;
    if (!forceRefresh && cachedRelated && cachedRelated.key === relCacheKey) {
      currentResults = cachedRelated.items;
      renderCards(currentResults, 'related');
      return;
    }
    showLoading('Finding related conversations...');

    const canvasTitleEl = document.querySelector('immersive-panel h1, [data-test-id="canvas-title"], .immersive-editor-header h1, .canvas-header-title');
    const canvasTitle = canvasTitleEl ? (canvasTitleEl.innerText || '').trim() : '';
    const fullTitle = [chat ? chat.title : '', canvasTitle].filter(Boolean).join(' ').trim();
    const msgs = chat ? (chat.messages || []) : [];
    const headMsgs = msgs.slice(0, 2).map(m => m.text).join(' ');
    const tailMsgs = msgs.slice(-2).map(m => m.text).join(' ');
    const textPayload = chat ? (fullTitle + ' ' + headMsgs + ' ' + tailMsgs).slice(0, 1400) : canvasTitle;
    const payload = {
      url: window.location.href,
      title: fullTitle,
      text: textPayload,
      k: 40,
      include_weak: drawerRelatedIncludeWeak
    };

    safeSendMessage({ action: 'GET_RELATED', payload }, (response) => {
      if (seq !== relatedSeq || currentTab !== 'related') return;
      if (chrome.runtime.lastError || !response || (!response.success && !response.ok)) {
        showEmptyState(`Unable to load related chats: ${formatRuntimeError(response)}`);
        return;
      }
      currentResults = Array.isArray(response.data) ? response.data : (response.data?.results || []);
      cachedRelated = { key: relCacheKey, items: currentResults };
      renderCards(currentResults, 'related');
    });
  }

  function executeSearch(query, { append = false } = {}) {
    const seq = ++searchSeq;
    const baseKey = getSearchBaseKey(query);
    const cacheKey = getSearchCacheKey(query, drawerSearchSort);
    if (!append) {
      currentQuery = query;
      if (searchResultCache.has(cacheKey)) {
        const hit = searchResultCache.get(cacheKey);
        currentResults = [...hit.items];
        lastSearchItems = [...hit.items];
        lastSearchBaseKey = baseKey;
        searchTotalCount = hit.totalCount;
        searchDegraded = hit.degraded;
        renderCards(currentResults, 'search', { degraded: searchDegraded, totalCount: searchTotalCount });
        return;
      }
      searchTotalCount = 0;
      searchDegraded = null;
      showLoading(`Searching for "${query}"...`);
    }
    const offset = append ? currentResults.length : 0;

    if (window.__ccActiveSearchPort) {
      try { window.__ccActiveSearchPort.disconnect(); } catch (_) {}
      window.__ccActiveSearchPort = null;
    }

    if (!append && (drawerSearchMode === 'hybrid' || drawerSearchMode === 'semantic') && chrome.runtime && typeof chrome.runtime.connect === 'function') {
      try {
        const port = chrome.runtime.connect({ name: 'SEARCH_STREAM' });
        window.__ccActiveSearchPort = port;
        let finished = false;
        port.onDisconnect.addListener(() => {
          if (window.__ccActiveSearchPort === port) window.__ccActiveSearchPort = null;
          if (!finished && seq === searchSeq && currentTab === 'search') {
            const errMsg = chrome.runtime?.lastError?.message || 'Search stream disconnected';
            const pill = document.getElementById('ctx-stream-refining-pill');
            if (pill) pill.remove();
            if (!currentResults || currentResults.length === 0) {
              showEmptyState(`Search error: ${errMsg}`);
            }
          }
        });
        port.onMessage.addListener((msg) => {
          if (seq !== searchSeq || currentTab !== 'search') {
            try { port.disconnect(); } catch (_) {}
            return;
          }
          if (!msg || msg.type === 'error') {
            finished = true;
            try { port.disconnect(); } catch (_) {}
            showEmptyState(`Search error: ${(msg && msg.error) || 'Stream failed'}`);
            return;
          }
          if (msg.type === 'stage' && msg.payload) {
            const raw = msg.payload;
            if (raw.stage === 'error' || raw.error) {
              finished = true;
              try { port.disconnect(); } catch (_) {}
              if (window.__ccActiveSearchPort === port) window.__ccActiveSearchPort = null;
              showEmptyState(`Search error: ${raw.error || 'Server error'}`);
              return;
            }
            const stage = raw.stage || 'final';
            const pageItems = Array.isArray(raw.results) ? raw.results : [];
            const rawTotalCount = typeof raw.total_count === 'number' ? raw.total_count : pageItems.length;
            const degraded = raw.degraded || null;
            if (stage === 'lexical' && !raw.done) {
              if (pageItems.length > 0) {
                currentResults = pageItems;
                lastSearchItems = [...currentResults];
                lastSearchBaseKey = baseKey;
                searchTotalCount = rawTotalCount;
                searchDegraded = degraded;
                renderCards(currentResults, 'search', { degraded: searchDegraded, totalCount: searchTotalCount });
                const listEl = document.getElementById('ctx-drawer-content');
                if (listEl && !document.getElementById('ctx-stream-refining-pill')) {
                  const pill = domEl('div', {
                    id: 'ctx-stream-refining-pill',
                    style: 'font-size:11px;color:#7dd3fc;background:#0c2336;border:1px solid #1d4ed8;border-radius:6px;padding:4px 8px;margin-bottom:8px;display:flex;align-items:center;gap:6px;'
                  }, '⚡ Instant lexical matches — refining with semantic search...');
                  listEl.insertBefore(pill, listEl.firstChild);
                }
              }
              return;
            }
            finished = true;
            try { port.disconnect(); } catch (_) {}
            if (window.__ccActiveSearchPort === port) window.__ccActiveSearchPort = null;
            currentResults = pageItems;
            lastSearchItems = [...currentResults];
            lastSearchBaseKey = baseKey;
            searchTotalCount = rawTotalCount;
            searchDegraded = degraded;
            if (searchResultCache.size >= 30) {
              const oldest = searchResultCache.keys().next().value;
              searchResultCache.delete(oldest);
            }
            searchResultCache.set(cacheKey, { items: [...currentResults], totalCount: rawTotalCount, degraded });
            renderCards(currentResults, 'search', { degraded: searchDegraded, totalCount: searchTotalCount });
          }
        });
        port.postMessage({
          action: 'START_SEARCH_STREAM',
          query,
          sort: drawerSearchSort,
          mode: drawerSearchMode,
          group_by: drawerSearchGroup,
          source: drawerSearchSource,
          role: drawerSearchRole,
          include_weak: drawerSearchIncludeWeak,
          topic_id: drawerSearchTopicId,
          must_contain: drawerSearchMustContain,
          k: SEARCH_PAGE_SIZE,
          offset: 0
        });
        return;
      } catch (_) {
        // Fall through to standard sendMessage
      }
    }

    safeSendMessage({
      action: 'SEARCH_CHATS',
      query,
      sort: drawerSearchSort,
      mode: drawerSearchMode,
      group_by: drawerSearchGroup,
      source: drawerSearchSource,
      role: drawerSearchRole,
      include_weak: drawerSearchIncludeWeak,
      topic_id: drawerSearchTopicId,
      must_contain: drawerSearchMustContain,
      k: SEARCH_PAGE_SIZE,
      offset
    }, (response) => {
      if (seq !== searchSeq || currentTab !== 'search') return;
      if (chrome.runtime.lastError || !response || (!response.success && !response.ok)) {
        const errMsg = formatRuntimeError(response);
        if (append) {
          showDrawerToast(`Load More failed: ${errMsg}`, 'err');
          const loadMoreBtn = document.getElementById('ctx-search-load-more-btn');
          if (loadMoreBtn) {
            loadMoreBtn.disabled = false;
            loadMoreBtn.textContent = `Load More (${currentResults.length} of ${searchTotalCount})`;
          }
        } else {
          showEmptyState(`Search error: ${errMsg}`);
        }
        return;
      }
      const raw = response.data;
      const pageItems = Array.isArray(raw)
        ? raw
        : (Array.isArray(raw?.results) ? raw.results : (Array.isArray(raw?.items) ? raw.items : []));
      const rawTotalCount = typeof response.total_count === 'number'
        ? response.total_count
        : (typeof raw?.total_count === 'number'
          ? raw.total_count
          : (append ? currentResults.length + pageItems.length : pageItems.length));
      const degraded = response.degraded || (!Array.isArray(raw) ? (raw?.degraded || null) : null);

      currentResults = append ? currentResults.concat(pageItems) : pageItems;
      const totalCount = (append && pageItems.length === 0) ? currentResults.length : rawTotalCount;
      lastSearchItems = [...currentResults];
      lastSearchBaseKey = baseKey;
      searchTotalCount = totalCount;
      searchDegraded = degraded;
      if (searchResultCache.size >= 30) {
        const oldest = searchResultCache.keys().next().value;
        searchResultCache.delete(oldest);
      }
      searchResultCache.set(cacheKey, { items: [...currentResults], totalCount, degraded });
      renderCards(currentResults, 'search', { degraded: searchDegraded, totalCount: searchTotalCount });
    });
  }

  function loadCanvases(q = '', forceRefresh = false) {
    const seq = ++canvasesSeq;
    const cacheKey = `${window.location.href}|${q}`;
    if (!forceRefresh && cachedCanvases && cachedCanvases.key === cacheKey && (drawerCanvasSort !== 'related' || cachedCanvases.hasScores)) {
      currentResults = sortCanvasItemsInPlace([...cachedCanvases.items], drawerCanvasSort);
      renderCards(currentResults, 'canvases');
      return;
    }
    showLoading(q ? `Filtering canvases for "${q}"...` : 'Loading related & recent canvases...');
    let chat = null;
    try { chat = extractChat(); } catch (e) {}
    const canvasTitleEl = document.querySelector('immersive-panel h1, [data-test-id="canvas-title"], .immersive-editor-header h1, .canvas-header-title');
    const canvasTitle = canvasTitleEl ? (canvasTitleEl.innerText || '').trim() : '';
    const nlmSourceTitles = (chat && Array.isArray(chat.notebook_sources))
      ? chat.notebook_sources.slice(0, 6).map(s => s && s.title ? s.title : '').filter(Boolean).join(' ')
      : '';
    const ctxText = [
      chat ? chat.title : '',
      canvasTitle,
      nlmSourceTitles,
      chat ? (chat.messages || []).slice(-2).map(m => m.text).join(' ') : '',
    ].filter(Boolean).join(' ').slice(0, 800);

    safeSendMessage({
      action: 'GET_RECENT_CANVASES',
      k: 40,
      q: q || '',
      sort: drawerCanvasSort,
      chat_url: window.location.href,
      context_text: ctxText,
    }, (response) => {
      if (seq !== canvasesSeq || currentTab !== 'canvases') return;
      if (chrome.runtime.lastError || !response || (!response.success && !response.ok)) {
        showEmptyState(`Unable to load canvases: ${formatRuntimeError(response)}`);
        return;
      }
      const rawCanvases = response.data;
      currentResults = Array.isArray(rawCanvases)
        ? rawCanvases
        : (Array.isArray(rawCanvases?.results) ? rawCanvases.results : (Array.isArray(rawCanvases?.canvases) ? rawCanvases.canvases : []));
      cachedCanvases = {
        key: cacheKey,
        items: [...currentResults],
        hasScores: drawerCanvasSort === 'related' || currentResults.some(x => x.score !== undefined),
      };
      renderCards(currentResults, 'canvases');
    });
  }

  function loadTopics(forceRefresh = false) {
    const sortBar = document.getElementById('ctx-topics-sort-bar');
    if (sortBar) {
      sortBar.style.display = 'flex';
      sortBar.querySelectorAll('.ctx-sort-btn[data-sort]').forEach(b => {
        b.classList.toggle('active', b.dataset.sort === drawerTopicSort);
      });
    }
    const bulkBar = document.getElementById('ctx-bulk-bar');
    if (bulkBar) bulkBar.style.display = 'none';
    const cvBulkBar = document.getElementById('ctx-canvases-bulk-bar');
    if (cvBulkBar) cvBulkBar.style.display = 'none';

    if (!forceRefresh && drawerTreeData) {
      const q = document.getElementById('ctx-search-input')?.value.trim() || '';
      renderTopicsTree(drawerTreeData, q);
      return;
    }
    const seq = ++topicsSeq;
    showLoading('Loading semantic topics...');
    safeSendMessage({ action: 'GET_TOPICS_TREE' }, (response) => {
      if (seq !== topicsSeq || currentTab !== 'topics') return;
      if (chrome.runtime.lastError || !response || (!response.success && !response.ok)) {
        showEmptyState(`Unable to load topics: ${formatRuntimeError(response)}`);
        return;
      }
      drawerTreeData = response.data;
      const q = document.getElementById('ctx-search-input')?.value.trim() || '';
      renderTopicsTree(drawerTreeData, q);
    });
  }

  function loadChats(forceRefresh = false) {
    const sortBar = document.getElementById('ctx-chats-sort-bar');
    if (sortBar) {
      sortBar.style.display = 'flex';
      sortBar.querySelectorAll('[data-chat-sort]').forEach(b => {
        b.classList.toggle('active', b.dataset.chatSort === drawerChatSort);
      });
      sortBar.querySelectorAll('[data-chat-source]').forEach(b => {
        b.classList.toggle('active', (b.dataset.chatSource || '') === drawerChatSource);
      });
    }

    if (!forceRefresh && drawerTreeData) {
      const q = document.getElementById('ctx-search-input')?.value.trim() || '';
      renderChatsList(drawerTreeData, q);
      return;
    }
    const seq = ++chatsSeq;
    showLoading('Loading all chats...');
    safeSendMessage({ action: 'GET_TOPICS_TREE' }, (response) => {
      if (seq !== chatsSeq || currentTab !== 'chats') return;
      if (chrome.runtime.lastError || !response || (!response.success && !response.ok)) {
        showEmptyState(`Unable to load chats: ${formatRuntimeError(response)}`);
        return;
      }
      drawerTreeData = response.data;
      const q = document.getElementById('ctx-search-input')?.value.trim() || '';
      renderChatsList(drawerTreeData, q);
    });
  }

  function renderChatsList(tree, filterQuery = '') {
    const content = document.getElementById('ctx-drawer-content');
    if (!content) return;

    const topicNameById = new Map();
    if (Array.isArray(tree?.topics)) {
      for (const t of tree.topics) {
        if (t && t.id !== undefined && t.id !== null) topicNameById.set(t.id, t.name || '');
      }
    }

    let allChats = [];
    if (Array.isArray(tree?.all)) {
      allChats = tree.all;
    } else {
      const seen = new Set();
      const pushUnique = (c) => {
        if (!c || !c.id || seen.has(c.id)) return;
        seen.add(c.id);
        allChats.push(c);
      };
      if (Array.isArray(tree?.topics)) {
        for (const t of tree.topics) {
          for (const c of (t.chats || [])) pushUnique(c);
        }
      }
      if (Array.isArray(tree?.unsorted)) {
        for (const c of tree.unsorted) pushUnique(c);
      }
    }

    if (!allChats.length) {
      showEmptyState('No chats archived yet');
      return;
    }

    const codingRe = /(antigravity|claude[-_ ]?code|codex|cursor|windsurf|opencode|aider|copilot|cli)/i;
    let filtered = allChats;
    if (drawerChatSource === 'coding') {
      filtered = filtered.filter(c => codingRe.test(String(c.source || '')));
    } else if (drawerChatSource === 'web') {
      filtered = filtered.filter(c => !codingRe.test(String(c.source || '')));
    }

    const fq = (filterQuery || '').trim().toLowerCase();
    if (fq) {
      filtered = filtered.filter(c => {
        const title = String(c.title || '').toLowerCase();
        const src = String(c.source || '').toLowerCase();
        const id = String(c.id || '').toLowerCase();
        const tName = String(topicNameById.get(c.topic_id) || '').toLowerCase();
        return title.includes(fq) || src.includes(fq) || id.includes(fq) || tName.includes(fq);
      });
    }

    if (!filtered.length) {
      showEmptyState(fq ? `No chats matching "${filterQuery}"` : 'No chats match the selected filter');
      return;
    }

    const sorted = [...filtered];
    if (drawerChatSort === 'title') {
      sorted.sort((a, b) => String(a.title || a.id || '').localeCompare(String(b.title || b.id || ''), undefined, { sensitivity: 'base' }));
    } else if (drawerChatSort === 'msgs') {
      sorted.sort((a, b) => (Number(b.n_msgs) || 0) - (Number(a.n_msgs) || 0) || String(b.updated || '').localeCompare(String(a.updated || '')));
    } else {
      sorted.sort((a, b) => String(b.updated || '').localeCompare(String(a.updated || '')));
    }

    const visible = sorted.slice(0, drawerChatsLimit).map(c => ({
      ...c,
      topic_name: c.topic_name || topicNameById.get(c.topic_id) || '',
    }));
    currentResults = visible;
    renderCards(visible, 'chats', { totalCount: sorted.length });

    content.prepend(
      domEl('div', {
        style: 'font-size:11px;color:#64748b;padding:2px 2px 6px;display:flex;justify-content:space-between;align-items:center;'
      },
        domEl('span', null, `Showing ${visible.length} of ${sorted.length} chats`)
      )
    );

    if (sorted.length > visible.length) {
      const remaining = sorted.length - visible.length;
      const step = Math.min(CHATS_PAGE_SIZE, remaining);
      content.appendChild(
        domEl('div', { style: 'display:flex;justify-content:center;padding:10px 0 6px;' },
          domEl('button', {
            className: 'ctx-btn-secondary',
            style: 'padding:6px 14px;font-size:12px;',
            onclick: () => {
              drawerChatsLimit += CHATS_PAGE_SIZE;
              renderChatsList(tree, filterQuery);
            }
          }, `Load more (+${step})`)
        )
      );
    }
  }

  function renderTopicsTree(tree, filterQuery = '') {
    const content = document.getElementById('ctx-drawer-content');
    if (!content) return;
    if (!tree || !tree.topics || tree.topics.length === 0) {
      showEmptyState('No semantic topics clustered yet');
      return;
    }

    content.replaceChildren();

    const fq = (filterQuery || '').trim().toLowerCase();
    let sortedTopics = [...tree.topics];
    if (fq) {
      sortedTopics = sortedTopics.filter(t =>
        (t.name || '').toLowerCase().includes(fq) ||
        (t.chats || []).some(c => (c.title || '').toLowerCase().includes(fq))
      );
    }
    if (drawerTopicSort === 'related') {
      const activeCid = getActiveChatId();
      const pageTitleWords = (document.title || '').toLowerCase().split(/[^a-z0-9]+/).filter(w => w.length >= 3);
      const scoreTopic = (t) => {
        let s = 0;
        const chats = Array.isArray(t.chats) ? t.chats : [];
        for (const c of chats) {
          if (activeCid && c.id === activeCid) s += 1000;
          if (relatedScoreByChatId.has(c.id)) s += relatedScoreByChatId.get(c.id) * 100;
        }
        const tLow = (t.name || '').toLowerCase();
        for (const w of pageTitleWords) {
          if (tLow.includes(w)) s += 15;
        }
        return s;
      };
      sortedTopics.sort((a, b) => (scoreTopic(b) - scoreTopic(a)) || (b.updated || '').localeCompare(a.updated || ''));
    } else if (drawerTopicSort === 'recent') {
      sortedTopics.sort((a, b) => (b.updated || '').localeCompare(a.updated || ''));
    } else if (drawerTopicSort === 'name') {
      sortedTopics.sort((a, b) => (a.name || '').localeCompare(b.name || ''));
    } else if (drawerTopicSort === 'count') {
      sortedTopics.sort((a, b) => (b.count || (b.chats || []).length) - (a.count || (a.chats || []).length));
    }
    if (!sortedTopics.length && (!fq || !(tree.unsorted || []).some(c => (c.title || '').toLowerCase().includes(fq)))) {
      showEmptyState(`No topics matching "${filterQuery}"`);
      return;
    }

    const renderGroup = (t, isUnsorted = false) => {
      const group = document.createElement('div');
      group.className = 'ctx-topic-group';

      const header = document.createElement('div');
      header.className = 'ctx-topic-header';

      const topicChats = Array.isArray(t.chats) ? t.chats : [];
      const titleWrap = document.createElement('div');
      titleWrap.className = 'ctx-topic-title';
      titleWrap.textContent = `${t.name || 'Untitled'} (${topicChats.length})`;
      titleWrap.title = t.name || 'Untitled';

      const metaWrap = document.createElement('div');
      metaWrap.style.cssText = 'display:flex;align-items:center;gap:6px;flex-shrink:0;';

      if (t.updated) {
        const dateEl = document.createElement('span');
        dateEl.style.cssText = 'font-size:10px;color:#64748b;font-weight:normal;';
        dateEl.textContent = t.updated.slice(5, 10);
        dateEl.title = `Last caught: ${t.updated}`;
        metaWrap.appendChild(dateEl);
      }

      if (!isUnsorted) {
        const packBtn = document.createElement('button');
        packBtn.className = 'ctx-card-btn';
        packBtn.style.cssText = 'padding:2px 6px;font-size:10px;';
        packBtn.textContent = '📥 Pack';
        packBtn.title = 'Insert entire topic context pack into prompt';
        packBtn.onclick = (e) => {
          e.stopPropagation();
          executeTopicPack(t.id, packBtn);
        };
        metaWrap.appendChild(packBtn);
      }

      header.appendChild(titleWrap);
      header.appendChild(metaWrap);

      const body = document.createElement('div');
      body.className = 'ctx-topic-body';
      body.style.display = 'none';
      let bodyPopulated = false;

      const populateTopicBody = () => {
        if (bodyPopulated) return;
        bodyPopulated = true;
        topicChats.forEach(c => {
          const row = document.createElement('div');
          row.className = 'ctx-topic-chat-row';

          const rowTitle = document.createElement('span');
          rowTitle.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;color:#f1f5f9;';
          rowTitle.textContent = (c.n_canvases > 0 ? '🎨 ' : '') + (c.title || c.id);
          rowTitle.title = c.title || c.id;

          const rowDate = document.createElement('span');
          rowDate.style.cssText = 'font-size:10px;color:#64748b;margin:0 4px;flex-shrink:0;';
          rowDate.textContent = (c.updated || '').slice(5, 10);

          const rowBtn = document.createElement('button');
          rowBtn.className = 'ctx-card-btn insert';
          rowBtn.style.cssText = 'padding:1px 5px;font-size:10px;';
          rowBtn.textContent = 'Insert';
          rowBtn.onclick = (e) => {
            e.stopPropagation();
            insertChatIntoPrompt(c, rowBtn);
          };

          row.appendChild(rowTitle);
          row.appendChild(rowDate);
          row.appendChild(rowBtn);
          body.appendChild(row);
        });
      };

      header.onclick = () => {
        const isHidden = body.style.display === 'none';
        if (isHidden) populateTopicBody();
        body.style.display = isHidden ? 'flex' : 'none';
      };

      group.appendChild(header);
      group.appendChild(body);
      return group;
    };

    const filteredUnsorted = fq
      ? (tree.unsorted || []).filter(c => (c.title || '').toLowerCase().includes(fq))
      : (tree.unsorted || []);
    const unsortedObj = filteredUnsorted.length ? {
      id: null,
      name: 'Unsorted',
      chats: filteredUnsorted,
      count: filteredUnsorted.length,
      updated: tree.unsorted_updated || filteredUnsorted[0]?.updated || ''
    } : null;

    if (drawerTopicSort === 'recent' && unsortedObj) {
      let placed = false;
      sortedTopics.forEach(t => {
        if (!placed && (unsortedObj.updated || '') >= (t.updated || '')) {
          content.appendChild(renderGroup(unsortedObj, true));
          placed = true;
        }
        content.appendChild(renderGroup(t));
      });
      if (!placed) {
        content.appendChild(renderGroup(unsortedObj, true));
      }
    } else {
      sortedTopics.forEach(t => content.appendChild(renderGroup(t)));
      if (unsortedObj) {
        content.appendChild(renderGroup(unsortedObj, true));
      }
    }
  }

  function executeTopicPack(topicId, btnEl) {
    if (btnEl && !btnEl.dataset.origLabel) btnEl.dataset.origLabel = btnEl.textContent;
    const orig = btnEl ? btnEl.dataset.origLabel : '';
    if (btnEl) btnEl.textContent = '...';
    safeSendMessage({ action: 'GET_PACK', payload: { topic_id: topicId, max_chars: 6000 } }, (response) => {
      if (!chrome.runtime.lastError && response && response.success && response.text) {
        insertIntoGeminiPrompt(response.text, 'Topic Context', { maxChars: 6500 });
        if (btnEl) btnEl.textContent = '✓ Inserted';
      } else {
        if (btnEl) btnEl.textContent = 'Error';
        showDrawerToast(`Failed to load topic pack: ${formatRuntimeError(response)}`, 'err');
      }
      setTimeout(() => { if (btnEl) btnEl.textContent = orig; }, 1500);
    });
  }

  function insertChatIntoPrompt(chat, btnEl) {
    if (btnEl) {
      if (!btnEl.dataset.origLabel) btnEl.dataset.origLabel = btnEl.textContent;
      btnEl.textContent = '...';
    }
    safeSendMessage({ action: 'GET_PACK', payload: { chat_ids: [chat.id], max_chars: 6000 } }, (response) => {
      if (!chrome.runtime.lastError && response && response.success && response.text) {
        insertIntoGeminiPrompt(response.text, chat.title || 'Chat Context', { maxChars: 6500 });
        if (btnEl) btnEl.textContent = '✓';
      } else {
        if (btnEl) btnEl.textContent = '✕';
        showDrawerToast(`Failed to load chat: ${formatRuntimeError(response)}`, 'err');
      }
      if (btnEl) {
        const orig = btnEl.dataset.origLabel || 'Insert';
        setTimeout(() => { if (btnEl) btnEl.textContent = orig; }, 1500);
      }
    });
  }

  function renderHighlightedSnippet(targetEl, text, query) {
    const raw = String(text || '');
    if (!targetEl) return;
    if (!raw) {
      targetEl.textContent = '';
      return;
    }
    const q = String(query || '').trim();
    if (!q) {
      targetEl.textContent = raw;
      return;
    }
    const shortStops = new Set(['if', 'of', 'in', 'on', 'at', 'to', 'is', 'it', 'as', 'or', 'by', 'an', 'be', 'do', 'no', 'so', 'up', 'we', 'he', 'me', 'my']);
    const allTokens = Array.from(new Set(
      q.replace(/["'()[\]{}]/g, ' ')
        .split(/\s+/)
        .map(t => t.trim())
        .filter(t => t.length >= 2)
    ));
    const nonStop = allTokens.filter(t => t.length >= 3 || !shortStops.has(t.toLowerCase()));
    const tokens = (nonStop.length ? nonStop : allTokens)
      .sort((a, b) => b.length - a.length)
      .slice(0, 12);
    if (!tokens.length) {
      targetEl.textContent = raw;
      return;
    }
    const escapedPatterns = tokens.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const re = new RegExp(`(?<![a-z0-9_])(${escapedPatterns.join('|')})(?![a-z0-9_])`, 'gi');
    const parts = raw.split(re);
    const frag = document.createDocumentFragment();
    for (let i = 0; i < parts.length; i++) {
      const part = parts[i];
      if (!part) continue;
      if (i % 2 === 1) {
        const mark = document.createElement('mark');
        mark.textContent = part;
        frag.appendChild(mark);
      } else {
        frag.appendChild(document.createTextNode(part));
      }
    }
    targetEl.replaceChildren(frag);
  }

  let _activeViewerCanvas = null;
  let _activeViewerBlobUrl = null;
  function revokeActiveViewerBlobUrl() {
    if (_activeViewerBlobUrl) {
      try { URL.revokeObjectURL(_activeViewerBlobUrl); } catch (_) {}
      _activeViewerBlobUrl = null;
    }
  }
  let _activeViewerShownChars = 0;

  function escapeHtmlSafe(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function renderMarkdownToDomNodes(md, targetEl) {
    if (!targetEl) return;
    targetEl.replaceChildren();
    const raw = String(md || '').replace(/\r\n/g, '\n');
    const appendInline = (parent, line) => {
      const re = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g;
      let last = 0;
      let m;
      while ((m = re.exec(line)) !== null) {
        if (m.index > last) parent.appendChild(document.createTextNode(line.slice(last, m.index)));
        const tok = m[0];
        if (tok.startsWith('`')) {
          parent.appendChild(domEl('code', { style: 'background:#1e293b;color:#7dd3fc;padding:1px 4px;border-radius:4px;font-size:0.9em;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;' }, tok.slice(1, -1)));
        } else if (tok.startsWith('**') || tok.startsWith('__')) {
          parent.appendChild(domEl('strong', { style: 'color:#f8fafc;font-weight:600;' }, tok.slice(2, -2)));
        } else if (tok.startsWith('[')) {
          const lm = tok.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
          if (lm) {
            const sameTab = getBehaviorPrefs().canvasExternalLinks === 'this_tab';
            parent.appendChild(domEl('a', {
              href: lm[2],
              target: sameTab ? null : '_blank',
              rel: sameTab ? null : 'noopener noreferrer',
              style: 'color:#38bdf8;text-decoration:underline;'
            }, lm[1]));
          } else {
            parent.appendChild(document.createTextNode(tok));
          }
        }
        last = re.lastIndex;
      }
      if (last < line.length) parent.appendChild(document.createTextNode(line.slice(last)));
    };
    const lines = raw.split('\n');
    let i = 0;
    while (i < lines.length) {
      const ln = lines[i];
      if (ln.startsWith('```')) {
        const codeLines = [];
        i++;
        while (i < lines.length && !lines[i].startsWith('```')) { codeLines.push(lines[i]); i++; }
        const pre = domEl('pre', { style: 'background:#06090f;border:1px solid #1e293b;border-radius:6px;padding:10px 12px;overflow:auto;font-size:11.5px;line-height:1.45;margin:10px 0;' });
        pre.appendChild(domEl('code', { style: 'font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:#e2e8f0;' }, codeLines.join('\n')));
        targetEl.appendChild(pre);
        i++;
        continue;
      }
      const hm = ln.match(/^(#{1,4})\s+(.+)$/);
      if (hm) {
        const lvl = hm[1].length;
        const sizes = { 1: '17px', 2: '15px', 3: '13.5px', 4: '12.5px' };
        const h = domEl('div', { style: `margin:12px 0 6px;font-size:${sizes[lvl]};font-weight:700;color:#f8fafc;` });
        appendInline(h, hm[2]);
        targetEl.appendChild(h);
        i++;
        continue;
      }
      if (/^[-*_]{3,}$/.test(ln.trim())) {
        targetEl.appendChild(domEl('div', { style: 'border-top:1px solid #1e293b;margin:10px 0;' }));
        i++;
        continue;
      }
      if (/^[-*+]\s+/.test(ln)) {
        const ul = domEl('ul', { style: 'margin:6px 0 10px 18px;padding:0;list-style:disc;' });
        while (i < lines.length && /^[-*+]\s+/.test(lines[i])) {
          const li = domEl('li', { style: 'margin:3px 0;color:#cbd5e1;' });
          appendInline(li, lines[i].replace(/^[-*+]\s+/, ''));
          ul.appendChild(li);
          i++;
        }
        targetEl.appendChild(ul);
        continue;
      }
      if (/^\d+\.\s+/.test(ln)) {
        const ol = domEl('ol', { style: 'margin:6px 0 10px 18px;padding:0;' });
        while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
          const li = domEl('li', { style: 'margin:3px 0;color:#cbd5e1;' });
          appendInline(li, lines[i].replace(/^\d+\.\s+/, ''));
          ol.appendChild(li);
          i++;
        }
        targetEl.appendChild(ol);
        continue;
      }
      if (!ln.trim()) { i++; continue; }
      const p = domEl('p', { style: 'margin:6px 0;color:#cbd5e1;' });
      appendInline(p, ln);
      targetEl.appendChild(p);
      i++;
    }
  }

  function closeInlineCanvasViewer() {
    const viewer = document.getElementById('ctx-canvas-viewer');
    const contentEl = document.getElementById('ctx-drawer-content');
    const ifr = document.getElementById('ctx-cv-iframe');
    const ren = document.getElementById('ctx-cv-rendered');
    const guard = document.getElementById('ctx-cv-guard');
    const _searchBox = drawerEl?.querySelector('.ctx-search-box');
    const _tabsBar = drawerEl?.querySelector('.ctx-tabs');
    if (_searchBox) _searchBox.style.display = '';
    if (_tabsBar) _tabsBar.style.display = '';
    const _cvSortRestore = document.getElementById('ctx-canvases-sort-bar');
    if (_cvSortRestore) _cvSortRestore.style.display = (currentTab === 'canvases') ? 'flex' : 'none';
    const _relSortRestore = document.getElementById('ctx-related-sort-bar');
    if (_relSortRestore) _relSortRestore.style.display = (currentTab === 'related') ? 'flex' : 'none';
    const _chatsSortRestore = document.getElementById('ctx-chats-sort-bar');
    if (_chatsSortRestore) _chatsSortRestore.style.display = (currentTab === 'chats') ? 'flex' : 'none';
    const _topicsSortRestore = document.getElementById('ctx-topics-sort-bar');
    if (_topicsSortRestore) _topicsSortRestore.style.display = (currentTab === 'topics') ? 'flex' : 'none';
    const _searchSortRestore = document.getElementById('ctx-search-sort-bar');
    if (_searchSortRestore) _searchSortRestore.style.display = (currentTab === 'search') ? 'flex' : 'none';
    revokeActiveViewerBlobUrl();
    if (ifr) {
      ifr.style.display = 'none';
      try { ifr.removeAttribute('srcdoc'); } catch (_) {}
      ifr.removeAttribute('src');
    }
    if (ren) { ren.style.display = 'none'; ren.replaceChildren(); delete ren.dataset.renderedId; }
    if (guard) { guard.style.display = 'none'; guard.replaceChildren(); }
    if (viewer) viewer.style.display = 'none';
    if (contentEl) contentEl.style.display = '';
    _activeViewerCanvas = null;
  }

  async function openInlineCanvasViewer(canvasId, fallbackTitle = 'Canvas') {
    const viewer = document.getElementById('ctx-canvas-viewer');
    const contentEl = document.getElementById('ctx-drawer-content');
    const titleEl = document.getElementById('ctx-cv-title');
    const metaEl = document.getElementById('ctx-cv-meta');
    const bodyEl = document.getElementById('ctx-cv-body');
    const renderedEl = document.getElementById('ctx-cv-rendered');
    const guardEl = document.getElementById('ctx-cv-guard');
    const moreBtn = document.getElementById('ctx-cv-more');
    const backBtn = document.getElementById('ctx-cv-back');
    const insBtn = document.getElementById('ctx-cv-insert');
    const sumBtn = document.getElementById('ctx-cv-summary');
    const copyBtn = document.getElementById('ctx-cv-copy');
    const iframeEl = document.getElementById('ctx-cv-iframe');
    const modeBtn = document.getElementById('ctx-cv-mode');
    if (!viewer || !bodyEl) return;

    const _searchBox = drawerEl?.querySelector('.ctx-search-box');
    const _tabsBar = drawerEl?.querySelector('.ctx-tabs');
    const _sortBar = document.getElementById('ctx-related-sort-bar');
    const _cvSortBar = document.getElementById('ctx-canvases-sort-bar');
    const _cvBulkBar = document.getElementById('ctx-canvases-bulk-bar');
    const _filesPop = document.getElementById('ctx-files-popup');
    const _settingsPop = document.getElementById('ctx-settings-panel');
    if (_searchBox) _searchBox.style.display = 'none';
    if (_tabsBar) _tabsBar.style.display = 'none';
    if (_sortBar) _sortBar.style.display = 'none';
    if (_cvSortBar) _cvSortBar.style.display = 'none';
    if (_cvBulkBar) _cvBulkBar.style.display = 'none';
    if (_filesPop) _filesPop.style.display = 'none';
    if (_settingsPop) _settingsPop.style.display = 'none';
    if (contentEl) contentEl.style.display = 'none';
    viewer.style.display = 'flex';
    if (titleEl) titleEl.textContent = decodeHtmlEntities(fallbackTitle);
    if (metaEl) metaEl.textContent = 'Loading canvas...';
    bodyEl.textContent = '';
    bodyEl.style.display = 'none';
    revokeActiveViewerBlobUrl();
    if (iframeEl) {
      iframeEl.style.display = 'none';
      try { iframeEl.removeAttribute('srcdoc'); } catch (_) {}
      iframeEl.removeAttribute('src');
    }
    if (renderedEl) { renderedEl.style.display = 'none'; renderedEl.replaceChildren(); delete renderedEl.dataset.renderedId; }
    if (guardEl) { guardEl.style.display = 'none'; guardEl.replaceChildren(); }
    if (moreBtn) moreBtn.style.display = 'none';
    if (backBtn) backBtn.onclick = closeInlineCanvasViewer;

    const resp = await sendMsgAsync({ action: 'GET_CANVAS_FULL', canvas_id: canvasId });
    const cv = resp?.canvas;
    if (!resp || !resp.ok || !cv) {
      if (metaEl) metaEl.textContent = resp?.error ? `Error: ${resp.error}` : 'Could not load canvas';
      if (guardEl) {
        guardEl.replaceChildren(
          domEl('div', { style: 'font-size:12px;color:#fca5a5;max-width:320px;' }, resp?.error || 'Could not load canvas from local server.'),
          domEl('button', {
            style: 'padding:6px 12px;border-radius:6px;border:1px solid #38bdf8;background:#0c4a6e;color:#e0f2fe;font-size:11px;cursor:pointer;',
            onclick: () => openInlineCanvasViewer(canvasId, fallbackTitle)
          }, '↻ Retry')
        );
        guardEl.style.display = 'flex';
      }
      return;
    }
    const fullText = cv?.content || '';
    const cvTitle = decodeHtmlEntities(cv?.title || fallbackTitle);
    _activeViewerCanvas = { id: canvasId, title: cvTitle, content: fullText, type: cv?.type || 'markdown' };
    if (titleEl) titleEl.textContent = cvTitle;
    if (metaEl) {
      const metaNodes = [
        domEl('span', null, `${cv?.type || 'canvas'} · ${(fullText.length / 1000).toFixed(1)}k chars`)
      ];
      if (cv?.chat_id || cv?.chat_title) {
        const dashPath = cv?.chat_id
          ? `/?chat=${encodeURIComponent(cv.chat_id)}&canvas=${encodeURIComponent(canvasId)}#canvas-${encodeURIComponent(canvasId)}`
          : '/';
        metaNodes.push(domEl('span', { style: 'margin:0 5px;color:#475569;' }, '·'));
        metaNodes.push(domEl('button', {
          style: 'background:none;border:none;padding:0;color:#7dd3fc;font-size:10px;cursor:pointer;text-decoration:underline;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom;',
          title: 'Jump to this chat in Dashboard',
          onclick: () => openDashboardTarget(dashPath)
        }, `💬 ${cv?.chat_title || 'Open Chat in Dashboard'}`));
      }
      if (cv?.chat_url && /^https?:\/\//i.test(cv.chat_url)) {
        metaNodes.push(domEl('button', {
          style: 'margin-left:6px;background:#1e293b;border:1px solid #334155;border-radius:4px;padding:1px 6px;color:#93c5fd;font-size:10px;cursor:pointer;',
          title: 'Jump directly to the original chat',
          onclick: () => openExternalTarget(cv.chat_url)
        }, '↗ Open Chat'));
      }
      metaEl.style.display = 'flex';
      metaEl.style.alignItems = 'center';
      metaEl.style.flexWrap = 'wrap';
      metaEl.style.gap = '2px';
      metaEl.replaceChildren(...metaNodes);
    }
    const cvDashBtn = document.getElementById('ctx-cv-dashboard');
    if (cvDashBtn) {
      cvDashBtn.style.display = cv?.chat_id ? 'inline-block' : 'none';
      cvDashBtn.onclick = () => {
        if (!cv?.chat_id) return;
        openDashboardTarget(`/?chat=${encodeURIComponent(cv.chat_id)}&canvas=${encodeURIComponent(canvasId)}#canvas-${encodeURIComponent(canvasId)}`);
      };
    }

    const strippedFence = fullText.replace(/^```[a-zA-Z0-9_-]*\n?/i, '').replace(/```$/g, '').trim();
    const isHtml = (cv?.type === 'html') || /<(!doctype|html|head|body|div|section|main|script|style)\b/i.test(strippedFence.slice(0, 2000));
    const CHUNK = 120000;
    _activeViewerShownChars = Math.min(fullText.length, CHUNK);
    bodyEl.textContent = fullText.slice(0, _activeViewerShownChars);

    const updateMoreBtn = (isSourceMode) => {
      if (!moreBtn) return;
      if (isSourceMode && _activeViewerShownChars < fullText.length) {
        moreBtn.style.display = 'block';
        moreBtn.textContent = `Load more (${Math.round(_activeViewerShownChars / 1000)}k / ${Math.round(fullText.length / 1000)}k chars)`;
        moreBtn.onclick = () => {
          _activeViewerShownChars = Math.min(fullText.length, _activeViewerShownChars + CHUNK);
          bodyEl.textContent = fullText.slice(0, _activeViewerShownChars);
          updateMoreBtn(true);
        };
      } else {
        moreBtn.style.display = 'none';
      }
    };

    const showSource = () => {
      if (iframeEl) iframeEl.style.display = 'none';
      if (renderedEl) renderedEl.style.display = 'none';
      if (guardEl) guardEl.style.display = 'none';
      bodyEl.style.display = 'block';
      updateMoreBtn(true);
      if (modeBtn) modeBtn.textContent = isHtml ? '🌐 Rendered' : '📄 Rendered';
    };

    const showRendered = () => {
      bodyEl.style.display = 'none';
      updateMoreBtn(false);
      if (modeBtn) modeBtn.textContent = isHtml ? '💻 Source' : '💻 Raw';

      if (isHtml && iframeEl) {
        if (renderedEl) renderedEl.style.display = 'none';
        const isLargeHtml = strippedFence.length > 2 * 1024 * 1024;
        if (isLargeHtml && guardEl && !iframeEl.getAttribute('srcdoc')) {
          iframeEl.style.display = 'none';
          const mb = (strippedFence.length / (1024 * 1024)).toFixed(1);
          const renderBtn = domEl('button', {
            style: 'padding:8px 14px;border-radius:6px;border:1px solid #0284c7;background:#0369a1;color:#f8fafc;font-size:12px;font-weight:600;cursor:pointer;'
          }, `🌐 Render Large HTML (${mb} MB)`);
          renderBtn.onclick = () => {
            guardEl.style.display = 'none';
            try {
              iframeEl.srcdoc = strippedFence;
            } catch (_) {
              revokeActiveViewerBlobUrl();
              const blob = new Blob([strippedFence], { type: 'text/html' });
              _activeViewerBlobUrl = URL.createObjectURL(blob);
              iframeEl.src = _activeViewerBlobUrl;
            }
            iframeEl.style.display = 'block';
          };
          guardEl.replaceChildren(
            domEl('div', { style: 'font-size:12px;color:#94a3b8;max-width:320px;' }, `This HTML Canvas is ${mb} MB. Render on click to keep the browser tab fast.`),
            renderBtn
          );
          guardEl.style.display = 'flex';
        } else {
          if (guardEl) guardEl.style.display = 'none';
          if (!iframeEl.getAttribute('srcdoc') && !iframeEl.getAttribute('src')) {
            try {
              iframeEl.srcdoc = strippedFence;
            } catch (_) {
              revokeActiveViewerBlobUrl();
              const blob = new Blob([strippedFence], { type: 'text/html' });
              _activeViewerBlobUrl = URL.createObjectURL(blob);
              iframeEl.src = _activeViewerBlobUrl;
            }
          }
          iframeEl.style.display = 'block';
        }
      } else if (renderedEl) {
        if (iframeEl) iframeEl.style.display = 'none';
        if (guardEl) guardEl.style.display = 'none';
        if (!renderedEl.dataset.renderedId || renderedEl.dataset.renderedId !== String(canvasId) || !renderedEl.hasChildNodes()) {
          const mdSlice = strippedFence.slice(0, 400000);
          try {
            renderMarkdownToDomNodes(mdSlice, renderedEl);
          } catch (renderErr) {
            console.warn('[Chat Context] Inline markdown render failed, falling back to raw text:', renderErr);
            showSource();
            return;
          }
          if (strippedFence.length > 400000) {
            renderedEl.appendChild(domEl('div', { style: 'margin-top:12px;padding:8px 10px;border:1px solid #334155;border-radius:6px;background:#0f172a;color:#94a3b8;font-size:11px;' }, 'Showing first 400k chars rendered. Switch to 💻 Raw for chunked full source.'));
          }
          renderedEl.dataset.renderedId = String(canvasId);
        }
        renderedEl.style.display = 'block';
      }
    };

    if (modeBtn) {
      modeBtn.style.display = 'inline-block';
      const isCodeOrText = ['code', 'text', 'json', 'python', 'js', 'sql'].includes(String(cv?.type || '').toLowerCase());
      let showingRendered = !isCodeOrText && getBehaviorPrefs().defaultCanvasView !== 'source';
      if (showingRendered) showRendered();
      else showSource();
      modeBtn.onclick = () => {
        showingRendered = !showingRendered;
        if (showingRendered) showRendered();
        else showSource();
      };
    } else {
      const isCodeOrText = ['code', 'text', 'json', 'python', 'js', 'sql'].includes(String(cv?.type || '').toLowerCase());
      if (!isCodeOrText && getBehaviorPrefs().defaultCanvasView !== 'source') showRendered();
      else showSource();
    }

    if (insBtn) {
      insBtn.onclick = () => {
        insertIntoGeminiPrompt(`# Canvas: ${cvTitle}\n\n${fullText}`, cvTitle, { raw: true, maxChars: 24000 });
      };
    }
    if (sumBtn) {
      sumBtn.onclick = () => {
        const prompt = `Please inspect the Canvas "${cvTitle}" (canvas_id: \`${canvasId}\`) using \`canvases(mode="get", canvas_id="${canvasId}")\` and write a concise summary covering: 1) its purpose, 2) key features/code components, and 3) any main conclusions or next steps.`;
        insertIntoGeminiPrompt(prompt, cvTitle, { raw: true, insertedToast: 'Inserted summary prompt.' });
      };
    }
    if (copyBtn) {
      copyBtn.onclick = () => copyTextToClipboard(`# ${cvTitle}\n\n${fullText}`, copyBtn);
    }
  }

  function decodeHtmlEntities(str) {
    if (!str) return '';
    return String(str)
      .replace(/&amp;/g, '&')
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'");
  }

  function cleanCanvasPreview(raw, ctype = '') {
    let text = decodeHtmlEntities(raw || '').trim();
    if (!text) return '';
    text = text.replace(/^```[a-zA-Z0-9_-]*\n?/i, '').replace(/```$/g, '').trim();
    if (!text) return '';
    if (ctype === 'gdrive_link' || text.startsWith('Google Workspace Artifact (')) {
      return '';
    }
    const isHtmlOrCode = (ctype === 'html' || ctype === 'code') || /^(<!doctype|<html|<head|<style|<script|<div|<span|\/\*|\{\s*")/i.test(text);
    if (isHtmlOrCode) {
      const pats = [
        /<meta\s+[^>]*name=["']description["'][^>]*content=["']([^"']{8,320})["']/i,
        /<meta\s+[^>]*content=["']([^"']{8,320})["'][^>]*name=["']description["']/i,
        /<!--\s*summary:\s*([^-]{8,320}?)\s*-->/i,
        /data-summary=["']([^"']{8,320})["']/i,
        /<summary[^>]*>([^<]{8,320})<\/summary>/i,
      ];
      for (const pat of pats) {
        const m = text.match(pat);
        if (m && m[1]) return m[1].replace(/\s+/g, ' ').trim().slice(0, 220);
      }
      return '';
    }
    if (/^(\/\*|:root\s*\{|function\s+|const\s+|import\s+)/i.test(text) || /--[a-z0-9-]+:\s*[^;]+;/i.test(text) || /\b(items-center|justify-center|rounded-lg|bg-gradient)\b/i.test(text)) {
      return '';
    }
    text = text
      .replace(/!\[([^\]]*)\]\([^)]+\)/g, '$1')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .replace(/^\s{0,3}#{1,6}\s+/gm, '')
      .replace(/(\*\*|__|`|\\)/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    return text.slice(0, 220);
  }

  function isHtmlOrCodeCanvasItem(item) {
    const t = String(item?.type || '').toLowerCase();
    const ttl = String(item?.title || '').toLowerCase();
    return t === 'html' || t === 'code' || /\.(html?|svg|jsx?|tsx?|css)$/i.test(ttl);
  }

  function buildMultiCanvasSummaryPrompt(canvasList) {
    const list = (canvasList || []).filter(c => c && c.id);
    if (!list.length) return '';
    const lines = list.map((c, idx) => `${idx + 1}. "${decodeHtmlEntities(c.title || 'Canvas')}" — \`canvases(mode="get", canvas_id="${c.id}")\``);
    return `Please inspect these ${list.length} Canvases using the MCP tool calls below and write a clear summary for each (1. purpose, 2. key features/code/UI components, 3. main takeaways or next steps), plus how they fit together:\n\n${lines.join('\n')}`;
  }


  const selectedChatItems = new Map();
  const autoReflectedAnnotationHashes = new Set();

  function buildReflectiveSummaryPrompt(targetList) {
    const entries = targetList.map((entry, idx) => {
      const sn = String(entry.snippet || '').replace(/\s+/g, ' ').trim().slice(0, 320);
      return `${idx + 1}. [${entry.target_type}] title="${entry.title}" | target_id="${entry.target_id}"${sn ? ` | preview="${sn}"` : ''}`;
    }).join('\n');
    const isSingle = targetList.length === 1;
    return (
      `Please summarize and tag ${isSingle ? 'this item' : `these ${targetList.length} items`} for my Chat Context memory:\n\n` +
      `${entries}\n\n` +
      `Instructions:\n` +
      `- If you have Chat Context MCP connected, inspect any full details as needed and save directly via \`canvases(mode="save_annotation", items=[...])\`.\n` +
      `- Otherwise (on Gemini Web / ChatGPT / Claude Web), output a single fenced JSON block labeled \`chat-context-annotations\` so the Chat Context extension auto-saves it automatically:\n` +
      '```chat-context-annotations\n' +
      `[{"target_type": "chat or canvas", "target_id": "exact target_id above", "summary": "1-3 concise sentences", "tags": ["general-tag-1", "general-tag-2"], "project_name": "optional project name"}]\n` +
      '```'
    );
  }

  function refreshChatBulkBar(visibleItems, type) {
    const selUnsumBtn = document.getElementById('ctx-chat-select-unsummarized-btn');
    const sumSelBtn = document.getElementById('ctx-chat-sum-selected-btn');
    const bulkInsertBtn = document.getElementById('ctx-bulk-insert-btn');
    const bulkCopyBtn = document.getElementById('ctx-bulk-copy-btn');
    const bulkNlmBtn = document.getElementById('ctx-bulk-nlm-btn');
    if (type !== 'related' && type !== 'search' && type !== 'chats') {
      if (selUnsumBtn) selUnsumBtn.style.display = 'none';
      if (sumSelBtn) sumSelBtn.style.display = 'none';
      return;
    }
    const selCount = selectedChatItems.size;
    if (bulkInsertBtn && !bulkInsertBtn.disabled) {
      bulkInsertBtn.textContent = selCount > 0 ? `📥 Insert Pack (${selCount})` : '📥 Insert Context Pack';
      bulkInsertBtn.title = selCount > 0
        ? `Insert Context Pack for ${selCount} selected chat(s)`
        : 'Insert Context Pack for top 5 visible chats (or check specific chats below)';
    }
    if (bulkCopyBtn && !bulkCopyBtn.disabled) {
      bulkCopyBtn.textContent = selCount > 0 ? `📋 Copy Pack (${selCount})` : '📋 Copy Pack';
      bulkCopyBtn.title = selCount > 0
        ? `Copy Context Pack for ${selCount} selected chat(s)`
        : 'Copy Context Pack for top 5 visible chats (or check specific chats below)';
    }
    if (bulkNlmBtn && !bulkNlmBtn.disabled) {
      bulkNlmBtn.textContent = selCount > 0 ? `📄 Upload Pack (${selCount})` : '📄 Upload Pack (.md)';
    }
    const unsummarized = (visibleItems || []).filter(it => {
      const id = it.chat_id || it.id;
      if (!id) return false;
      if (type === 'chats' && it.has_summary === undefined && it.summary === undefined) return false;
      return !(it.has_summary || (it.summary && String(it.summary).trim()));
    });
    if (selUnsumBtn) {
      selUnsumBtn.style.display = unsummarized.length ? 'inline-flex' : 'none';
      const allSel = unsummarized.length > 0 && unsummarized.every(it => selectedChatItems.has(it.chat_id || it.id));
      selUnsumBtn.textContent = allSel ? `☑ Unselect (${unsummarized.length})` : `☑️ Unsummarized (${unsummarized.length})`;
      selUnsumBtn.onclick = () => {
        if (allSel) {
          unsummarized.forEach(it => selectedChatItems.delete(it.chat_id || it.id));
        } else {
          unsummarized.forEach(it => selectedChatItems.set(it.chat_id || it.id, it));
        }
        document.querySelectorAll('.ctx-chat-select-chk').forEach((chk) => {
          const id = chk.dataset.chatId;
          chk.checked = selectedChatItems.has(id);
          const cardEl = chk.closest('.ctx-card');
          if (cardEl) cardEl.style.borderColor = chk.checked ? '#6d28d9' : '';
        });
        refreshChatBulkBar(visibleItems, type);
      };
    }
    if (sumSelBtn) {
      const n = selectedChatItems.size;
      sumSelBtn.style.display = n > 0 ? 'inline-flex' : 'none';
      sumSelBtn.textContent = `✨ Summarize Selected (${n})`;
      sumSelBtn.onclick = () => {
        const allSel = Array.from(selectedChatItems.entries());
        const cappedSel = allSel.slice(0, 15);
        if (allSel.length > 15) {
          showDrawerToast(`Capped batch summary to first 15 of ${allSel.length} selected chats.`, 'warn');
        }
        const list = cappedSel.map(([id, it]) => ({
          target_type: 'chat',
          target_id: id,
          title: decodeHtmlEntities(it.title || it.chat_title || 'Untitled'),
          snippet: it.why?.other || it.why?.this || it.snippet || it.text || '',
        }));
        const prompt = buildReflectiveSummaryPrompt(list);
        const res = insertIntoGeminiPrompt(prompt, `Summarize ${list.length} Chats`, { raw: true, maxChars: 24000, insertedToast: `Inserted batch summary prompt for ${list.length} chat(s) — reply will auto-save!` });
        sumSelBtn.textContent = res === 'inserted' ? '✓ Prompt Ready!' : '✓ Copied!';
        setTimeout(() => refreshChatBulkBar(visibleItems, type), 1600);
      };
    }
  }

  const _scannedPreLengths = new WeakMap();
  function scanAndAutoSaveAnnotations() {
    try {
      const blocks = document.querySelectorAll('pre code, code-block code, pre');
      blocks.forEach((el) => {
        const txtLen = el.textContent ? el.textContent.length : 0;
        if (_scannedPreLengths.get(el) === txtLen) return;
        _scannedPreLengths.set(el, txtLen);
        const txt = (el.textContent || '').trim();
        if (!txt || txt.length < 25 || txt.length > 120000) return;
        if (!txt.includes('"target_id"') || !txt.includes('"summary"')) return;
        // Skip our own prompt template placeholder
        if (txt.includes('"exact target_id above"') || txt.includes('"1-3 concise sentences"')) return;
        const startArr = txt.indexOf('[');
        const endArr = txt.lastIndexOf(']');
        const startObj = txt.indexOf('{');
        const endObj = txt.lastIndexOf('}');
        let jsonStr = '';
        if (startArr !== -1 && endArr > startArr) jsonStr = txt.slice(startArr, endArr + 1);
        else if (startObj !== -1 && endObj > startObj) jsonStr = '[' + txt.slice(startObj, endObj + 1) + ']';
        if (!jsonStr) return;
        const hashKey = `${jsonStr.length}:${jsonStr.slice(0, 80)}:${jsonStr.slice(-40)}`;
        if (autoReflectedAnnotationHashes.has(hashKey)) return;
        let parsed;
        try {
          parsed = JSON.parse(jsonStr);
        } catch (_e) {
          return; // Still streaming or invalid JSON — wait for next tick
        }
        if (!Array.isArray(parsed) || !parsed.length) return;
        const validItems = parsed.filter(it =>
          it && typeof it === 'object' &&
          typeof it.target_id === 'string' && it.target_id.trim() &&
          typeof it.summary === 'string' && it.summary.trim().length >= 8
        ).map(it => ({
          target_type: (String(it.target_type || 'chat').toLowerCase() === 'canvas') ? 'canvas' : 'chat',
          target_id: it.target_id.trim(),
          summary: it.summary.trim(),
          tags: Array.isArray(it.tags) ? it.tags : (it.tags && typeof it.tags === 'object' ? it.tags : undefined),
          project_name: it.project_name ? String(it.project_name).trim() : undefined,
        }));
        if (!validItems.length) return;
        autoReflectedAnnotationHashes.add(hashKey);
        safeSendMessage({ action: 'SAVE_ORGANIZE_ANNOTATION', payload: { items: validItems } }, (resp) => {
          const updatedCount = Number(resp?.data?.updated ?? (resp?.updated ?? 0));
          if (resp && (resp.ok || resp.success) && updatedCount > 0) {
            validItems.forEach(it => {
              selectedChatItems.delete(it.target_id);
              selectedCanvasItems.delete(it.target_id);
            });
            showDrawerToast(`✓ Auto-saved ${updatedCount} summary & tag annotation(s) to Chat Context!`, 'ok');
            if (drawerEl && drawerEl.classList.contains('open')) loadActiveTab();
          } else {
            autoReflectedAnnotationHashes.delete(hashKey);
            if (resp && (resp.ok || resp.success) && updatedCount === 0) {
              showDrawerToast('⚠️ Annotation did not match any stored chat/canvas (0 updated).', 'err');
            }
          }
        });
      });
    } catch (_e) {}
  }
  let _annotationScanInterval = setInterval(() => {
    if (document.visibilityState === 'visible') scanAndAutoSaveAnnotations();
  }, 4000);

  function refreshCanvasBulkBar(visibleItems) {
    const bar = document.getElementById('ctx-canvases-bulk-bar');
    if (!bar) return;
    if (currentTab !== 'canvases' || !Array.isArray(visibleItems) || !visibleItems.length) {
      bar.style.display = 'none';
      return;
    }
    bar.style.display = 'flex';
    const selHtmlBtn = document.getElementById('ctx-cv-select-htmls-btn');
    const clearBtn = document.getElementById('ctx-cv-clear-sel-btn');
    const sumSelBtn = document.getElementById('ctx-cv-sum-selected-btn');
    const sumChatBtn = document.getElementById('ctx-cv-sum-chat-htmls-btn');

    const visibleHtmls = visibleItems.filter(it => it.id && isHtmlOrCodeCanvasItem(it));
    const chatHtmls = visibleHtmls.filter(it => it.is_current_chat);
    const selCount = selectedCanvasItems.size;

    if (selHtmlBtn) {
      selHtmlBtn.style.display = visibleHtmls.length ? 'inline-block' : 'none';
      const allVisibleHtmlSelected = visibleHtmls.length > 0 && visibleHtmls.every(it => selectedCanvasItems.has(it.id));
      selHtmlBtn.textContent = allVisibleHtmlSelected ? `☑ Unselect HTMLs (${visibleHtmls.length})` : `☑️ Select HTMLs (${visibleHtmls.length})`;
      selHtmlBtn.onclick = () => {
        if (allVisibleHtmlSelected) {
          visibleHtmls.forEach(it => selectedCanvasItems.delete(it.id));
        } else {
          visibleHtmls.forEach(it => selectedCanvasItems.set(it.id, it));
        }
        document.querySelectorAll('.ctx-canvas-select-chk').forEach((chk) => {
          const id = chk.dataset.canvasId;
          chk.checked = selectedCanvasItems.has(id);
          const cardEl = chk.closest('.ctx-card');
          if (cardEl) cardEl.style.borderColor = chk.checked ? '#6d28d9' : '';
        });
        refreshCanvasBulkBar(visibleItems);
      };
    }

    if (clearBtn) {
      clearBtn.style.display = selCount > 0 ? 'inline-block' : 'none';
      clearBtn.onclick = () => {
        selectedCanvasItems.clear();
        document.querySelectorAll('.ctx-canvas-select-chk').forEach((chk) => {
          chk.checked = false;
          const cardEl = chk.closest('.ctx-card');
          if (cardEl) cardEl.style.borderColor = '';
        });
        refreshCanvasBulkBar(visibleItems);
      };
    }

    if (sumSelBtn) {
      sumSelBtn.style.display = selCount > 0 ? 'inline-block' : 'none';
      sumSelBtn.textContent = `✨ Summarize Selected (${selCount})`;
      sumSelBtn.onclick = () => {
        const allList = Array.from(selectedCanvasItems.values());
        const list = allList.slice(0, 10);
        if (allList.length > 10) {
          showDrawerToast(`Capped batch canvas summary to first 10 of ${allList.length} selected canvases.`, 'warn');
        }
        const prompt = buildMultiCanvasSummaryPrompt(list);
        if (prompt) insertIntoGeminiPrompt(prompt, `${list.length} Canvases`, { raw: true, maxChars: 24000, insertedToast: `Inserted summary prompt for ${list.length} Canvas(es).` });
      };
    }

    if (sumChatBtn) {
      sumChatBtn.style.display = chatHtmls.length > 0 ? 'inline-block' : 'none';
      sumChatBtn.textContent = `✨ All HTMLs in Chat (${chatHtmls.length})`;
      sumChatBtn.onclick = () => {
        const capped = chatHtmls.slice(0, 10);
        if (chatHtmls.length > 10) {
          showDrawerToast(`Capped batch canvas summary to first 10 of ${chatHtmls.length} HTML/code Canvas(es).`, 'warn');
        }
        const prompt = buildMultiCanvasSummaryPrompt(capped);
        if (prompt) insertIntoGeminiPrompt(prompt, `${capped.length} Chat HTMLs`, { raw: true, maxChars: 24000, insertedToast: `Inserted summary prompt for ${capped.length} HTML/code Canvas(es) in this chat.` });
      };
    }
  }

  // --- NotebookLM open-notebook duplicate & update-needed tracking ---
  const NLM_UPLOADS_LS_KEY = 'cc_nlm_uploads_v1';
  let _activeNbSources = { nbId: '', sources: [], loading: false, lastFetched: 0 };

  function isNotebookLMHost() {
    const h = window.location.hostname || '';
    return h.includes('notebooklm.google.com') || h.includes('notebook.google.com');
  }

  function getCurrentNotebookId() {
    const m = (window.location.pathname || '').match(/\/notebook\/([a-zA-Z0-9_-]+)/);
    return m ? m[1] : '';
  }

  function loadAllNlmUploadRecords() {
    try {
      const raw = safeStorageGet(NLM_UPLOADS_LS_KEY, '{}');
      const parsed = raw ? JSON.parse(raw) : {};
      return (parsed && typeof parsed === 'object') ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function loadNlmUploadRecords(nbId) {
    if (!nbId) return {};
    const all = loadAllNlmUploadRecords();
    const bucket = all[nbId];
    return (bucket && typeof bucket === 'object') ? bucket : {};
  }

  function saveNlmUploadRecord(nbId, itemKey, rec) {
    if (!nbId || !itemKey) return;
    try {
      const all = loadAllNlmUploadRecords();
      if (!all[nbId] || typeof all[nbId] !== 'object') all[nbId] = {};
      all[nbId][itemKey] = rec;
      safeStorageSet(NLM_UPLOADS_LS_KEY, JSON.stringify(all));
    } catch (_) {}
  }

  function normalizeNlmCompareTitle(raw, stripPlatformSuffix = false) {
    let s = decodeHtmlEntities(String(raw || '').trim());
    s = s.replace(/^created\s+gemini\s+canvas\s+titled\s+/i, '');
    s = s.replace(/\.(pdf|md|markdown|txt|docx?)$/i, '');
    if (stripPlatformSuffix) {
      s = s.replace(/\s*[-–—|]\s*(?:google\s+gemini|gemini|claude|chatgpt|notebooklm|antigravity)\s*$/i, '');
    }
    s = s.replace(/\s*\(\d+\)\s*$/, '');
    return s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  }

  function extractNlmVolumeTag(normStr) {
    const m = String(normStr || '').match(/\b(?:(vol(?:ume)?|part|pt|book|ch(?:apter)?)\s*([0-9]+|i{1,3}|iv|vi{0,3}|ix|x)|(ver(?:sion)?|v)\s*([0-9]+))\b/i);
    if (!m) return '';
    const rawK = (m[1] || m[4] || '').toLowerCase();
    const num = (m[2] || m[5] || '').toLowerCase();
    let k = rawK;
    if (rawK.startsWith('vol')) k = 'vol';
    else if (rawK === 'part' || rawK === 'pt') k = 'part';
    else if (rawK.startsWith('ch')) k = 'ch';
    else if (rawK.startsWith('v')) k = 'v';
    return `${k}:${num}`;
  }

  function titlesMatchForNotebook(aRaw, bRaw, stripPlatformSuffix = false) {
    const a = normalizeNlmCompareTitle(aRaw, stripPlatformSuffix);
    const b = normalizeNlmCompareTitle(bRaw, stripPlatformSuffix);
    if (!a || !b) return false;
    if (extractNlmVolumeTag(a) !== extractNlmVolumeTag(b)) return false;
    if (a === b) return true;
    const minLen = Math.min(a.length, b.length);
    if (minLen < 12) return false;
    const short = a.length <= b.length ? a : b;
    const long = a.length <= b.length ? b : a;
    if (short.length / Math.max(long.length, 1) < 0.72) return false;
    const escaped = short.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return new RegExp(`(?:^|\\s)${escaped}(?:$|\\s)`).test(long);
  }

  function scrapeLiveNotebookDomSources() {
    if (!isNotebookLMHost()) return [];
    const out = [];
    const seen = new Set();
    const container = document.querySelector('source-picker, section.source-panel, [class*="source-panel"], [aria-label*="Sources" i]') || document;
    container.querySelectorAll('.single-source-container, [class*="source-item"], [data-test-id*="source-item"], [class*="source-card"]').forEach((el) => {
      if (el.closest('#chat-context-widget, #chat-context-drawer')) return;
      const titleEl = el.querySelector('.source-title, .source-title-column, .gemini-chat-group-title');
      let name = titleEl ? (titleEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
      if (!name) {
        const textParts = [];
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walker.nextNode())) {
          const p = n.parentElement;
          if (!p || p.closest('mat-icon, .google-symbols, .material-icons, .material-symbols-outlined, mat-checkbox, button')) continue;
          const s = n.nodeValue.replace(/\s+/g, ' ').trim();
          if (s && s.length > 1 && !/^(more_vert|article|markdown|drive_pdf|label_auto|arrow_drop_down|Select all)$/i.test(s)) {
            textParts.push(s);
          }
        }
        name = textParts.join(' ').replace(/\s+/g, ' ').trim();
      }
      if (!name || name.length < 2) return;
      const key = name.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push({ title: name, source_type: /\.md\b/i.test(name) ? 'Markdown' : 'Source', fromDom: true });
    });
    return out;
  }

  function mergeNotebookSourceLists(...lists) {
    const byKey = new Map();
    for (const list of lists) {
      if (!Array.isArray(list)) continue;
      for (const s of list) {
        if (!s || !s.title) continue;
        const k = String(s.title).trim().toLowerCase();
        if (!k) continue;
        const prev = byKey.get(k);
        if (!prev) {
          byKey.set(k, { ...s });
        } else {
          byKey.set(k, {
            ...prev,
            ...s,
            source_id: s.source_id || prev.source_id || '',
            matched_canvas_id: s.matched_canvas_id || prev.matched_canvas_id || '',
            matched_chat_id: s.matched_chat_id || prev.matched_chat_id || '',
            updated: s.updated || prev.updated || '',
            fromDom: Boolean(prev.fromDom || s.fromDom),
            fromLiveUpload: Boolean(prev.fromLiveUpload || s.fromLiveUpload),
          });
        }
      }
    }
    return Array.from(byKey.values());
  }

  function getMergedNotebookSources(nbId) {
    const domSources = scrapeLiveNotebookDomSources();
    const cached = (_activeNbSources.nbId === nbId && Array.isArray(_activeNbSources.sources))
      ? _activeNbSources.sources
      : [];
    return mergeNotebookSourceLists(cached, domSources);
  }

  function refreshVisibleCardNotebookStates() {
    if (!isNotebookLMHost()) return;
    const content = document.getElementById('ctx-drawer-content');
    if (!content) return;
    content.querySelectorAll('.ctx-card').forEach((card) => {
      if (card._ctxItem && card._ctxType) {
        applyNlmCardState(card, card._ctxItem, card._ctxType);
      }
    });
  }

  async function refreshActiveNotebookSources(force = false) {
    if (!isNotebookLMHost()) return [];
    const nbId = getCurrentNotebookId();
    if (!nbId) return [];
    const now = Date.now();
    if (!force && _activeNbSources.loading && _activeNbSources.nbId === nbId) {
      return _activeNbSources.sources;
    }
    if (!force && _activeNbSources.nbId === nbId && (now - _activeNbSources.lastFetched) < 15000 && _activeNbSources.sources.length) {
      return _activeNbSources.sources;
    }

    const domNow = scrapeLiveNotebookDomSources();
    const liveUploads = (_activeNbSources.nbId === nbId)
      ? _activeNbSources.sources.filter((s) => s && s.fromLiveUpload)
      : [];
    _activeNbSources = {
      nbId,
      loading: true,
      lastFetched: _activeNbSources.nbId === nbId ? _activeNbSources.lastFetched : 0,
      sources: mergeNotebookSourceLists(domNow, _activeNbSources.nbId === nbId ? _activeNbSources.sources : []),
    };

    let dbSources = [];
    let rpcSources = [];
    try {
      const res = await sendMsgAsync({ action: 'GET_CHAT_DETAIL', chat_id: `notebooklm-${nbId}` });
      if (res && res.success && res.data && Array.isArray(res.data.notebook_sources)) {
        dbSources = res.data.notebook_sources;
      }
    } catch (_) {}

    if (force || (!dbSources.length && typeof fetchNotebookLMDataViaRpc === 'function')) {
      try {
        if (!force && _nlmRpcCache && _nlmRpcCache.nbId === nbId && _nlmRpcCache.data?.sources?.length) {
          rpcSources = _nlmRpcCache.data.sources;
        } else {
          const rpcData = await fetchNotebookLMDataViaRpc(nbId);
          if (rpcData && Array.isArray(rpcData.sources)) {
            _nlmRpcCache = { nbId, ts: Date.now(), data: rpcData };
            rpcSources = rpcData.sources;
          }
        }
      } catch (_) {}
    }

    if (getCurrentNotebookId() === nbId) {
      const freshDom = scrapeLiveNotebookDomSources();
      const merged = mergeNotebookSourceLists(dbSources, rpcSources, freshDom, liveUploads);
      _activeNbSources = {
        nbId,
        sources: merged,
        loading: false,
        lastFetched: Date.now(),
      };
      refreshVisibleCardNotebookStates();
    }
    return _activeNbSources.sources;
  }

  function getNotebookUploadState(item, type) {
    if (!isNotebookLMHost()) return { status: 'none', matchedSourceTitle: '', sourceId: '', uploadRec: null, reason: '' };
    const nbId = getCurrentNotebookId();
    if (!nbId) return { status: 'none', matchedSourceTitle: '', sourceId: '', uploadRec: null, reason: '' };

    const isCanvas = type === 'canvases';
    const itemId = isCanvas ? String(item.id || '') : String(item.chat_id || item.id || '');
    const itemTitle = decodeHtmlEntities(item.title || item.chat_title || '');
    const itemKey = `${isCanvas ? 'canvas' : 'chat'}:${itemId}`;
    const uploadRec = loadNlmUploadRecords(nbId)[itemKey] || null;
    const sources = getMergedNotebookSources(nbId);

    let matchedSrc = null;
    for (const src of sources) {
      if (!src || !src.title) continue;
      if (isCanvas) {
        if (src.matched_canvas_id && itemId && String(src.matched_canvas_id) === itemId) {
          matchedSrc = src;
          break;
        }
        if (uploadRec && uploadRec.sourceId && src.source_id && src.source_id === uploadRec.sourceId) {
          matchedSrc = src;
          break;
        }
        if (titlesMatchForNotebook(itemTitle, src.title, false)) {
          matchedSrc = src;
          break;
        }
      } else {
        if (src.matched_chat_id && !src.matched_canvas_id && itemId && String(src.matched_chat_id) === itemId) {
          matchedSrc = src;
          break;
        }
        if (uploadRec && uploadRec.sourceId && src.source_id && src.source_id === uploadRec.sourceId) {
          matchedSrc = src;
          break;
        }
        if (titlesMatchForNotebook(itemTitle, src.title, true)) {
          matchedSrc = src;
          break;
        }
      }
    }

    if (!matchedSrc && uploadRec && uploadRec.sourceTitle) {
      const recSrc = sources.find((s) => titlesMatchForNotebook(uploadRec.sourceTitle, s.title, !isCanvas));
      if (recSrc) matchedSrc = recSrc;
    }

    if (!matchedSrc) {
      return { status: 'none', matchedSourceTitle: '', sourceId: '', uploadRec, reason: '' };
    }

    const localUpdated = String(item.updated || '');
    const localChars = Number(item.char_len || 0);
    const localMsgs = Number(item.n_msgs || 0);
    const matchedTitle = String(matchedSrc.title || uploadRec?.sourceTitle || itemTitle);

    if (uploadRec) {
      if (localUpdated && uploadRec.updated && localUpdated > uploadRec.updated) {
        return { status: 'stale', matchedSourceTitle: matchedTitle, sourceId: matchedSrc.source_id || uploadRec.sourceId || '', uploadRec, reason: 'Modified locally since last upload' };
      }
      if (isCanvas && localChars > 0 && uploadRec.charLen > 0 && localChars !== uploadRec.charLen) {
        return { status: 'stale', matchedSourceTitle: matchedTitle, sourceId: matchedSrc.source_id || uploadRec.sourceId || '', uploadRec, reason: 'Content length changed since last upload' };
      }
      if (!isCanvas && localMsgs > 0 && uploadRec.nMsgs > 0 && localMsgs !== uploadRec.nMsgs) {
        return { status: 'stale', matchedSourceTitle: matchedTitle, sourceId: matchedSrc.source_id || uploadRec.sourceId || '', uploadRec, reason: 'New messages added since last upload' };
      }
      return { status: 'current', matchedSourceTitle: matchedTitle, sourceId: matchedSrc.source_id || uploadRec.sourceId || '', uploadRec, reason: `Uploaded to notebook as "${matchedTitle}"` };
    }

    const srcUpdatedMs = matchedSrc.updated ? Date.parse(String(matchedSrc.updated)) : NaN;
    const itemUpdatedMs = localUpdated ? Date.parse(localUpdated) : NaN;
    if (!Number.isNaN(srcUpdatedMs) && !Number.isNaN(itemUpdatedMs) && itemUpdatedMs > (srcUpdatedMs + 5000)) {
      return { status: 'stale', matchedSourceTitle: matchedTitle, sourceId: matchedSrc.source_id || '', uploadRec: null, reason: `Local version is newer than "${matchedTitle}" in notebook` };
    }
    return { status: 'current', matchedSourceTitle: matchedTitle, sourceId: matchedSrc.source_id || '', uploadRec: null, reason: `Already in notebook as "${matchedTitle}"` };
  }

  function applyNlmCardState(card, item, type) {
    if (!card) return;
    const isCanvas = type === 'canvases';
    const defaultLabel = isCanvas ? '📄 Upload .md' : '📄 Upload chat';
    const defaultTitle = isCanvas
      ? 'Upload as a named .md source file to this notebook'
      : 'Upload this chat transcript as a named .md source file to this notebook';
    const st = getNotebookUploadState(item, type);
    const statusBadge = card.querySelector('.ctx-nlm-status-badge');
    const nlmBtn = card.querySelector('[data-action="nlm-push"]');

    if (statusBadge) {
      if (st.status === 'current') {
        statusBadge.style.display = '';
        statusBadge.className = 'ctx-card-badge ctx-nlm-status-badge ctx-badge-in-nb';
        statusBadge.textContent = '✓ In Notebook';
        statusBadge.title = st.reason || `Already in notebook as "${st.matchedSourceTitle}"`;
      } else if (st.status === 'stale') {
        statusBadge.style.display = '';
        statusBadge.className = 'ctx-card-badge ctx-nlm-status-badge ctx-badge-nb-stale';
        statusBadge.textContent = '↻ Update needed';
        statusBadge.title = st.reason || `Local copy changed — update "${st.matchedSourceTitle}" in notebook`;
      } else {
        statusBadge.style.display = 'none';
        statusBadge.textContent = '';
        statusBadge.title = '';
      }
    }

    if (nlmBtn && !nlmBtn.dataset.uploading) {
      nlmBtn.classList.remove('nlm-in-nb', 'nlm-update');
      if (st.status === 'current') {
        nlmBtn.textContent = '✓ In Notebook';
        nlmBtn.classList.add('nlm-in-nb');
        nlmBtn.disabled = true;
        nlmBtn.title = st.reason || `Already uploaded as "${st.matchedSourceTitle}"`;
      } else if (st.status === 'stale') {
        nlmBtn.textContent = '↻ Update in Notebook';
        nlmBtn.classList.add('nlm-update');
        nlmBtn.disabled = false;
        nlmBtn.title = `${st.reason || 'Local copy modified'}. Uploads new version — remember to delete old "${st.matchedSourceTitle}" from Sources.`;
      } else {
        nlmBtn.textContent = defaultLabel;
        nlmBtn.disabled = false;
        nlmBtn.title = defaultTitle;
      }
    }
  }

  function renderCards(items, type, meta = {}) {
    const content = document.getElementById('ctx-drawer-content');
    const bulkBar = document.getElementById('ctx-bulk-bar');
    if (!content) return;

    if (!items || items.length === 0) {
      refreshCanvasBulkBar([]);
      showEmptyState(type === 'canvases' ? 'No canvases found yet' : 'No matching results found');
      if (type === 'search' && meta.degraded === 'lexical_only') {
        content.prepend(domEl('div', { className: 'ctx-degraded-notice' }, '⚡ Lexical-only mode (embedder warming up)'));
      }
      if (type === 'search' && !drawerSearchIncludeWeak && currentQuery) {
        const emptyBox = content.querySelector('.ctx-empty-state');
        if (emptyBox) {
          const weakFallbackBtn = domEl('button', {
            className: 'ctx-btn-secondary',
            style: 'margin-top:10px;padding:6px 12px;font-size:12px;',
            onclick: () => {
              drawerSearchIncludeWeak = true;
              safeStorageSet('chat_ctx_drawer_search_weak', '1');
              updateSearchControlUI();
              executeSearch(currentQuery);
            }
          }, '🔓 Show weak / broad matches');
          emptyBox.appendChild(weakFallbackBtn);
        }
      }
      return;
    }

    if (bulkBar) bulkBar.style.display = (type === 'related' || type === 'search' || type === 'chats') ? 'flex' : 'none';
    refreshChatBulkBar(items, type);
    refreshCanvasBulkBar(type === 'canvases' ? items : []);

    content.replaceChildren();
    if (type === 'search' && meta.degraded === 'lexical_only') {
      content.appendChild(domEl('div', { className: 'ctx-degraded-notice' }, '⚡ Lexical-only mode (embedder warming up)'));
    }
    if (type === 'related') { relatedScoreByChatId.clear(); items.forEach(it => { const id = it.chat_id || it.id; if (id) relatedScoreByChatId.set(id, typeof it.score === 'number' ? it.score : 0.5); }); }
    if (isNotebookLMHost()) {
      const nbId = getCurrentNotebookId();
      if (nbId && (_activeNbSources.nbId !== nbId || (Date.now() - _activeNbSources.lastFetched) > 30000)) {
        refreshActiveNotebookSources(false);
      }
    }
    items.forEach((item, idx) => {
      const card = document.createElement('div');
      card.className = 'ctx-card';
      card._ctxItem = item;
      card._ctxType = type;

      const cid = item.chat_id || item.id;
      const title = decodeHtmlEntities(item.title || item.chat_title || 'Untitled');
      const score = (typeof item.score === 'number' && !Number.isNaN(item.score)) ? `${Math.min(100, Math.round(item.score * 100))}% match` : null;
      const rawType = item.type ? String(item.type).toLowerCase() : '';
      const isMdCanvas = type === 'canvases' && (!rawType || rawType === 'markdown' || rawType === 'md');
      const showTitleMdSuffix = isMdCanvas && !/\.md$/i.test(title);
      const typeBadge = (() => {
        if (!item.type) return null;
        const t = String(item.type).toLowerCase();
        if (t === 'markdown' || t === 'md') return '🎨 md';
        if (t === 'skill') return '🧩 skill';
        if (t === 'skill_ref') return '🧩 skill (closed)';
        if (t === 'document') return '📄 document';
        if (t === 'file_ref') return '📎 file';
        if (t === 'code') return '💻 code';
        if (t === 'html') return '🌐 html';
        if (t === 'gdrive_link') return '🔗 gdrive';
        return `🎨 ${String(item.type)}`;
      })();
      const currentBadge = (type === 'canvases' && item.is_current_chat) ? domEl('span', { className: 'ctx-card-badge ctx-badge-score' }, '📌 This Chat') : null;
      const sizeBadge = (type === 'canvases' && item.char_len) ? domEl('span', { className: 'ctx-card-badge ctx-badge-chunks' }, `${(item.char_len / 1000).toFixed(1)}k chars`) : null;
      const canvasMatchBadge = (type === 'search' && item.matched_canvas_title) ? domEl('span', { className: 'ctx-card-badge ctx-badge-canvas', title: `Canvas: ${item.matched_canvas_title}` }, `🎨 ${String(item.matched_canvas_title).slice(0, 22)}`) : null;
      const dateBadge = item.updated ? domEl('span', { className: 'ctx-card-badge ctx-badge-date', title: `Caught: ${item.updated}` }, `🕒 ${item.updated.slice(0, 10)}`) : null;
      const sourceBadge = item.source ? domEl('span', { className: 'ctx-card-badge ctx-badge-source' }, item.source) : null;
      const topicBadge = item.topic_name ? domEl('span', {
        className: 'ctx-card-badge ctx-badge-topic',
        title: `Filter by topic: ${item.topic_name}`,
        'data-topic-id': String(item.topic_id ?? ''),
        'data-topic-name': item.topic_name,
      }, `🏷️ ${item.topic_name.slice(0, 25)}`) : null;
      const chunksBadge = (item.matching_chunks && item.matching_chunks > 1) ? domEl('span', { className: 'ctx-card-badge ctx-badge-chunks' }, `📄 ${item.matching_chunks}`) : null;
      const cardFilesBadge = (Array.isArray(item.served_files) && item.served_files.length > 0)
        ? domEl('span', {
            className: 'ctx-card-badge ctx-badge-chunks',
            title: `Served files: ${item.served_files.map(f => f.filename || f).join(', ')}`,
          }, `📦 ${item.served_files.length}`)
        : null;
      const cardCanvasesBadge = (type !== 'canvases' && Array.isArray(item.canvas_titles) && item.canvas_titles.length > 0)
        ? domEl('span', {
            className: 'ctx-card-badge ctx-badge-canvas',
            title: `Canvases: ${item.canvas_titles.join(', ')}`,
          }, `🎨 ${item.canvas_titles.length}`)
        : null;

      let snippet = '';
      if (type === 'related') {
        snippet = item.why?.other || '';
        if (!snippet && item.updated) snippet = `Last active: ${item.updated.slice(0, 10)}`;
      } else if (type === 'search') {
        snippet = (item.snippet || item.text || '').replace(/^\[Chat:[^\]]+\]\s*/i, '');
      } else if (type === 'chats') {
        const parts = [];
        if (item.n_msgs) parts.push(`${item.n_msgs} msgs`);
        if (item.n_canvases) parts.push(`🎨 ${item.n_canvases} canvas${item.n_canvases === 1 ? '' : 'es'}`);
        snippet = parts.join(' · ');
      } else if (type === 'canvases') {
        snippet = cleanCanvasPreview(item.preview || '', item.type || '');
      }

      const cardChildren = [
        domEl('div', { className: 'ctx-card-header' },
          domEl('div', { style: 'display:flex;align-items:flex-start;gap:7px;flex:1;min-width:0;' },
            (type === 'canvases' && item.id) ? domEl('input', {
              type: 'checkbox',
              className: 'ctx-canvas-select-chk',
              'data-canvas-id': String(item.id),
              checked: selectedCanvasItems.has(item.id) ? 'checked' : null,
              title: 'Select Canvas for multi-summary',
              style: 'margin-top:3px;accent-color:#8b5cf6;cursor:pointer;flex-shrink:0;',
              onclick: (e) => { e.stopPropagation(); },
              onchange: (e) => {
                if (e.target.checked) selectedCanvasItems.set(item.id, item);
                else selectedCanvasItems.delete(item.id);
                card.style.borderColor = e.target.checked ? '#6d28d9' : '';
                refreshCanvasBulkBar(items);
              }
            }) : null,
            ((type === 'related' || type === 'search' || type === 'chats') && cid) ? domEl('input', {
              type: 'checkbox',
              className: 'ctx-chat-select-chk',
              'data-chat-id': String(cid),
              checked: selectedChatItems.has(cid) ? 'checked' : null,
              title: 'Select Chat for Context Pack or multi-summary',
              style: 'margin-top:3px;accent-color:#8b5cf6;cursor:pointer;flex-shrink:0;',
              onclick: (e) => { e.stopPropagation(); },
              onchange: (e) => {
                if (e.target.checked) selectedChatItems.set(cid, item);
                else selectedChatItems.delete(cid);
                card.style.borderColor = e.target.checked ? '#6d28d9' : '';
                refreshChatBulkBar(items, type);
              }
            }) : null,
            showTitleMdSuffix
              ? domEl('div', { className: 'ctx-card-title', title: `${title}.md` },
                  domEl('span', { className: 'ctx-card-title-text' }, title),
                  domEl('span', { className: 'ctx-card-title-ext' }, '.md')
                )
              : domEl('div', { className: 'ctx-card-title', title },
                  domEl('span', { className: 'ctx-card-title-text' }, title)
                )
          ),
          domEl('div', { style: 'display:flex;gap:4px;align-items:center;flex-wrap:wrap;justify-content:flex-start;' },
            (item.has_summary || (item.summary && String(item.summary).trim()))
              ? domEl('span', { className: 'ctx-card-badge ctx-badge-summarized', title: item.summarized_at ? `Summarized: ${item.summarized_at}` : 'Summary saved in Chat Context' }, '✓ Summarized')
              : ((type === 'chats' && item.has_summary === undefined && item.summary === undefined)
                ? null
                : domEl('span', { className: 'ctx-card-badge ctx-badge-unsummarized', title: 'No saved summary yet — click ✨ Summary to generate & save via MCP' }, '○ No summary')),
            item.project_name ? domEl('span', { className: 'ctx-card-badge ctx-badge-project', title: `Project: ${item.project_name}` }, `📁 ${String(item.project_name).slice(0, 22)}`) : null,
            currentBadge,
            canvasMatchBadge,
            cardFilesBadge,
            cardCanvasesBadge,
            topicBadge,
            chunksBadge,
            sourceBadge,
            dateBadge,
            score ? domEl('span', { className: 'ctx-card-badge ctx-badge-score' }, score) : null,
            isNotebookLMHost() ? domEl('span', { className: 'ctx-card-badge ctx-nlm-status-badge', style: 'display:none;' }, '') : null
          )
        ),
        (type === 'canvases' && (item.chat_title || item.chat_id || item.chat_url)) ? domEl('div', { className: 'ctx-card-meta', style: 'display:flex;align-items:center;gap:6px;flex-wrap:wrap;' },
          domEl('span', { style: 'color:#cbd5e1;font-size:11px;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;', title: item.chat_title || 'Source Chat' }, `💬 From chat: ${item.chat_title || 'Source Chat'}`),
          (item.chat_url && /^https?:\/\//i.test(item.chat_url))
            ? domEl('button', {
                style: 'background:#1e293b;border:1px solid #334155;border-radius:4px;padding:1px 6px;color:#93c5fd;font-size:10px;cursor:pointer;',
                title: 'Open original chat URL',
                onclick: (e) => {
                  e.stopPropagation();
                  openExternalTarget(item.chat_url);
                }
              }, '↗ Chat URL')
            : null,
          item.chat_id
            ? domEl('button', {
                style: 'background:#1e3a8a;border:1px solid #1d4ed8;border-radius:4px;padding:1px 6px;color:#dbeafe;font-size:10px;cursor:pointer;',
                title: 'Open this chat & canvas in Dashboard',
                onclick: (e) => {
                  e.stopPropagation();
                  openDashboardTarget(`/?chat=${encodeURIComponent(item.chat_id)}&canvas=${encodeURIComponent(item.id || '')}#canvas-${encodeURIComponent(item.id || '')}`);
                }
              }, '🧭 Dashboard')
            : null
        ) : null,
        (item.why?.shared && item.why.shared.length) ? domEl('div', { className: 'ctx-card-meta' }, domEl('span', null, `🔗 Shared: ${item.why.shared.join(', ')}`)) : null,
        (Array.isArray(item.tags) && item.tags.length > 0) ? domEl('div', { className: 'ctx-tag-row' },
          ...item.tags.slice(0, 8).map(t => domEl('span', { className: 'ctx-tag-pill' }, `#${t}`))
        ) : null,
        (item.summary && String(item.summary).trim())
          ? domEl('div', { className: 'ctx-card-snippet', style: 'border-left:2px solid #10b981;padding-left:8px;color:#e2e8f0;', title: 'Saved AI summary (click to expand/collapse)' }, String(item.summary).trim())
          : (snippet ? domEl('div', { className: 'ctx-card-snippet', title: 'Click to expand/collapse' }, snippet) : null),
        domEl('div', { className: 'ctx-card-actions' },
          domEl('button', {
            className: 'ctx-card-btn insert',
            'data-action': 'insert',
            title: type === 'canvases'
              ? 'Fetch and paste the full Canvas into the prompt'
              : 'Insert compact continuation brief (Locked Decisions + Open Loops + sampled turns)',
          }, type === 'canvases' ? '📥 Insert Full' : '📥 Insert Brief'),
          domEl('button', {
            className: 'ctx-card-btn',
            'data-action': 'link',
            title: type === 'canvases' ? 'Paste a clean Canvas link / MCP reference' : 'Paste a clean Chat link / MCP reference',
          }, '🔗 Link'),
          ((type === 'canvases' && item.id) || ((type === 'related' || type === 'search' || type === 'chats') && cid)) ? domEl('button', {
            className: 'ctx-card-btn',
            'data-action': 'summary',
            title: type === 'canvases'
              ? 'Ask the AI to summarize, tag, and save this Canvas automatically via MCP'
              : 'Ask the AI to summarize, tag, and save this Chat automatically via MCP',
          }, (item.has_summary || item.summary) ? '↻ Re-summarize' : '✨ Summary') : null,
          isNotebookLMHost()
            ? domEl('button', {
                className: 'ctx-card-btn nlm-push',
                'data-action': 'nlm-push',
                title: type === 'canvases'
                  ? 'Upload as a named .md source file to this notebook'
                  : 'Upload this chat transcript as a named .md source file to this notebook',
              }, type === 'canvases' ? '📄 Upload .md' : '📄 Upload chat')
            : null,
          domEl('button', { className: 'ctx-card-btn', 'data-action': 'copy' }, '📋 Copy'),
          domEl('button', { className: 'ctx-card-btn', 'data-action': 'view', title: type === 'canvases' ? 'Open full Canvas in sidebar' : 'Open original chat on AI web' }, type === 'canvases' ? '👁️ View' : '↗ View'),
          (cid || item.chat_id) ? domEl('button', { className: 'ctx-card-btn', 'data-action': 'dashboard', title: 'Open this chat in Chat Context Dashboard' }, '🧭 Dashboard') : null,
          (typeBadge || sizeBadge) ? domEl('div', { className: 'ctx-card-footer-meta' },
            typeBadge ? domEl('span', { className: 'ctx-card-badge ctx-badge-canvas' }, typeBadge) : null,
            sizeBadge
          ) : null
        )
      ].filter(Boolean);
      if ((type === 'related' || type === 'search' || type === 'chats') && cid && selectedChatItems.has(cid)) {
        card.style.borderColor = '#6d28d9';
      }
      card.replaceChildren(...cardChildren);

      // Topic badge click to filter
      const topicEl = card.querySelector('.ctx-badge-topic');
      if (topicEl) {
        topicEl.onclick = (e) => {
          e.stopPropagation();
          drawerSearchTopicId = topicEl.dataset.topicId ? parseInt(topicEl.dataset.topicId, 10) : null;
          drawerSearchTopicName = topicEl.dataset.topicName || '';
          const liveQ = document.getElementById('ctx-search-input')?.value.trim() || '';
          currentQuery = liveQ;
          if (currentTab !== 'search') switchTab('search', false);
          updateSearchControlUI();
          if (liveQ) executeSearch(liveQ);
          else showEmptyState(`Filtered by topic "${drawerSearchTopicName}" — type a query to search`);
        };
      }

      // Toggle expand on snippet click & highlight query terms in Search snippets (Trusted-Types & XSS safe)
      const snipEl = card.querySelector('.ctx-card-snippet');
      if (snipEl) {
        if (type === 'search' && snippet && currentQuery) {
          renderHighlightedSnippet(snipEl, snippet, currentQuery);
        }
        snipEl.onclick = () => snipEl.classList.toggle('expanded');
      }

      // Action buttons
      const nlmBtn = card.querySelector('[data-action="nlm-push"]');
      if (nlmBtn) {
        applyNlmCardState(card, item, type);
        nlmBtn.onclick = async (e) => {
          e.stopPropagation();
          const currentState = getNotebookUploadState(item, type);
          if (currentState.status === 'current') {
            showDrawerToast(`Already in this notebook as "${currentState.matchedSourceTitle}".`, 'info');
            return;
          }
          const nbId = getCurrentNotebookId();
          const isCanvas = type === 'canvases';
          const isUpdating = currentState.status === 'stale';
          const prevSourceTitle = currentState.matchedSourceTitle || '';
          const itemId = isCanvas ? String(item.id || '') : String(cid || item.chat_id || item.id || '');
          const itemKey = `${isCanvas ? 'canvas' : 'chat'}:${itemId}`;

          nlmBtn.dataset.uploading = '1';
          nlmBtn.disabled = true;
          nlmBtn.textContent = isUpdating ? '⏳ Updating...' : '⏳ Uploading...';
          showDrawerToast(isUpdating ? `Uploading updated "${title}"...` : `Uploading "${title}"...`, 'info');

          try {
            let uploadTitle = title;
            let uploadText = '';
            const metaSnap = {
              updated: String(item.updated || ''),
              charLen: Number(item.char_len || 0),
              nMsgs: Number(item.n_msgs || 0),
            };
            if (isCanvas) {
              if (item.content && String(item.content).trim().length >= 40) {
                uploadText = String(item.content);
              } else if (item.id) {
                const cvRes = await sendMsgAsync({ action: 'GET_CANVAS_FULL', canvas_id: item.id });
                uploadText = cvRes?.canvas?.content || '';
                if (!uploadText) {
                  nlmBtn.textContent = '✕ Failed';
                  showDrawerToast(`Could not load full canvas "${title}" (${cvRes?.error || 'empty content'}).`, 'err');
                  setTimeout(() => {
                    delete nlmBtn.dataset.uploading;
                    applyNlmCardState(card, item, type);
                  }, 2600);
                  return;
                }
                metaSnap.charLen = uploadText.length;
                if (cvRes?.canvas?.updated) metaSnap.updated = String(cvRes.canvas.updated);
              } else {
                uploadText = snippet || '';
              }
            } else {
              const res = await sendMsgAsync({ action: 'GET_CHAT_DETAIL', chat_id: cid });
              if (!res || !res.success || !res.data) {
                nlmBtn.textContent = '✕ Failed';
                showDrawerToast(`Could not load chat from server (${res?.error || 'server offline'}).`, 'err');
                setTimeout(() => {
                  delete nlmBtn.dataset.uploading;
                  applyNlmCardState(card, item, type);
                }, 2600);
                return;
              }
              const msgsArr = res.data.messages || [];
              uploadText = msgsArr.map((m) => `**${m.role}:** ${m.text}`).join('\n\n') || snippet || '';
              uploadTitle = res.data.title || title || cid;
              metaSnap.nMsgs = msgsArr.length;
              metaSnap.charLen = uploadText.length;
              if (res.data.updated) metaSnap.updated = String(res.data.updated);
            }

            const out = await pushFileToNotebookLM(uploadTitle, uploadText);
            if (!out || !out.ok) {
              nlmBtn.textContent = '✕ Failed';
              showDrawerToast(`Upload failed: ${out?.error || 'unknown error'}`, 'err');
              setTimeout(() => {
                delete nlmBtn.dataset.uploading;
                applyNlmCardState(card, item, type);
              }, 2600);
              return;
            }
            if (out.method === 'download') {
              nlmBtn.textContent = '⬇ Saved .md';
              const extra = isUpdating && prevSourceTitle ? ` Then delete old "${prevSourceTitle}" from Sources.` : '';
              showDrawerToast(`Downloaded "${out.filename}" — drop it into the open Add Sources dialog.${extra}`, 'info');
              setTimeout(() => {
                delete nlmBtn.dataset.uploading;
                applyNlmCardState(card, item, type);
              }, 2600);
              return;
            }

            const uploadedName = out.filename || uploadTitle;
            if (nbId) {
              saveNlmUploadRecord(nbId, itemKey, {
                itemId,
                itemType: isCanvas ? 'canvas' : 'chat',
                title: uploadTitle,
                sourceTitle: uploadedName,
                sourceId: out.sourceId || '',
                uploadedAt: new Date().toISOString(),
                updated: metaSnap.updated,
                charLen: metaSnap.charLen,
                nMsgs: metaSnap.nMsgs,
              });
              _activeNbSources.nbId = nbId;
              _activeNbSources.sources = mergeNotebookSourceLists(_activeNbSources.sources || [], [{
                title: uploadedName,
                source_id: out.sourceId || '',
                matched_canvas_id: isCanvas ? itemId : '',
                matched_chat_id: isCanvas ? String(item.chat_id || '') : itemId,
                updated: new Date().toISOString(),
                fromLiveUpload: true,
              }]);
              if (typeof _nlmRpcCache === 'object' && _nlmRpcCache) {
                _nlmRpcCache = { nbId: '', ts: 0, data: null };
              }
            }

            if (isUpdating) {
              nlmBtn.textContent = '✓ Updated!';
              showDrawerToast(`Uploaded updated "${uploadedName}". Delete old "${prevSourceTitle}" from Sources to avoid duplicates.`, 'warn');
            } else {
              nlmBtn.textContent = '✓ Uploaded!';
              showDrawerToast(`Uploaded "${uploadedName}" to notebook.`, 'ok');
            }
            setTimeout(() => {
              delete nlmBtn.dataset.uploading;
              applyNlmCardState(card, item, type);
            }, 1800);
          } catch (err) {
            nlmBtn.textContent = '✕ Failed';
            showDrawerToast(`Upload failed: ${err?.message || 'unknown error'}`, 'err');
            setTimeout(() => {
              delete nlmBtn.dataset.uploading;
              applyNlmCardState(card, item, type);
            }, 2600);
          }
        };
      }
      const insertBtn = card.querySelector('[data-action="insert"]');
      insertBtn.onclick = async (e) => {
        if (e) e.stopPropagation();
        if (!insertBtn.dataset.origLabel) insertBtn.dataset.origLabel = insertBtn.textContent;
        const orig = insertBtn.dataset.origLabel;
        if (type === 'canvases' && item.id) {
          insertBtn.disabled = true;
          insertBtn.textContent = '⏳ Loading...';
          try {
            const resp = await sendMsgAsync({ action: 'GET_CANVAS_FULL', canvas_id: item.id });
            const fullContent = resp?.canvas?.content || '';
            if (fullContent) {
              const payload = `# Canvas: ${title} [canvas_id: ${item.id}]\n\n${fullContent}`;
              const res = insertIntoGeminiPrompt(payload, title, { raw: true, maxChars: 10000 });
              insertBtn.textContent = res === 'inserted' ? '✓ Inserted Full!' : '✓ Copied Full!';
            } else {
              insertBtn.textContent = '✕ Empty';
            }
          } catch (_) {
            insertBtn.textContent = '✕ Failed';
          } finally {
            insertBtn.disabled = false;
            clearTimeout(insertBtn._resetTimer);
            insertBtn._resetTimer = setTimeout(() => { if (insertBtn) insertBtn.textContent = orig; }, 1600);
          }
          return;
        }
        if ((type === 'related' || type === 'search' || type === 'chats') && cid) {
          insertBtn.disabled = true;
          insertBtn.textContent = '⏳ Loading...';
          try {
            const res = await sendMsgAsync({
              action: 'CONTINUE_CHAT',
              chat_id: cid,
              token_budget: 1400,
              include_related_sessions: false,
              compact: true,
            });
            if (!res || !res.success || !res.data) {
              insertBtn.textContent = '✕ Failed';
              showDrawerToast(`Could not load continuation brief (${res?.error || 'server offline'}).`, 'err');
            } else if (res.data.found === false) {
              insertBtn.textContent = '✕ Not found';
              showDrawerToast(res.data.error || 'Chat not found for continuation.', 'warn');
            } else {
              const brief = (typeof res.data.continuation_brief === 'string' && res.data.continuation_brief.trim())
                ? res.data.continuation_brief.trim()
                : '';
              if (!brief) {
                insertBtn.textContent = '✕ Empty';
                showDrawerToast('Continuation brief was empty.', 'warn');
              } else {
                const outcome = insertIntoGeminiPrompt(brief, title, {
                  raw: true,
                  insertedToast: `Inserted continuation brief for "${title}".`,
                  copiedToast: `No prompt box found — copied continuation brief for "${title}" to clipboard.`,
                });
                insertBtn.textContent = outcome === 'inserted' ? '✓ Inserted Brief!' : '✓ Copied!';
              }
            }
          } catch (err) {
            insertBtn.textContent = '✕ Failed';
            showDrawerToast(`Insert brief failed: ${err?.message || 'unknown error'}`, 'err');
          } finally {
            insertBtn.disabled = false;
            clearTimeout(insertBtn._resetTimer);
            insertBtn._resetTimer = setTimeout(() => { if (insertBtn) insertBtn.textContent = orig; }, 1800);
          }
          return;
        }
        const res = insertIntoGeminiPrompt(snippet || title, title);
        insertBtn.textContent = res === 'inserted' ? '✓ Inserted!' : '✓ Copied!';
        clearTimeout(insertBtn._resetTimer);
        insertBtn._resetTimer = setTimeout(() => { if (insertBtn) insertBtn.textContent = orig; }, 1500);
      };

      const linkBtn = card.querySelector('[data-action="link"]');
      if (linkBtn) {
        linkBtn.onclick = () => {
          if (!linkBtn.dataset.origLabel) linkBtn.dataset.origLabel = linkBtn.textContent;
          const orig = linkBtn.dataset.origLabel;
          const cvChatUrl = item.chat_url || item.url || '';
          const linkText = type === 'canvases'
            ? `[[CANVAS: ${title}]] (canvas_id: \`${item.id || ''}\`${cvChatUrl ? `, chat: ${cvChatUrl}` : ''})`
            : `${item.url ? `[${title}](${item.url})` : title} (chat_id: \`${cid || ''}\`)`;
          const res = insertIntoGeminiPrompt(linkText, title, { raw: true, insertedToast: 'Inserted link into prompt.' });
          linkBtn.textContent = res === 'inserted' ? '✓ Linked!' : '✓ Copied!';
          clearTimeout(linkBtn._resetTimer);
          linkBtn._resetTimer = setTimeout(() => { if (linkBtn) linkBtn.textContent = orig; }, 1500);
        };
      }

      const copyBtn = card.querySelector('[data-action="copy"]');
      copyBtn.onclick = async () => {
        if (type === 'canvases' && item.id) {
          try {
            const resp = await sendMsgAsync({ action: 'GET_CANVAS_FULL', canvas_id: item.id });
            const fullContent = resp?.canvas?.content || '';
            if (fullContent) {
              copyTextToClipboard(`# ${title}\n\n${fullContent}`, copyBtn);
              return;
            }
          } catch (_) {}
        }
        const textToCopy = `${title}${item.url ? ` (${item.url})` : ''}\n${snippet}`;
        copyTextToClipboard(textToCopy, copyBtn);
      };

      const summaryBtn = card.querySelector('[data-action="summary"]');
      if (summaryBtn) {
        summaryBtn.onclick = () => {
          const isCanvasCard = (type === 'canvases' && item.id);
          const targetId = isCanvasCard ? item.id : (cid || item.chat_id || item.id || '');
          const prompt = buildReflectiveSummaryPrompt([{
            target_type: isCanvasCard ? 'canvas' : 'chat',
            target_id: targetId,
            title: title,
            snippet: snippet || '',
          }]);
          const res = insertIntoGeminiPrompt(prompt, title, { raw: true, insertedToast: 'Inserted auto-saving summary prompt (works on Web & MCP).' });
          if (!summaryBtn.dataset.origLabel) summaryBtn.dataset.origLabel = summaryBtn.textContent;
          const origLbl = summaryBtn.dataset.origLabel;
          summaryBtn.textContent = res === 'inserted' ? '✓ Prompt Ready!' : '✓ Copied!';
          setTimeout(() => { if (summaryBtn) summaryBtn.textContent = origLbl; }, 1500);
        };
      }

      const resolveChatWebUrl = (it) => {
        const direct = String(it?.url || it?.chat_url || '').trim();
        if (/^https?:\/\//i.test(direct)) return direct;
        const rawCid = String(it?.chat_id || it?.id || '').trim();
        const src = String(it?.source || '').trim().toLowerCase();
        if (!rawCid) return '';
        if (src === 'gemini' || rawCid.startsWith('gemini-')) {
          const rid = rawCid.startsWith('gemini-') ? rawCid.slice(7) : rawCid;
          return rid ? `https://gemini.google.com/app/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'chatgpt' || rawCid.startsWith('chatgpt-')) {
          const rid = rawCid.startsWith('chatgpt-') ? rawCid.slice(8) : rawCid;
          return rid ? `https://chatgpt.com/c/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'claude' || rawCid.startsWith('claude-')) {
          const rid = rawCid.startsWith('claude-') ? rawCid.slice(7) : rawCid;
          return rid ? `https://claude.ai/chat/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'notebooklm' || rawCid.startsWith('notebooklm-')) {
          const rid = rawCid.startsWith('notebooklm-') ? rawCid.slice(11) : rawCid;
          return rid ? `https://notebooklm.google.com/notebook/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'perplexity' || rawCid.startsWith('perplexity-')) {
          const rid = rawCid.startsWith('perplexity-') ? rawCid.slice(11) : rawCid;
          return rid ? `https://www.perplexity.ai/search/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'grok' || rawCid.startsWith('grok-')) {
          const rid = rawCid.startsWith('grok-') ? rawCid.slice(5) : rawCid;
          return rid ? `https://grok.com/chat/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'deepseek' || rawCid.startsWith('deepseek-')) {
          const rid = rawCid.startsWith('deepseek-') ? rawCid.slice(9) : rawCid;
          return rid ? `https://chat.deepseek.com/a/chat/s/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'mistral' || rawCid.startsWith('mistral-')) {
          const rid = rawCid.startsWith('mistral-') ? rawCid.slice(8) : rawCid;
          return rid ? `https://chat.mistral.ai/chat/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'aistudio' || rawCid.startsWith('aistudio-')) {
          const rid = rawCid.startsWith('aistudio-') ? rawCid.slice(9) : rawCid;
          return rid ? `https://aistudio.google.com/prompts/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'copilot' || rawCid.startsWith('copilot-')) {
          const rid = rawCid.startsWith('copilot-') ? rawCid.slice(8) : rawCid;
          return rid ? `https://copilot.microsoft.com/chats/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'poe' || rawCid.startsWith('poe-')) {
          const rid = rawCid.startsWith('poe-') ? rawCid.slice(4) : rawCid;
          return rid ? `https://poe.com/chat/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'qwen' || rawCid.startsWith('qwen-')) {
          const rid = rawCid.startsWith('qwen-') ? rawCid.slice(5) : rawCid;
          return rid ? `https://chat.qwen.ai/c/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'kimi' || rawCid.startsWith('kimi-')) {
          const rid = rawCid.startsWith('kimi-') ? rawCid.slice(5) : rawCid;
          return rid ? `https://kimi.moonshot.cn/chat/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'meta-ai' || rawCid.startsWith('meta-ai-')) {
          const rid = rawCid.startsWith('meta-ai-') ? rawCid.slice(8) : rawCid;
          return rid ? `https://www.meta.ai/prompt/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'huggingchat' || rawCid.startsWith('huggingchat-')) {
          const rid = rawCid.startsWith('huggingchat-') ? rawCid.slice(12) : rawCid;
          return rid ? `https://huggingface.co/chat/conversation/${encodeURIComponent(rid)}` : '';
        }
        if (src === 'duck-ai' || rawCid.startsWith('duck-ai-')) {
          return 'https://duck.ai/';
        }
        return '';
      };

      const viewBtn = card.querySelector('[data-action="view"]');
      viewBtn.onclick = () => {
        if (type === 'canvases' && item.id) {
          openInlineCanvasViewer(item.id, title);
          return;
        }
        const webUrl = resolveChatWebUrl(item);
        if (webUrl) {
          openExternalTarget(webUrl);
          return;
        }
        const targetCid = item.chat_id || item.id;
        if (!targetCid) return;
        const chunkIdx = item.chunk_idx !== undefined ? item.chunk_idx : item.idx;
        const chunkParam = (type === 'search' && drawerSearchGroup === 'chunk' && chunkIdx !== undefined && chunkIdx !== null)
          ? `&chunk=${encodeURIComponent(chunkIdx)}`
          : '';
        openDashboardTarget(`/?chat=${encodeURIComponent(targetCid)}${chunkParam}`);
      };

      const dashBtn = card.querySelector('[data-action="dashboard"]');
      if (dashBtn) {
        dashBtn.onclick = () => {
          const targetCid = item.chat_id || item.id;
          if (!targetCid) return;
          if (type === 'canvases' && item.id) {
            openDashboardTarget(`/?chat=${encodeURIComponent(targetCid)}&canvas=${encodeURIComponent(item.id)}#canvas-${encodeURIComponent(item.id)}`);
          } else {
            const chunkIdx = item.chunk_idx !== undefined ? item.chunk_idx : item.idx;
            const chunkParam = (type === 'search' && drawerSearchGroup === 'chunk' && chunkIdx !== undefined && chunkIdx !== null)
              ? `&chunk=${encodeURIComponent(chunkIdx)}`
              : '';
            openDashboardTarget(`/?chat=${encodeURIComponent(targetCid)}${chunkParam}`);
          }
        };
      }

      const openChatBtn = card.querySelector('[data-action="open-chat"]');
      if (openChatBtn && item.url) {
        openChatBtn.onclick = () => openExternalTarget(item.url);
      }

      if (type === 'canvases' && item.id && selectedCanvasItems.has(item.id)) card.style.borderColor = '#6d28d9';
      content.appendChild(card);
    });

    if (type === 'search' && typeof meta.totalCount === 'number' && meta.totalCount > items.length) {
      const remaining = meta.totalCount - items.length;
      const loadMoreBtn = domEl('button', {
        className: 'ctx-btn-secondary',
        id: 'ctx-search-load-more-btn',
        style: 'width:100%;justify-content:center;padding:8px 12px;margin-top:4px;',
        onclick: () => {
          loadMoreBtn.disabled = true;
          loadMoreBtn.textContent = '⏳ Loading more...';
          executeSearch(currentQuery, { append: true });
        }
      }, `Load More (${items.length} of ${meta.totalCount} · ${remaining} more)`);
      content.appendChild(loadMoreBtn);
    }
  }

  function getLivePackQuery() {
    if (currentTab === 'search') {
      return (currentQuery || '').trim() || undefined;
    }
    if (currentTab === 'related') {
      let chat = null;
      try { chat = extractChat(); } catch (_) {}
      const canvasTitleEl = document.querySelector('immersive-panel h1, [data-test-id="canvas-title"], .immersive-editor-header h1, .canvas-header-title');
      const canvasTitle = canvasTitleEl ? (canvasTitleEl.innerText || '').trim() : '';
      const fullTitle = [chat ? chat.title : '', canvasTitle].filter(Boolean).join(' ').trim();
      const msgs = chat ? (chat.messages || []) : [];
      const tailText = msgs.slice(-2).map(m => m.text || '').join(' ');
      const q = [fullTitle, tailText].filter(Boolean).join(' ').replace(/\s+/g, ' ').trim().slice(0, 320);
      return q || undefined;
    }
    return undefined;
  }

  function executeBulkPack(action, btnEl) {
    if (!btnEl) return;
    const selectedIds = Array.from(selectedChatItems.keys()).filter(Boolean);
    const chatIds = selectedIds.length > 0
      ? selectedIds
      : (currentResults || []).map(r => r.chat_id || r.id).filter(Boolean).slice(0, 5);
    if (chatIds.length === 0) return;

    const packQuery = getLivePackQuery();
    const restoreBtn = () => {
      refreshChatBulkBar(currentResults, currentTab);
    };
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Packing...';

    const payload = {
      query: packQuery,
      chat_ids: chatIds,
      max_chars: Math.min(10000, Math.max(4500, chatIds.length * 1800))
    };

    sendMsgAsync({ action: 'GET_PACK', payload }).then(async (response) => {
      if (!response || !response.success || !response.text) {
        showDrawerToast(`Failed to generate context pack (${response?.error || 'server offline'}).`, 'err');
        return;
      }
      const packText = response.text;
      if (action === 'insert') {
        const res = insertIntoGeminiPrompt(packText, 'Context Pack');
        btnEl.textContent = res === 'inserted' ? `✓ Inserted (${chatIds.length})!` : `✓ Copied (${chatIds.length})!`;
        setTimeout(restoreBtn, 1500);
      } else if (action === 'nlm-push') {
        showDrawerToast(`Uploading ${chatIds.length}-chat Context Pack as .md...`, 'info');
        const labelHint = (currentTab === 'search' && packQuery) ? packQuery : `${chatIds.length} chats`;
        const out = await pushFileToNotebookLM(`Context Pack (${labelHint})`, packText);
        if (!out || !out.ok) {
          btnEl.textContent = '✕ Upload Failed';
          showDrawerToast(`Upload Pack failed: ${out?.error || 'unknown error'}`, 'err');
        } else if (out.method === 'download') {
          btnEl.textContent = '⬇ Saved .md';
          showDrawerToast(`Downloaded "${out.filename}" — drop it into the open Add Sources dialog.`, 'info');
        } else {
          btnEl.textContent = '✓ Uploaded .md!';
          showDrawerToast(`Uploaded "${out.filename}" as a .md source.`, 'ok');
          const nbId = getCurrentNotebookId();
          if (nbId && out.filename) {
            _activeNbSources.nbId = nbId;
            _activeNbSources.sources = mergeNotebookSourceLists(_activeNbSources.sources || [], [{
              title: out.filename,
              source_id: out.sourceId || '',
              updated: new Date().toISOString(),
              fromLiveUpload: true,
            }]);
            if (typeof _nlmRpcCache === 'object' && _nlmRpcCache) {
              _nlmRpcCache = { nbId: '', ts: 0, data: null };
            }
          }
        }
        setTimeout(restoreBtn, 2600);
      } else {
        const copied = await copyTextToClipboard(packText, btnEl, `✓ Copied (${chatIds.length})!`);
        if (copied) showDrawerToast(`Copied Context Pack for ${chatIds.length} chat(s) to clipboard.`, 'ok');
        setTimeout(restoreBtn, 1500);
      }
    }).catch((err) => {
      showDrawerToast(`Context pack error: ${err?.message || 'unknown error'}`, 'err');
    }).finally(() => {
      btnEl.disabled = false;
      if (btnEl.textContent === '⏳ Packing...') restoreBtn();
    });
  }

  function createUI() {
    if (document.getElementById('chat-context-widget')) return;
    try {
      injectDrawerStyles();
      createDrawer();
    } catch (e) {
      console.warn('[Chat Context] Drawer init warning:', e);
    }

    const widget = document.createElement('div');
    widget.id = 'chat-context-widget';
    widget.title = 'Click to toggle Context Drawer (Ctrl+Shift+K)';
    widget.style.cssText = `
      position: fixed;
      bottom: 18px;
      right: 20px;
      z-index: 999999;
      display: flex;
      align-items: center;
      gap: 8px;
      background: #14161a;
      border: 1px solid #2c313a;
      border-radius: 20px;
      padding: 4px 12px 4px 8px;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.4);
      font-family: system-ui, -apple-system, sans-serif;
      font-size: 12px;
      color: #d8dce3;
      user-select: none;
      cursor: pointer;
      transition: background 0.15s, border-color 0.15s;
    `;
    widget.onclick = () => toggleDrawer();

    const indicator = document.createElement('span');
    indicator.id = 'chat-context-dot';
    indicator.style.cssText = `
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #8a919e;
      display: inline-block;
    `;

    const text = document.createElement('span');
    text.id = 'chat-context-status';
    text.textContent = 'Context';
    text.style.color = '#8a919e';

    const searchIcon = document.createElement('span');
    searchIcon.textContent = '🔍';
    searchIcon.style.cssText = 'font-size: 11px; opacity: 0.8;';

    const syncBtn = document.createElement('button');
    syncBtn.id = 'chat-context-sync-btn';
    syncBtn.textContent = 'Sync Now';
    syncBtn.title = 'Sync current conversation to local database';
    syncBtn.style.cssText = `
      background: #1e2733;
      border: 1px solid #3b4252;
      color: #6aa9ff;
      border-radius: 12px;
      padding: 2px 8px;
      font-size: 11px;
      cursor: pointer;
      font-weight: 500;
    `;
    syncBtn.onclick = (e) => {
      e.stopPropagation();
      performSync(true);
    };

    const exportBtn = document.createElement('button');
    exportBtn.id = 'chat-context-export-btn';
    exportBtn.textContent = 'Export';
    exportBtn.title = 'Download current chat as Markdown (.md)';
    exportBtn.style.cssText = `
      background: #1e2733;
      border: 1px solid #3b4252;
      color: #94a3b8;
      border-radius: 12px;
      padding: 2px 8px;
      font-size: 11px;
      cursor: pointer;
      font-weight: 500;
      transition: color 0.15s, border-color 0.15s;
    `;
    exportBtn.onmouseenter = () => { exportBtn.style.color = '#38bdf8'; exportBtn.style.borderColor = '#38bdf8'; };
    exportBtn.onmouseleave = () => { exportBtn.style.color = '#94a3b8'; exportBtn.style.borderColor = '#3b4252'; };
    exportBtn.onclick = (e) => {
      e.stopPropagation();
      let chat;
      try { chat = extractChat(); } catch (err) {}
      if (chat && chat.id) {
        getActiveBaseUrl().then((u) => window.open(`${u}/api/export/chat/${encodeURIComponent(chat.id)}?format=markdown`, '_blank'));
      } else {
        getActiveBaseUrl().then((u) => window.open(`${u}/api/export/all?format=zip`, '_blank'));
      }
    };

    const censorBtn = document.createElement('button');
    censorBtn.id = 'chat-context-censor-btn';
    censorBtn.textContent = '⛔';
    censorBtn.title = 'Censor conversation: remove all saved copies and prevent future saving';
    censorBtn.style.cssText = `
      background: #1e2733;
      border: 1px solid #3b4252;
      color: #ef4444;
      border-radius: 12px;
      padding: 2px 7px;
      font-size: 11px;
      cursor: pointer;
      font-weight: 500;
      transition: all 0.15s;
    `;
    censorBtn.onmouseenter = () => { censorBtn.style.borderColor = '#ef4444'; censorBtn.style.background = '#2d1a20'; };
    censorBtn.onmouseleave = () => {
      censorBtn.style.borderColor = isChatCensored ? '#ef4444' : '#3b4252';
      censorBtn.style.background = isChatCensored ? '#2d1a20' : '#1e2733';
    };
    censorBtn.onclick = (e) => {
      e.stopPropagation();
      let chat;
      try { chat = extractChat(); } catch (err) {}
      const targetUrl = chat?.url || window.location.href;
      const targetId = chat?.id || '';
      if (!confirm('Censor this chat?\n\nThis will remove all saved messages, chunks, and canvases from local storage, and stop future syncs for this conversation.')) {
        return;
      }
      setStatus('syncing', 'Censoring...');
      safeSendMessage({ action: 'CENSOR_CHAT', payload: { chat_id: targetId, url: targetUrl } }, (resp) => {
        if (!chrome.runtime.lastError && resp && resp.success) {
          isChatCensored = true;
          censorBtn.style.background = '#450a0a';
          censorBtn.style.borderColor = '#ef4444';
          censorBtn.title = 'Chat is censored (not saved)';
          syncBtn.disabled = true;
          syncBtn.style.opacity = '0.4';
          syncBtn.title = 'Sync disabled: chat is censored';
          setStatus('error', '⛔ Censored');
        } else {
          alert('Failed to censor chat: ' + (resp?.error || 'Unknown error'));
          setStatus('error', 'Censor failed');
        }
      });
    };

    const copyUrlBtn = document.createElement('button');
    copyUrlBtn.id = 'chat-context-copy-url-btn';
    copyUrlBtn.textContent = 'URL';
    copyUrlBtn.title = 'Copy normalized chat URL for Turn-1 MCP self-preload (get_chat_by_url)';
    copyUrlBtn.style.cssText = `
      background: #1e2733;
      border: 1px solid #3b4252;
      color: #94a3b8;
      border-radius: 12px;
      padding: 2px 7px;
      font-size: 11px;
      cursor: pointer;
      font-weight: 500;
      transition: color 0.15s, border-color 0.15s;
    `;
    copyUrlBtn.onmouseenter = () => { copyUrlBtn.style.color = '#38bdf8'; copyUrlBtn.style.borderColor = '#38bdf8'; };
    copyUrlBtn.onmouseleave = () => { copyUrlBtn.style.color = '#94a3b8'; copyUrlBtn.style.borderColor = '#3b4252'; };
    copyUrlBtn.onclick = (e) => {
      e.stopPropagation();
      const normUrl = getNormalizedCurrentUrl();
      navigator.clipboard?.writeText(normUrl).then(() => {
        copyUrlBtn.textContent = 'Copied!';
        setTimeout(() => { copyUrlBtn.textContent = 'URL'; }, 1400);
      }).catch(() => {});
    };

    widget.appendChild(indicator);
    widget.appendChild(text);
    widget.appendChild(searchIcon);
    widget.appendChild(syncBtn);

    widget.appendChild(censorBtn);
    widget.appendChild(exportBtn);
    widget.appendChild(copyUrlBtn);
    document.body.appendChild(widget);
  }

  function setStatus(state, msg) {
    const dot = document.getElementById('chat-context-dot');
    const text = document.getElementById('chat-context-status');
    if (!dot || !text) return;
    if (statusResetTimer) {
      clearTimeout(statusResetTimer);
      statusResetTimer = null;
    }

    if (state === 'syncing') {
      dot.style.background = '#e5c07b';
      text.style.color = '#e5c07b';
      text.textContent = msg || 'Syncing...';
    } else if (state === 'synced') {
      const label = msg || 'Synced';
      dot.style.background = '#98c379';
      text.style.color = '#98c379';
      text.textContent = label;
      statusResetTimer = setTimeout(() => {
        statusResetTimer = null;
        if (text && text.textContent === label) {
          text.textContent = 'Context';
          text.style.color = '#8a919e';
          dot.style.background = '#8a919e';
        }
      }, 4000);
    } else if (state === 'error') {
      dot.style.background = '#e06c75';
      text.style.color = '#e06c75';
      text.textContent = msg || 'Offline';
    } else {
      dot.style.background = '#8a919e';
      text.style.color = '#8a919e';
      text.textContent = msg || 'Context';
    }
  }

  // --- High-Fidelity LaTeX & Markdown Preservation Engine ---
  function extractTeX(el) {
    if (!el) return null;

    let current = el;
    while (current && current.nodeType === Node.ELEMENT_NODE) {
      const dataMath = current.getAttribute('data-math');
      if (dataMath && dataMath.trim()) return dataMath.trim();

      const dataTex = current.getAttribute('data-tex') || current.getAttribute('data-latex') || current.getAttribute('data-latex-source');
      if (dataTex && dataTex.trim()) return dataTex.trim();

      const title = current.getAttribute('title');
      if (title && title.trim() && (title.includes('\\') || title.includes('_') || title.includes('^'))) {
        return title.trim();
      }
      current = current.parentNode;
    }

    const src = el.querySelector('.math-src');
    if (src && src.textContent.trim()) return src.textContent.trim();

    const annotation = el.querySelector('annotation[encoding="application/x-tex"], annotation');
    if (annotation && annotation.textContent.trim()) return annotation.textContent.trim();

    const math = el.querySelector('math[alttext]');
    if (math && math.getAttribute('alttext')?.trim()) return math.getAttribute('alttext').trim();

    return null;
  }

  function replaceKaTeX(root) {
    if (!root) return;

    // 0. Custom math tags (<math-block>, <math-inline>)
    root.querySelectorAll('math-block, math-inline').forEach(node => {
      if (!node.parentNode) return;
      const tex = extractTeX(node);
      if (!tex) return;
      const isBlock = node.tagName.toLowerCase() === 'math-block' || !!node.querySelector('.katex-display');
      const replacement = document.createTextNode(isBlock ? `\n\n$$\n${tex}\n$$\n\n` : ` $${tex}$ `);
      node.parentNode.replaceChild(replacement, node);
    });

    // 1. Bare display math (.katex-display)
    root.querySelectorAll('.katex-display').forEach(display => {
      if (!display.parentNode) return;
      const tex = extractTeX(display);
      if (tex) {
        display.parentNode.replaceChild(document.createTextNode(`\n\n$$\n${tex}\n$$\n\n`), display);
      }
    });

    // 2. Bare inline math (.katex)
    root.querySelectorAll('.katex').forEach(inline => {
      if (!inline.parentNode) return;
      const tex = extractTeX(inline);
      if (tex) {
        inline.parentNode.replaceChild(document.createTextNode(` $${tex}$ `), inline);
      }
    });
  }

  function renderTableToMarkdown(tableNode) {
    let md = '';
    const rows = Array.from(tableNode.querySelectorAll('tr'));
    if (rows.length === 0) return '';

    rows.forEach((row, rowIndex) => {
      const cells = Array.from(row.querySelectorAll('th, td'));
      let rowStr = '|';
      cells.forEach(cell => {
        rowStr += ` ${cell.textContent.trim().replace(/\|/g, '\\|')} |`;
      });
      md += rowStr + '\n';

      if (rowIndex === 0) {
        let separator = '|';
        cells.forEach(() => {
          separator += ' --- |';
        });
        md += separator + '\n';
      }
    });
    return md;
  }

  function htmlToMarkdown(element) {
    if (!element) return '';
    const clone = element.cloneNode(true);
    replaceKaTeX(clone);

    // Pre-process code block headers
    const codeHeaders = clone.querySelectorAll('.code-block-header');
    codeHeaders.forEach(header => {
      const langSpan = header.querySelector('span');
      const langText = langSpan ? langSpan.textContent.trim() : '';
      const pre = header.nextElementSibling;
      if (pre && pre.tagName === 'PRE') {
        pre.setAttribute('data-language', langText);
      }
      header.remove();
    });

    function processNode(node) {
      if (node.nodeType === Node.TEXT_NODE) {
        return node.nodeValue || '';
      }
      if (node.nodeType !== Node.ELEMENT_NODE) {
        return '';
      }

      let childrenVal = '';
      node.childNodes.forEach(child => {
        childrenVal += processNode(child);
      });

      const tag = node.tagName.toUpperCase();
      switch (tag) {
        case 'H1': return `\n\n# ${childrenVal.trim()}\n\n`;
        case 'H2': return `\n\n## ${childrenVal.trim()}\n\n`;
        case 'H3': return `\n\n### ${childrenVal.trim()}\n\n`;
        case 'H4': return `\n\n#### ${childrenVal.trim()}\n\n`;
        case 'H5': return `\n\n##### ${childrenVal.trim()}\n\n`;
        case 'H6': return `\n\n###### ${childrenVal.trim()}\n\n`;
        case 'P':
          if (node.parentNode && node.parentNode.tagName === 'LI') {
            return childrenVal.trim();
          }
          return `\n\n${childrenVal.trim()}\n\n`;
        case 'STRONG':
        case 'B':
          return `**${childrenVal.trim()}**`;
        case 'EM':
        case 'I':
          return `*${childrenVal.trim()}*`;
        case 'DEL':
        case 'S':
        case 'STRIKE':
          return `~~${childrenVal.trim()}~~`;
        case 'CODE':
          if (node.parentNode && node.parentNode.tagName === 'PRE') {
            return childrenVal;
          }
          return `\`${childrenVal.trim()}\``;
        case 'PRE':
          const lang = node.getAttribute('data-language') || '';
          node.querySelectorAll('button, .copy-code-button').forEach(b => b.remove());
          const codeText = node.textContent.trim();
          return `\n\n\`\`\`${lang}\n${codeText}\n\`\`\`\n\n`;
        case 'BLOCKQUOTE':
          const bqLines = childrenVal.trim().split('\n');
          return '\n\n' + bqLines.map(l => `> ${l}`).join('\n') + '\n\n';
        case 'UL':
        case 'OL':
          return `\n${childrenVal}\n`;
        case 'LI':
          const parentTag = node.parentNode ? node.parentNode.tagName : '';
          if (parentTag === 'OL') {
            const siblings = Array.from(node.parentNode.children);
            const idx = siblings.indexOf(node) + 1;
            return `${idx}. ${childrenVal.trim()}\n`;
          }
          return `- ${childrenVal.trim()}\n`;
        case 'TABLE':
          return `\n\n${renderTableToMarkdown(node)}\n\n`;
        case 'HR':
          return '\n\n---\n\n';
        case 'BR':
          return '\n';
        case 'A':
          const href = node.getAttribute('href') || '';
          return `[${childrenVal.trim()}](${href})`;
        default:
          return childrenVal;
      }
    }

    let md = processNode(clone);
    return md.replace(/\n{3,}/g, '\n\n').trim();
  }

  function isClaudeArtifactReadingPaneOpen() {
    return !!document.querySelector('[role="radio"][aria-label="Preview"], [role="radio"][aria-label="Code"]');
  }

  function getCanvasTitleFromElement(el) {
    if (!el) return '';
    let title = '';
    // Try specific title selectors sequentially (not in one comma-separated querySelector)
    // so [class*="title"] never matches Gemini's <div class="toolbar has-title"> before .title-text.
    const PRIORITIZED_TITLE_SELECTORS = [
      'input[aria-label*="title" i]',
      'input[placeholder*="title" i]',
      '[data-test-id="canvas-title"]',
      '.card-title',
      '.canvas-title',
      '.immersive-title',
      '.title-text',
      '.extended-response-title',
      'h1.title',
      'h2.title',
      'span.title',
      '.title-wrapper .title',
      '.title-container .title',
      '.title',
      '[class*="title"]'
    ];
    let titleInput = null;
    for (const sel of PRIORITIZED_TITLE_SELECTORS) {
      const cand = el.querySelector(sel);
      if (cand && ((cand.value && cand.value.trim()) || (cand.textContent && cand.textContent.trim()))) {
        titleInput = cand;
        break;
      }
    }
    if (titleInput) {
      if (titleInput.tagName === 'INPUT' || titleInput.tagName === 'TEXTAREA') {
        title = titleInput.value || '';
      } else {
        const clone = titleInput.cloneNode(true);
        clone.querySelectorAll('button, [role="button"], mat-icon, gem-icon').forEach(b => b.remove());
        title = clone.textContent || '';
      }
    }
    if (!title) {
      const heading = el.querySelector('header h1, header h2, header [role="heading"], h1, h2, h3');
      if (heading) {
        const clone = heading.cloneNode(true);
        clone.querySelectorAll('button, [role="button"], mat-icon, gem-icon').forEach(b => b.remove());
        title = clone.textContent || '';
      }
    }
    return title.replace(/\s*(Contents\s*Share\s*&\s*Export\s*Create|Contents|Share\s*&\s*Export|Share|Export|Download|Close|Create)\s*$/i, '').replace(/\s+/g, ' ').trim();
  }

  function extractChatMessageMarkdown(element) {
    if (!element) return '';
    const clone = element.cloneNode(true);
    const canvasSelectors = [
      'immersive-entry-chip', 'immersive-editor', 'immersive-panel'
    ].join(', ');

    const canvasElements = Array.from(clone.querySelectorAll(canvasSelectors));
    const topCanvases = canvasElements.filter(el => {
      let p = el.parentElement;
      while (p && p !== clone) {
        if (p.matches(canvasSelectors)) return false;
        p = p.parentElement;
      }
      return true;
    });

    topCanvases.forEach(el => {
      const title = getCanvasTitleFromElement(el) || 'Canvas';
      const marker = document.createTextNode(`\n\n[[CANVAS: ${title}]]\n\n`);
      el.replaceWith(marker);
    });

    // Remove any remaining stray canvas fragments
    clone.querySelectorAll(canvasSelectors).forEach(el => el.remove());
    return htmlToMarkdown(clone);
  }

  function normalizeGeminiUrl(rawUrl) {
    if (!rawUrl) return '';
    try {
      const u = new URL(rawUrl);
      let cleanPath = u.pathname.replace(/\/+$/, '');
      cleanPath = cleanPath.replace(/^\/u\/\d+(?=\/|$)/, '') || '/';
      return `${u.origin}${cleanPath}`;
    } catch (e) {
      return rawUrl.split('?')[0].split('#')[0].replace(/\/+$/, '');
    }
  }

  function extractClaudeChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/chat\/([a-zA-Z0-9_-]+)/);
    const convoId = m ? m[1] : '';
    if (!convoId) return null;
    const chatId = `claude-${convoId}`;
    const url = `https://claude.ai/chat/${convoId}`;

    let title = document.title.replace(/\s*-\s*Claude.*$/i, '').trim();
    if (!title || title.toLowerCase() === 'claude') {
      const h1 = document.querySelector('h1, [data-testid="chat-header"]');
      if (h1 && h1.textContent.trim()) {
        title = h1.textContent.trim();
      }
    }

    const msgs = [];
    const rows = document.querySelectorAll('[data-testid="transcript-row"]');
    if (rows.length > 0) {
      rows.forEach(r => {
        const asst = r.querySelector('[data-testid="assistant-message"]') || r.querySelector('.font-claude-message');
        const user = r.querySelector('[data-testid="user-message"]') || r.querySelector('.cds-user-message-body') || r.querySelector('.font-user-message');
        if (asst) {
          const clone = asst.cloneNode(true);
          clone.querySelectorAll('[data-testid="file-card-block"]').forEach(card => {
            const openBtn = card.querySelector('[data-testid="file-card-open"]');
            const fname = (openBtn?.textContent || openBtn?.getAttribute('aria-label')?.replace(/^View\s+/i, '') || 'file').trim();
            const descId = openBtn?.getAttribute('aria-describedby') || '';
            const badgeEl = descId ? (document.getElementById(descId) || card.querySelector(`#${CSS.escape(descId)}`)) : null;
            const badge = (badgeEl?.textContent || '').trim();
            const isSkill = /^skill$/i.test(badge) || /^skill\.md$/i.test(fname);
            card.replaceWith(document.createTextNode(`\n\n[[${isSkill ? 'SKILL' : 'FILE'}: ${fname}]]\n\n`));
          });
          clone.querySelectorAll('br').forEach(br => br.replaceWith(document.createTextNode('\n')));
          clone.querySelectorAll('p, div, li, h1, h2, h3, h4, h5, h6, pre, blockquote, tr').forEach(blk => {
            blk.after(document.createTextNode('\n'));
          });
          let text = (clone.textContent || '').trim();
          text = text.replace(/^Claude\s+responded:\s*/i, '').trim();
          text = text.replace(/[\uE000-\uF8FF]/g, '').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
          if (text) msgs.push({ role: 'assistant', text });
        } else if (user) {
          let text = user.innerText.trim();
          text = text.replace(/^You\s+said:\s*/i, '').trim();
          text = text.replace(/just now.*$/is, '').trim();
          if (text) msgs.push({ role: 'user', text });
        } else if (r.querySelector('[data-testid="user-message-edit"]')) {
          let text = r.innerText.trim();
          text = text.replace(/^You\s+said:\s*/i, '').trim();
          text = text.replace(/just now.*$/is, '').trim();
          if (text) msgs.push({ role: 'user', text });
        }
      });
    } else {
      // Fallback
      const fbSel = '[data-testid="assistant-message"], .font-claude-message, [data-testid="user-message"], .cds-user-message-body, .font-user-message';
      const turns = Array.from(document.querySelectorAll(fbSel)).filter(
        el => !el.parentElement?.closest(fbSel)
      );
      turns.forEach(el => {
        const isUser = el.matches('[data-testid="user-message"], .cds-user-message-body, .font-user-message');
        let text = el.innerText.trim();
        if (!isUser) text = text.replace(/^Claude\s+responded:\s*/i, '').trim();
        else text = text.replace(/^You\s+said:\s*/i, '').trim();
        if (text) msgs.push({ role: isUser ? 'user' : 'assistant', text });
      });
    }

    if (msgs.length === 0) return null;

    if (!title || title.toLowerCase() === 'claude') {
      const firstUser = msgs.find(m => m.role === 'user');
      title = (firstUser ? firstUser.text : msgs[0].text).slice(0, 60).replace(/\n/g, ' ').trim();
    }

    return {
      id: chatId,
      source: 'claude',
      title: title || 'Claude Chat',
      url: url,
      messages: msgs,
      canvases: extractCanvases()
    };
  }

  function parseChatGPTWritingBlock(node, idx = 0) {
    const widget = node.matches('[data-client-defined-widget="writing_block"]')
      ? node
      : (node.closest('[data-client-defined-widget="writing_block"]') || node);
    const surface = widget.querySelector('[data-testid="chatgpt-writing-block"]') || node;
    const wbId = widget.getAttribute('data-id') || String(idx + 1);
    let content = (surface.getAttribute('data-markdown-copy-text') || '').trim();
    const pm = widget.querySelector('.ProseMirror');
    if (pm) {
      const pmMd = (typeof htmlToMarkdown === 'function' ? htmlToMarkdown(pm) : (pm.innerText || pm.textContent || '')).trim();
      if (!content || (pmMd.length > content.length + 40)) {
        content = pmMd;
      }
    }
    let title = '';
    const fmMatch = content.match(/^---\s*\n([\s\S]*?)\n---/);
    if (fmMatch) {
      const nm = fmMatch[1].match(/^(?:name|title):\s*["']?(.*?)["']?$/m);
      if (nm && nm[1].trim()) title = nm[1].trim();
    }
    if (!title) {
      const body = fmMatch ? content.slice(fmMatch[0].length) : content;
      const h1m = body.match(/^#\s+(.+)$/m);
      if (h1m && h1m[1].trim()) title = h1m[1].trim().replace(/[*_`]/g, '').trim();
    }
    if (!title && pm) {
      title = (pm.querySelector('h1')?.textContent || '').trim();
    }
    if (!title) title = `Writing Block ${wbId}`;
    const isSkill = _isSkillFrontmatter(content) || /^skill\.md$/i.test(title);
    const variant = (surface.getAttribute('data-writing-block-variant') || 'document').toLowerCase();
    return { widget, surface, wbId, title, content, isSkill, variant };
  }

  function parseChatGPTResourceRow(row) {
    const prevBtn = row.querySelector('button[aria-label^="Open preview of "]');
    const dlBtn = row.querySelector('button[aria-label="Download file"]');
    if (!prevBtn && !dlBtn) return null;
    const filename = (
      prevBtn?.getAttribute('aria-label')?.replace(/^Open preview of\s+/i, '') ||
      row.querySelector('span.font-medium')?.textContent ||
      ''
    ).trim();
    if (!filename) return null;
    const badge = (
      row.querySelector('span[class*="group-hover/resource-row:hidden"]')?.textContent ||
      row.querySelector('span.text-secondary')?.textContent ||
      'File'
    ).replace(/Open file/i, '').trim() || 'File';
    return { filename, badge, isSkillFile: /^skill\.md$/i.test(filename) };
  }

  function extractChatGPTChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/(?:c|share)\/([a-zA-Z0-9_-]+)/);
    const convoId = m ? m[1] : '';
    const chatId = convoId ? `chatgpt-${convoId}` : undefined;
    const url = convoId ? `https://chatgpt.com/c/${convoId}` : rawUrl.split('?')[0];

    let title = document.title.replace(/\s*-\s*ChatGPT.*$/i, '').trim();
    if (!title || title.toLowerCase() === 'chatgpt') {
      const activeNav = document.querySelector('nav a[class*="bg-token"], h1');
      if (activeNav && activeNav.textContent.trim()) {
        title = activeNav.textContent.trim();
      }
    }

    const msgs = [];
    const units = document.querySelectorAll('[data-chatgpt-search-unit-key]');
    if (units.length > 0) {
      units.forEach(u => {
        const key = u.getAttribute('data-chatgpt-search-unit-key') || '';
        const isUser = key.includes(':user');
        let text = '';
        if (!isUser) {
          const clone = u.cloneNode(true);
          clone.querySelectorAll('[data-client-defined-widget="writing_block"]').forEach((wb, wbIdx) => {
            const parsed = parseChatGPTWritingBlock(wb, wbIdx);
            wb.replaceWith(document.createTextNode(`\n\n[[${parsed.isSkill ? 'SKILL' : 'CANVAS'}: ${parsed.title}]]\n\n`));
          });
          clone.querySelectorAll('span[class*="group/resource-row"]').forEach(row => {
            const parsed = parseChatGPTResourceRow(row);
            if (!parsed) return;
            row.replaceWith(document.createTextNode(`\n\n[[${parsed.isSkillFile ? 'SKILL_FILE' : 'FILE'}: ${parsed.filename}]]\n\n`));
          });
          text = (clone.innerText || clone.textContent || '').trim();
          text = text.replace(/^(?:ChatGPT\s+said:\s*)?(?:ChatGPT\s+)?/i, '').replace(/\n{3,}/g, '\n\n').trim();
        } else {
          text = (u.innerText || u.textContent || '').trim();
        }
        if (text) msgs.push({ role: isUser ? 'user' : 'assistant', text });
      });
    } else {
      // Fallback
      const turns = document.querySelectorAll('[data-message-author-role], article, [data-user-message-bubble="true"]');
      turns.forEach(t => {
        const roleAttr = t.getAttribute('data-message-author-role');
        const isUser = roleAttr === 'user' || t.matches('[data-user-message-bubble="true"]') || (typeof t.className === 'string' && t.className.includes('user-message'));
        let text = t.innerText.trim();
        if (!isUser) {
          text = text.replace(/^ChatGPT\s+said:\s*/i, '').trim();
        }
        if (text && text.length > 1) {
          msgs.push({ role: isUser ? 'user' : 'assistant', text });
        }
      });
    }

    if (msgs.length === 0) return null;

    if (!title || title.toLowerCase() === 'chatgpt') {
      const firstUser = msgs.find(m => m.role === 'user');
      title = (firstUser ? firstUser.text : msgs[0].text).slice(0, 60).replace(/\n/g, ' ').trim();
    }

    return {
      id: chatId,
      source: 'chatgpt',
      title: title || 'ChatGPT Chat',
      url: url,
      messages: msgs,
      canvases: extractCanvases()
    };
  }

  function extractGeminiChat() {
    const rawUrl = window.location.href;
    const isAgentRoute = /\/agent(?:\/|$|\?)/.test(rawUrl);
    if (!isAgentRoute && !rawUrl.includes('/app/') && !rawUrl.includes('/share/') && !rawUrl.includes('/gem/') && !rawUrl.includes('/task') && !rawUrl.includes('/prompt')) return null;
    let url = normalizeGeminiUrl(rawUrl);
    const m = url.match(/\/(?:app|share|task|tasks|prompt|gem\/[^/]+)\/([a-zA-Z0-9_-]+)/);
    let convoId = m ? m[1] : '';
    if (!convoId && isAgentRoute) {
      const jslogEls = document.querySelectorAll(
        '[data-test-id="chat-container"][jslog], [data-testid="vega-user-bubble"][jslog], [data-testid="vega-assistant-turn-stack"][jslog]'
      );
      for (const el of jslogEls) {
        const jslog = el.getAttribute('jslog') || '';
        const b64m = jslog.match(/BardVeMetadataKey:([A-Za-z0-9+/=_-]+)/);
        if (b64m) {
          try {
            const normB64 = b64m[1].replace(/-/g, '+').replace(/_/g, '/');
            const padded = normB64 + '='.repeat((4 - (normB64.length % 4)) % 4);
            const decoded = atob(padded);
            const cm = decoded.match(/(c_[0-9a-f]{12,})/i);
            if (cm) {
              convoId = cm[1];
              break;
            }
          } catch (_) {}
        }
      }
      if (convoId) {
        url = `https://gemini.google.com/app/${convoId}`;
      }
    }
    const chatId = convoId ? `gemini-${convoId}` : undefined;

    let title = document.title.replace(/\s*-\s*(?:Google\s+)?Gemini.*$/i, '').trim();
    if (!title || title.toLowerCase() === 'gemini') {
      const titleSelectors = [
        '[data-test-id="conversation-title"]',
        '.conversation-title',
        'h1',
        '.selected .conversation-title',
        '[aria-selected="true"] .title',
        '[aria-current="page"]'
      ];
      for (const sel of titleSelectors) {
        const el = document.querySelector(sel);
        if (el && el.textContent.trim()) {
          title = el.textContent.trim();
          break;
        }
      }
    }

    const msgs = [];
    // Primary Gemini selectors: custom tags <user-query> and <model-response>, plus Vega/Agent turns
    const turnSelector =
      'user-query, model-response, .user-query, .model-response, [data-test-id="user-query"], [data-test-id="model-response"], [data-testid="vega-user-bubble"], [data-testid="vega-assistant-turn-stack"]';
    const turnElements = Array.from(document.querySelectorAll(turnSelector)).filter(
      (el) => !el.parentElement?.closest(turnSelector)
    );

    const cleanTurnClone = (node) => {
      if (!node) return null;
      const clone = node.cloneNode(true);
      clone.querySelectorAll('action-card').forEach((card) => {
        if (isGeminiPermissionCard(card)) card.remove();
      });
      clone.querySelectorAll('button, [role="button"], .sr-only, .cdk-visually-hidden, mat-icon, [aria-hidden="true"]:not(.query-text-line)').forEach((x) => {
        if (x.closest('.query-text-line')) return;
        x.remove();
      });
      return clone;
    };
    const isNavChrome = (txt) => /^(?:new chat|my stuff|gems|chats|library|images|scheduled|students|more|you said|gemini said)$/i.test((txt || '').trim());

    if (turnElements.length > 0) {
      turnElements.forEach((el) => {
        const isUser = el.matches('user-query, .user-query, [data-test-id="user-query"], [data-testid="vega-user-bubble"]') ||
                       el.tagName.toLowerCase() === 'user-query';
        let text = '';
        if (isUser) {
          const vegaPrompt = el.querySelector('[data-testid="user-prompt-content"]');
          const vegaBubble = el.matches('[data-testid="vega-user-bubble"]') ? el : el.querySelector('[data-testid="vega-user-bubble"]');
          const textContainer = vegaPrompt || vegaBubble || el.querySelector('.query-text') || el;
          const cleanedNode = cleanTurnClone(textContainer);
          text = cleanedNode ? (cleanedNode.innerText || cleanedNode.textContent || '').trim() : '';
          if (!text) {
            const srLabel = el.querySelector('.screen-reader-user-query-label, h5.cdk-visually-hidden');
            if (srLabel && srLabel.textContent) text = srLabel.textContent.trim();
          }
          if (!text && vegaBubble) {
            text = (vegaBubble.getAttribute('data-vega-quote-text') || '').trim();
          }
        } else {
          const vegaResponses = el.querySelectorAll('[data-testid="vega-response-bubble"]');
          if (vegaResponses.length > 0) {
            const parts = [];
            vegaResponses.forEach((seg) => {
              const cleanedSeg = cleanTurnClone(seg);
              let segText = extractChatMessageMarkdown(cleanedSeg || seg).trim();
              if (!segText) {
                segText = (seg.getAttribute('data-vega-quote-text') || '').trim();
              }
              if (segText) parts.push(segText);
            });
            text = parts.join('\n\n').trim();
          } else {
            const textContainer = el.querySelector('.response-content, message-content') || el;
            const cleanedNode = cleanTurnClone(textContainer);
            text = extractChatMessageMarkdown(cleanedNode || textContainer);
          }
          if (!text) {
            const genImgs = Array.from(el.querySelectorAll('generated-image img, single-image img, .image-container img, img')).filter((im) => {
              if (im.closest('bard-avatar, .avatar, button, message-actions, saveai-chat-export-btn')) return false;
              const s = im.currentSrc || im.src || '';
              if (!s || s.startsWith('chrome-extension://')) return false;
              return (im.naturalWidth || im.width || 0) >= 64 || im.closest('generated-image, single-image');
            });
            if (genImgs.length > 0) {
              const alts = genImgs.map((im) => (im.alt || '').trim().slice(0, 120)).filter(Boolean);
              text = alts.length ? `[Generated Image: ${alts[0]}]` : (genImgs.length > 1 ? `[${genImgs.length} Generated Images]` : '[Generated Image]');
            }
          }
        }
        text = text.replace(/^You said\s*/i, '').trim();
        if (text && !isNavChrome(text)) {
          msgs.push({
            role: isUser ? 'user' : 'assistant',
            text: text
          });
        }
      });
    } else {
      // Fallback: search by content containers (never unscoped [role="region"] which scrapes sidebar)
      const mainRoot = document.querySelector('main, [role="main"]') || document;
      const queries = mainRoot.querySelectorAll('.query-text, [data-test-id="user-query-content"]');
      const responses = mainRoot.querySelectorAll('message-content, .response-content, .model-response-text');
      if (queries.length > 0 || responses.length > 0) {
        const all = mainRoot.querySelectorAll('.query-text, [data-test-id="user-query-content"], message-content, .response-content, .model-response-text');
        all.forEach((el) => {
          if (el.closest('nav, aside, [role="navigation"]')) return;
          const isUser = el.matches('.query-text, [data-test-id="user-query-content"]');
          const cleanedNode = cleanTurnClone(el);
          let text = isUser ? (cleanedNode ? cleanedNode.innerText.trim() : '') : extractChatMessageMarkdown(cleanedNode || el);
          text = text.replace(/^You said\s*/i, '').trim();
          if (text && text.length > 2 && !isNavChrome(text)) {
            msgs.push({
              role: isUser ? 'user' : 'assistant',
              text: text
            });
          }
        });
      }
    }

    if (msgs.length === 0) return null;

    if (!title || title.toLowerCase() === 'gemini') {
      const firstUser = msgs.find(m => m.role === 'user');
      if (firstUser) {
        title = firstUser.text.slice(0, 60).replace(/\n/g, ' ').trim();
      } else if (msgs[0]) {
        title = msgs[0].text.slice(0, 60).replace(/\n/g, ' ').trim();
      }
    }

    const canvases = extractCanvases();

    return {
      id: chatId,
      source: 'gemini',
      title: title || 'Gemini Chat',
      url: url,
      messages: msgs,
      canvases: canvases
    };
  }


  function extractNotebookLMChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/(?:notebook|notebooklm)\.google\.com\/(?:u\/\d+\/)?notebook\/([a-zA-Z0-9_-]+)/);
    const nbId = m ? m[1] : null;
    const url = nbId ? `https://notebooklm.google.com/notebook/${nbId}` : rawUrl.split('?')[0].split('#')[0];

    let title = '';
    for (const sel of [
      'input.title-input',
      '[aria-label*="Notebook title" i]',
      '[data-test-id="notebook-title"]',
      '.notebook-title-input',
      '.title-label-inner',
      '.notebook-title',
      'header input[type="text"]',
      'header h1',
      'h1',
    ]) {
      const el = document.querySelector(sel);
      const val = el ? String(el.value || el.textContent || '').trim() : '';
      if (val && !/^(?:NotebookLM|Gemini Notebook|Untitled notebook)$/i.test(val)) {
        title = val;
        break;
      }
    }
    if (!title) title = (document.title || '').replace(/\s*[-–|]\s*(?:NotebookLM|Gemini Notebook)\s*$/i, '').trim() || 'NotebookLM Notebook';

    const isMaterialIcon = (node) => {
      if (!node) return false;
      if (node.closest && node.closest('mat-icon, .material-icons, .material-symbols-outlined, .google-symbols, [aria-hidden="true"]')) return true;
      const t = (node.textContent || '').trim();
      return /^(more_vert|article|markdown|drive_pdf|label_auto|close|check|play_arrow|pause|delete|edit|add|search|expand_more|expand_less|auto_awesome|audio_spark|video_spark)$/i.test(t);
    };

    const msgs = [];
    const turnEls = document.querySelectorAll('chat-message, [data-test-id*="chat-message"], [class*="chat-message-pair"] > div, [class*="from-user"], [class*="to-user"], [class*="model-response"]');
    const seenMsg = new Set();
    turnEls.forEach((el) => {
      if (el.closest('#chat-context-widget, #chat-context-drawer')) return;
      const cls = (typeof el.className === 'string' ? el.className : '').toLowerCase();
      const roleAttr = (el.getAttribute('data-message-author') || el.getAttribute('data-role') || '').toLowerCase();
      const isUser = roleAttr === 'user' || cls.includes('user') || cls.includes('query') || !!el.closest('[class*="user-message"], [class*="from-user"], [class*="user-query"]');
      let txt = extractChatMessageMarkdown(el).trim();
      txt = txt.replace(/^(?:Thoughts\s+)?expand_more\s*/i, '').trim();
      if (!txt || txt.length < 2) return;
      const normSig = txt.replace(/\s+/g, ' ').slice(0, 140);
      if (seenMsg.has(normSig)) return;
      seenMsg.add(normSig);
      msgs.push({ role: isUser ? 'user' : 'assistant', text: txt });
    });

    const detectIconType = (el) => {
      const iconText = Array.from(el.querySelectorAll('mat-icon, .material-icons, .material-symbols-outlined, .google-symbols'))
        .map((i) => (i.textContent || '').trim().toLowerCase())
        .join(' ');
      if (iconText.includes('pdf')) return 'PDF';
      if (iconText.includes('markdown')) return 'Markdown';
      if (iconText.includes('youtube') || iconText.includes('video')) return 'Video Overview';
      if (iconText.includes('audio') || iconText.includes('graphic_eq') || iconText.includes('podcasts')) return 'Audio Overview';
      if (iconText.includes('link') || iconText.includes('public') || iconText.includes('language')) return 'Web';
      if (iconText.includes('slide') || iconText.includes('present')) return 'Slide Deck';
      if (iconText.includes('mind') || iconText.includes('hub') || iconText.includes('account_tree')) return 'Mind Map';
      if (iconText.includes('quiz') || iconText.includes('help')) return 'Quiz';
      if (iconText.includes('style') || iconText.includes('flash')) return 'Flashcards';
      if (iconText.includes('article') || iconText.includes('description')) return 'Doc';
      return '';
    };

    // Capture Sources list (structured) using verified notebook.google.com selectors
    const notebook_sources = [];
    const seenSrc = new Set();
    const sourcesContainer = document.querySelector('source-picker, section.source-panel, [class*="source-panel"], [aria-label*="Sources" i]') || document;
    sourcesContainer.querySelectorAll('.single-source-container, [class*="source-item"], [data-test-id*="source-item"], [class*="source-card"]').forEach((el) => {
      if (el.closest('#chat-context-widget, #chat-context-drawer')) return;
      const titleEl = el.querySelector('.source-title, .source-title-column, .gemini-chat-group-title');
      let name = titleEl ? (titleEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
      if (!name) {
        const textParts = [];
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walker.nextNode())) {
          const p = n.parentElement;
          if (!p || isMaterialIcon(p) || p.closest('mat-icon, .google-symbols, mat-checkbox, button')) continue;
          const s = n.nodeValue.replace(/\s+/g, ' ').trim();
          if (s && s.length > 1 && !/^(more_vert|article|markdown|drive_pdf|label_auto|arrow_drop_down|Select all)$/i.test(s)) {
            textParts.push(s);
          }
        }
        name = textParts.join(' ').replace(/\s+/g, ' ').trim();
      }
      if (!name || name.length < 2 || seenSrc.has(name)) return;
      seenSrc.add(name);
      const cb = el.querySelector('input[type="checkbox"], [role="checkbox"]');
      const checked = cb ? (cb.checked || cb.getAttribute('aria-checked') === 'true') : true;
      const link = el.querySelector('a[href]')?.getAttribute('href') || '';
      const isGeminiGroup = !!(el.querySelector('.gemini-chat-group-title, .gemini-chat-group-icon, .gemini-chat-source-icon'));
      const srcType = isGeminiGroup
        ? 'Gemini Chat'
        : (detectIconType(el) || (/\.pdf\b/i.test(name) ? 'PDF' : (/\.md\b/i.test(name) ? 'Markdown' : 'Source')));
      notebook_sources.push({ title: name, source_type: srcType, url: link, is_checked: !!checked });
    });

    // Capture Studio & Media items (structured: type, duration, source_count, age, media_url, transcript)
    const activeMediaEl = document.querySelector('video, audio');
    const activeMediaUrl = activeMediaEl ? (activeMediaEl.currentSrc || activeMediaEl.getAttribute('src') || '') : '';
    let openTranscript = '';
    const trEl = document.querySelector('[class*="transcript"], [aria-label*="transcript" i]');
    if (trEl && !trEl.closest('#chat-context-widget, #chat-context-drawer')) {
      const trTxt = (trEl.innerText || '').trim();
      if (trTxt.length >= 30) openTranscript = trTxt;
    }

    const notebook_studio = [];
    const seenMedia = new Set();
    const studioContainer = document.querySelector('artifact-library, .artifact-library-container, studio-panel, section.studio-panel') || document;
    studioContainer.querySelectorAll('.artifact-item-button, .artifact-label-item-button, [class*="library-item"]').forEach((el) => {
      if (el.closest('#chat-context-widget, #chat-context-drawer, basic-create-artifact-button, .create-artifact-buttons-container, .create-artifact-button-container, .artifact-callout, .artifact-library-empty-state')) return;
      if (el.classList.contains('artifact-item-button-failed') || el.classList.contains('artifact-item-button-cancelled')) return;

      const artTitleEl = el.querySelector('.artifact-title');
      const artDetailsEl = el.querySelector('.artifact-details');
      const textParts = [];
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = walker.nextNode())) {
        const p = n.parentElement;
        if (!p || isMaterialIcon(p) || p.closest('mat-icon, .google-symbols, button.artifact-actions')) continue;
        const s = n.nodeValue.replace(/\s+/g, ' ').trim();
        if (s && s.length > 1 && !/^(play_arrow|more_vert|pause|download)$/i.test(s)) textParts.push(s);
      }
      const cleanTitle = (artTitleEl ? artTitleEl.textContent : (textParts[0] || '')).replace(/\s+/g, ' ').trim().slice(0, 180);
      const detailsText = (artDetailsEl ? artDetailsEl.textContent : textParts.slice(1).join(' ')).replace(/\s+/g, ' ').trim();
      const full = `${cleanTitle} ${detailsText}`.trim();
      if (!cleanTitle || cleanTitle.length < 2 || /spaced repetition|optimize your study time|Add sources, click|generation failed/i.test(full) || seenMedia.has(full)) return;
      seenMedia.add(full);

      const durMatch = full.match(/\b(\d{1,2}:\d{2}(?::\d{2})?)\b/);
      const cntMatch = full.match(/\b(\d+)\s+sources?\b/i);
      const ageMatch = full.match(/\b(\d+\s*[dhmw]\s+ago)\b/i);
      const ariaDesc = (el.querySelector('button[data-testid="artifact-open-button"]')?.getAttribute('aria-description') || '').trim();
      let mType = ariaDesc || detectIconType(el);
      if (!mType) {
        if (/cinematic|explainer|video/i.test(full)) mType = 'Video Overview';
        else if (/audio|podcast|deep dive/i.test(full)) mType = 'Audio Overview';
        else if (/slide|deck/i.test(full)) mType = 'Slide Deck';
        else if (/mind\s*map/i.test(full)) mType = 'Mind Map';
        else if (/flashcard/i.test(full)) mType = 'Flashcards';
        else if (/quiz/i.test(full)) mType = 'Quiz';
        else if (/infographic/i.test(full)) mType = 'Infographic';
        else if (/report|briefing|study guide|catalog/i.test(full)) mType = 'Report';
        else mType = 'Studio Item';
      }
      const isActiveItem =
        el.getAttribute('aria-selected') === 'true' ||
        el.getAttribute('aria-pressed') === 'true' ||
        el.classList.contains('selected') ||
        el.classList.contains('active') ||
        !!el.querySelector('[aria-label*="pause" i]');
      notebook_studio.push({
        title: cleanTitle,
        media_type: mType,
        duration: durMatch ? durMatch[1] : '',
        source_count: cntMatch ? parseInt(cntMatch[1], 10) : 0,
        age_label: ageMatch ? ageMatch[1] : '',
        media_url: isActiveItem ? activeMediaUrl : '',
        transcript: isActiveItem ? openTranscript : '',
      });
    });

    const canvases = [];
    // Capture only substantive open Studio Doc / Note Editor content (never UI icon chrome)
    const UI_CHROME_RX = /\b(?:play_arrow|open_in_new|expand_content|more_vert|thumb_up|thumb_down)\b/i;
    document.querySelectorAll('[class*="note-editor"], [class*="guide-content"], [class*="artifact-viewer"]').forEach((panel, idx) => {
      if (panel.closest('#chat-context-widget, #chat-context-drawer')) return;
      const clone = panel.cloneNode(true);
      clone.querySelectorAll('mat-icon, .material-icons, .material-symbols-outlined, .google-symbols, button, [role="button"], svg').forEach((n) => n.remove());
      const txt = (clone.innerText || clone.textContent || '').replace(/\s+/g, ' ').trim();
      if (txt.length >= 200 && !UI_CHROME_RX.test(txt)) {
        const pTitle = (panel.querySelector('h1, h2, [class*="title"]')?.textContent || '').trim();
        if (pTitle && !/^NotebookLM Viewer/i.test(pTitle)) {
          canvases.push({ title: pTitle, type: 'markdown', content: txt });
        }
      }
    });

    if (!msgs.length) {
      // Capture Notebook Overview / Summary card when no chat turns exist yet
      let overviewText = '';
      for (const sel of ['.notebook-summary', '[class*="summary-content"]', '[class*="notebook-description"]', 'chat-panel p', 'main p']) {
        const el = document.querySelector(sel);
        if (!el || el.closest('#chat-context-widget, #chat-context-drawer, source-picker, studio-panel, artifact-library')) continue;
        const t = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        if (t.length >= 60 && !/Studio output will be saved here|limits AI usage per Google plan/i.test(t)) {
          overviewText = t.slice(0, 4000);
          break;
        }
      }
      if (overviewText) {
        msgs.push({ role: 'assistant', text: `Notebook Overview (${notebook_sources.length} sources, ${notebook_studio.length} studio items):\n\n${overviewText}` });
      } else if (nbId || notebook_sources.length || notebook_studio.length) {
        msgs.push({ role: 'assistant', text: `NotebookLM snapshot: ${notebook_sources.length} sources, ${notebook_studio.length} studio items.` });
      }
    }

    return {
      id: nbId ? `notebooklm-${nbId}` : undefined,
      source: 'notebooklm',
      title,
      url,
      messages: msgs,
      canvases,
      notebook_sources,
      notebook_studio
    };
  }

  function extractNlmWizTokens() {
    let at = '', fsid = '', bl = '';
    for (const sc of document.scripts) {
      const txt = sc.textContent || '';
      if (!at) { const m = txt.match(/"SNlM0e"\s*:\s*"([^"]+)"/); if (m) at = m[1]; }
      if (!fsid) { const m = txt.match(/"FdrFJe"\s*:\s*"([^"]+)"/); if (m) fsid = m[1]; }
      if (!bl) { const m = txt.match(/"KjTSIf"\s*:\s*"([^"]+)"/); if (m) bl = m[1]; }
      if (at && fsid && bl) break;
    }
    return { at, fsid, bl: bl || 'boq_labs-tailwind-frontend_20261206.00_p0' };
  }

  async function callNotebookLMRpc(rpcId, params, sourcePath) {
    const { at, fsid, bl } = extractNlmWizTokens();
    if (!at) throw new Error('Missing SNlM0e token');
    const qs = new URLSearchParams({
      rpcids: rpcId,
      'source-path': sourcePath || location.pathname || '/',
      bl,
      hl: 'en',
      _reqid: String(Math.floor(100000 + Math.random() * 899999)),
      rt: 'c',
    });
    if (fsid) qs.set('f.sid', fsid);
    const url = `https://${location.host}/_/LabsTailwindUi/data/batchexecute?${qs.toString()}`;
    const body = new URLSearchParams({
      'f.req': JSON.stringify([[[rpcId, JSON.stringify(params), null, 'generic']]]),
      at,
    });
    const res = await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
      body: body.toString(),
    });
    if (!res.ok) throw new Error(`RPC ${rpcId} HTTP ${res.status}`);
    const raw = await res.text();
    const cleaned = raw.replace(/^\)\]\}'\s*\n?/, '');
    for (const line of cleaned.split('\n')) {
      const t = line.trim();
      if (!t || !t.startsWith('[')) continue;
      try {
        const parsed = JSON.parse(t);
        const items = Array.isArray(parsed) ? parsed : [];
        for (const item of items) {
          if (Array.isArray(item) && item[0] === 'wrb.fr' && item[1] === rpcId && typeof item[2] === 'string') {
            return JSON.parse(item[2]);
          }
        }
      } catch {}
    }
    return null;
  }

  async function fetchNotebookLMDataViaRpc(nbId) {
    if (!nbId) return null;
    const srcTypeMap = { 1: 'Google Doc', 2: 'Google Slides/Sheets', 3: 'PDF', 4: 'Pasted Text', 5: 'Web', 8: 'Generated Text', 9: 'YouTube', 11: 'Uploaded File', 13: 'Image', 14: 'Word Doc' };
    const studioTypeMap = { 1: 'Audio Overview', 2: 'Report', 3: 'Video Overview', 4: 'Flashcards', 7: 'Infographic', 8: 'Slide Deck', 9: 'Data Table' };
    const uuidRx = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

    const nbRes = await callNotebookLMRpc('rLM1Ne', [nbId, null, [2], null, 0], `/notebook/${nbId}`);
    const sourceById = new Map();
    const sources = [];
    const nbData = Array.isArray(nbRes) && Array.isArray(nbRes[0]) ? nbRes[0] : nbRes;
    const rawSources = Array.isArray(nbData) && Array.isArray(nbData[1]) ? nbData[1] : [];
    for (const src of rawSources) {
      if (!Array.isArray(src) || src.length < 2) continue;
      const sid = Array.isArray(src[0]) ? src[0][0] : null;
      const sTitle = typeof src[1] === 'string' ? src[1].trim() : '';
      if (!sTitle) continue;
      const meta = Array.isArray(src[2]) ? src[2] : [];
      const sTypeCode = meta.length > 4 ? meta[4] : null;
      const sUrl = (meta.length > 7 && Array.isArray(meta[7]) && typeof meta[7][0] === 'string') ? meta[7][0] : '';
      const sType = srcTypeMap[sTypeCode] || (/\.pdf\b/i.test(sTitle) ? 'PDF' : (/\.md\b/i.test(sTitle) ? 'Markdown' : 'Source'));
      const item = { title: sTitle, source_type: sType, url: sUrl, is_checked: true, source_id: sid || '' };
      if (sid) sourceById.set(sid, item);
      sources.push(item);
    }

    const stRes = await callNotebookLMRpc('gArtLc', [[2], nbId, 'NOT artifact.status = "ARTIFACT_STATUS_SUGGESTED"'], `/notebook/${nbId}`);
    const rawArts = Array.isArray(stRes) ? (Array.isArray(stRes[0]) ? stRes[0] : stRes) : [];
    const studio = [];
    const collectUuids = (node, outSet) => {
      if (!node) return;
      if (typeof node === 'string') { if (uuidRx.test(node)) outSet.add(node); return; }
      if (Array.isArray(node)) { for (const x of node) collectUuids(x, outSet); }
    };

    for (const art of rawArts) {
      if (!Array.isArray(art) || art.length < 5) continue;
      const aTitle = typeof art[1] === 'string' ? art[1].trim() : '';
      const tCode = art[2];
      const sCode = art[4];
      if (!aTitle || sCode === 4) continue; // skip failed/empty

      const usedIds = new Set();
      collectUuids(art[3], usedIds);
      if (tCode === 1 && Array.isArray(art[6])) collectUuids(art[6], usedIds);
      if (tCode === 3 && Array.isArray(art[8])) collectUuids(art[8], usedIds);
      const sourcesUsed = [];
      for (const uid of usedIds) {
        const hit = sourceById.get(uid);
        if (hit) sourcesUsed.push(hit.title);
      }

      let mediaUrl = '';
      let duration = '';
      let transcript = '';
      if (tCode === 1 && Array.isArray(art[6])) {
        if (typeof art[6][3] === 'string') mediaUrl = art[6][3];
        if (Array.isArray(art[6][9]) && typeof art[6][9][0] === 'number') {
          const secs = Math.round(art[6][9][0]);
          duration = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`;
        }
      } else if (tCode === 3 && Array.isArray(art[8])) {
        if (typeof art[8][3] === 'string') mediaUrl = art[8][3];
      } else if (tCode === 7 && Array.isArray(art[14])) {
        const u = art[14]?.[2]?.[0]?.[1]?.[0];
        if (typeof u === 'string' && u.startsWith('http')) mediaUrl = u;
      } else if (tCode === 8 && Array.isArray(art[16])) {
        if (typeof art[16][0] === 'string' && art[16][0].startsWith('http')) mediaUrl = art[16][0];
        else if (typeof art[16][3] === 'string' && art[16][3].startsWith('http')) mediaUrl = art[16][3];
      } else if (tCode === 2 && Array.isArray(art[7])) {
        const rContent = art[7]?.[1]?.[0];
        if (typeof rContent === 'string') transcript = rContent;
      } else if (tCode === 4 && Array.isArray(art[9]) && Array.isArray(art[9][1])) {
        try { transcript = JSON.stringify(art[9][1], null, 2); } catch {}
      }

      let ageLabel = '';
      for (const tsPos of [10, 15, 17]) {
        const cand = art[tsPos];
        if (Array.isArray(cand) && typeof cand[0] === 'number' && cand[0] > 1700000000) {
          const diffSec = Math.max(0, Math.floor(Date.now() / 1000 - cand[0]));
          const days = Math.floor(diffSec / 86400);
          ageLabel = days >= 1 ? `${days}d ago` : `${Math.max(1, Math.floor(diffSec / 3600))}h ago`;
          break;
        }
      }

      studio.push({
        title: aTitle.slice(0, 180),
        media_type: studioTypeMap[tCode] || 'Studio Item',
        duration,
        source_count: sourcesUsed.length,
        age_label: ageLabel,
        media_url: mediaUrl,
        transcript,
        sources_used: sourcesUsed,
      });
    }
    return { sources, studio };
  }

  function sanitizeMdFilename(title) {
    const clean = String(title || 'chat_context_source')
      .replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 90);
    return (clean || 'chat_context_source') + '.md';
  }

  async function pushFileToNotebookLM(title, text) {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const inOurUi = (el) => !!(el && el.closest && el.closest('#chat-context-drawer, #chat-context-widget'));
    const filename = sanitizeMdFilename(title);
    const body = String(text || '').trim();
    const mdContent = (body.startsWith('# ') ? body : `# ${title}\n\n${body}`).slice(0, 480000);
    const mdFile = new File([mdContent], filename, { type: 'text/markdown;charset=utf-8' });

    const nbMatch = window.location.href.match(/(?:notebook|notebooklm)\.google\.com\/(?:u\/\d+\/)?notebook\/([a-zA-Z0-9_-]+)/);
    const nbId = nbMatch ? nbMatch[1] : null;

    // Strategy 0: Direct authenticated NotebookLM batchexecute RPC (izAoDd) — zero modal fragility
    if (nbId) {
      const sourceData = [null, [filename, mdContent], null, 2, null, null, null, null, null, null, 1];
      const payloadShapes = [
        [[sourceData], nbId, [2, null, null, [1, null, null, null, null, null, null, null, null, null, [1]]]],
        [[sourceData], nbId, [2]],
      ];
      for (const params of payloadShapes) {
        try {
          const rpcRes = await callNotebookLMRpc('izAoDd', params, `/notebook/${nbId}`);
          const srcId = rpcRes?.[0]?.[0]?.[0]?.[0] || rpcRes?.[0]?.[0]?.[0] || null;
          if (typeof srcId === 'string' && srcId.length >= 8) {
            return { ok: true, method: 'rpc', filename, sourceId: srcId };
          }
        } catch (e) {
          console.warn('[ChatContext] izAoDd RPC upload attempt failed, trying fallback:', e?.message || e);
        }
      }
    }

    const findVisibleDialog = () => {
      const cands = Array.from(document.querySelectorAll('[role="dialog"], mat-dialog-container, .cdk-overlay-pane'));
      return cands.find((el) => {
        if (inOurUi(el)) return false;
        const r = el.getBoundingClientRect();
        return r.width > 120 && r.height > 120;
      }) || null;
    };

    const countSources = () => document.querySelectorAll(
      '.single-source-container, [class*="source-item"], [class*="single-source"], .source-title, [data-source-id]'
    ).length;

    const countSpinners = () => document.querySelectorAll('mat-spinner, mat-progress-spinner').length;

    const waitForUploadConfirm = async (beforeSources, beforeSpinners, maxSteps = 10) => {
      for (let i = 0; i < maxSteps; i++) {
        await sleep(150);
        if (!findVisibleDialog()) return true;
        if (countSources() > beforeSources) return true;
        if (countSpinners() > beforeSpinners) return true;
      }
      return false;
    };

    const setNativeValue = (el, val) => {
      const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
      if (setter) setter.call(el, val);
      else el.value = val;
      el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
      el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
    };

    const beforeSources = countSources();
    let dialog = findVisibleDialog();

    // Open "+ Add sources" dialog if not already open
    if (!dialog) {
      const addBtn = Array.from(document.querySelectorAll('button, [role="button"]')).find((b) => {
        if (inOurUi(b)) return false;
        const label = (b.textContent || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
        return /^\+?\s*add sources?$/i.test(label) || /\badd sources?\b/i.test(label);
      });
      if (addBtn) {
        addBtn.click();
        for (let i = 0; i < 12; i++) {
          await sleep(120);
          dialog = findVisibleDialog();
          if (dialog) break;
        }
      }
    }

    // Strategy 1: Use the modal's "Copied text" flow (100% reliable Angular form inside dialog)
    if (dialog) {
      try {
        const copiedBtn = Array.from(dialog.querySelectorAll('button, [role="button"], mat-chip, [tabindex]')).find((b) => {
          if (inOurUi(b)) return false;
          const lbl = (b.textContent || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
          return /copied text|paste text/i.test(lbl);
        });
        if (copiedBtn) {
          copiedBtn.click();
          let ta = null;
          for (let i = 0; i < 10; i++) {
            await sleep(120);
            dialog = findVisibleDialog() || dialog;
            ta = dialog.querySelector('textarea');
            if (ta) break;
          }
          if (ta) {
            const beforeSpinners = countSpinners();
            ta.focus();
            setNativeValue(ta, mdContent);
            await sleep(150);
            const insertBtn = Array.from(dialog.querySelectorAll('button, [role="button"]')).find((b) => {
              if (inOurUi(b) || b.disabled) return false;
              const lbl = (b.textContent || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
              return /^(insert|add|save|upload)$/i.test(lbl);
            });
            if (insertBtn) {
              insertBtn.click();
              if (await waitForUploadConfirm(beforeSources, beforeSpinners, 14)) {
                return { ok: true, method: 'copied-text', filename };
              }
            }
          }
        }
      } catch (e) {
        console.warn('[ChatContext] Copied text UI fallback failed:', e);
      }
    }

    // Strategy 2: Verified <input type="file"> inside the dialog only (never blind return!)
    if (dialog) {
      const inputs = Array.from(dialog.querySelectorAll('input[type="file"]')).filter((el) => !inOurUi(el));
      if (inputs.length) {
        try {
          const beforeSpinners = countSpinners();
          const dt = new DataTransfer();
          dt.items.add(mdFile);
          inputs[0].files = dt.files;
          inputs[0].dispatchEvent(new Event('input', { bubbles: true, composed: true }));
          inputs[0].dispatchEvent(new Event('change', { bubbles: true, composed: true }));
          if (await waitForUploadConfirm(beforeSources, beforeSpinners, 10)) {
            return { ok: true, method: 'file-input', filename };
          }
        } catch (e) {
          console.warn('[ChatContext] dialog file-input failed:', e);
        }
      }
    }

    // Strategy 3: Clean named .md download fallback (honest feedback, never false-positive)
    try {
      const blobUrl = URL.createObjectURL(mdFile);
      const a = document.createElement('a');
      a.href = blobUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      scheduleTransientTimer(() => URL.revokeObjectURL(blobUrl), 5000);
      return { ok: true, method: 'download', filename };
    } catch (e) {
      return { ok: false, error: `Could not upload or download ${filename}: ${e?.message || e}` };
    }
  }

  let servedFilesFilter = 'all';
  const downloadedServedKeys = new Set();
  const sessionServedFilesByChat = new Map();
  const dbArtifactsByChat = new Map();
  let fileScrollRunning = false;

  const SERVED_FILES_LS_KEY = 'ctx_served_files_v1';

  function loadLocalServedCache(cid) {
    if (cid && sessionServedFilesByChat.has(cid)) return sessionServedFilesByChat.get(cid);
    const cache = new Map();
    try {
      const raw = localStorage.getItem(SERVED_FILES_LS_KEY);
      if (raw) {
        const all = JSON.parse(raw);
        const list = all && Array.isArray(all[cid]) ? all[cid] : [];
        for (const sf of list) {
          if (sf && sf.filename) cache.set(sf.filename, { filename: sf.filename, type: sf.type || 'FILE' });
        }
      }
    } catch (_) {}
    if (cid) sessionServedFilesByChat.set(cid, cache);
    return cache;
  }

  function saveLocalServedCache(cid, cache) {
    if (!cid) return;
    sessionServedFilesByChat.set(cid, cache);
    try {
      const raw = localStorage.getItem(SERVED_FILES_LS_KEY);
      const all = raw ? (JSON.parse(raw) || {}) : {};
      all[cid] = Array.from(cache.values());
      const keys = Object.keys(all);
      if (keys.length > 100) {
        delete all[keys[0]];
      }
      localStorage.setItem(SERVED_FILES_LS_KEY, JSON.stringify(all));
    } catch (_) {}
  }

  function getActiveChatId() {
    return getCanonicalChatId(getNormalizedCurrentUrl());
  }

  async function loadActiveChatArtifacts(force = false) {
    const cid = getActiveChatId();
    if (!cid) return { served_files: [], canvases: [] };
    if (!force && dbArtifactsByChat.has(cid)) return dbArtifactsByChat.get(cid);
    try {
      const res = await sendMsgAsync({ action: 'GET_CHAT_ARTIFACTS', chat_id: cid }, 1);
      if (res && res.success) {
        const entry = { served_files: res.served_files || [], canvases: res.canvases || [] };
        dbArtifactsByChat.set(cid, entry);
        if (entry.served_files.length > 0) {
          const cache = loadLocalServedCache(cid);
          for (const sf of entry.served_files) {
            const fn = sf.filename || sf;
            if (fn) cache.set(fn, { filename: fn, type: sf.type || 'FILE' });
          }
          saveLocalServedCache(cid, cache);
        }
        updateServedFilesBadge();
        return entry;
      }
    } catch (_) {}
    return dbArtifactsByChat.get(cid) || { served_files: [], canvases: [] };
  }

  function findChatScrollContainers() {
    const scrollers = [];
    const msg = document.querySelector('user-query, model-response, [data-test-id="user-query"], [data-test-id="model-response"], [data-testid="vega-user-bubble"], [data-testid="vega-assistant-turn-stack"], message-content, generated-file, [data-testid="transcript-row"], [data-chatgpt-search-unit-key]');
    let el = msg ? msg.parentElement : null;
    while (el && el !== document.body) {
      const st = getComputedStyle(el);
      if (el.scrollHeight > el.clientHeight + 20 && (st.overflowY === 'auto' || st.overflowY === 'scroll' || el.tagName.toLowerCase().includes('scroller'))) {
        scrollers.push(el);
      }
      el = el.parentElement;
    }
    document.querySelectorAll('infinite-scroller.chat-history, .chat-history, [data-test-id="chat-history"], [data-chat-scrollport], main [class*="scroll"]').forEach(s => {
      if (s.scrollHeight > s.clientHeight + 20 && !scrollers.includes(s)) scrollers.push(s);
    });
    return scrollers;
  }

  async function scrollToLocateServedFile(targetFilename = null) {
    if (fileScrollRunning) return false;
    fileScrollRunning = true;
    const scanBtn = document.getElementById('ctx-files-scan-btn');
    if (scanBtn) scanBtn.textContent = '✕ Stop';
    let foundFile = null;
    try {
      let stable = 0;
      let prevTop = -1;
      for (let step = 0; step < 30 && fileScrollRunning; step++) {
        const live = discoverServedFiles();
        if (targetFilename) {
          foundFile = live.find(f => f.filename.toLowerCase() === targetFilename.toLowerCase());
          if (foundFile) {
            try { foundFile.el.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) {}
            renderServedFilesPopup();
            break;
          }
        }
        const scrollers = findChatScrollContainers();
        let anyMoved = false;
        let curTop = 0;
        for (const s of scrollers) {
          const before = s.scrollTop;
          const jump = Math.max(400, Math.floor(s.clientHeight * 0.8));
          s.scrollTop = Math.max(0, before - jump);
          curTop = Math.max(curTop, s.scrollTop);
          if (s.scrollTop !== before) anyMoved = true;
        }
        if (scrollers.length === 0) {
          const beforeY = window.scrollY;
          window.scrollBy(0, -600);
          if (window.scrollY !== beforeY) anyMoved = true;
        }
        await sleepMs(550);
        discoverServedFiles();
        renderServedFilesPopup();
        if (!anyMoved && curTop === prevTop) {
          stable++;
          if (stable >= 2) break;
        } else {
          stable = 0;
        }
        prevTop = curTop;
      }
    } finally {
      fileScrollRunning = false;
      if (scanBtn) scanBtn.textContent = '🔼 Scan Older';
      renderServedFilesPopup();
    }
    return foundFile;
  }

  function discoverServedFiles() {
    const files = [];
    const seen = new Set();
    const host = window.location.hostname;
    const cid = getActiveChatId();

    if (host.includes('gemini.google.com')) {
      document.querySelectorAll('generated-file').forEach((el) => {
        const nameEl = el.querySelector('.file-name-lr, [title]');
        let rawName = (nameEl?.getAttribute('title') || nameEl?.textContent || '').trim();
        const typeEl = el.querySelector('.file-type-lr');
        let fType = (typeEl?.textContent || '').trim().toUpperCase();
        if (!rawName) return;
        if (!fType && rawName.includes('.')) {
          fType = rawName.split('.').pop().toUpperCase();
        }
        if (fType && !rawName.toLowerCase().endsWith('.' + fType.toLowerCase())) {
          if (!/\.[a-z0-9]{1,6}$/i.test(rawName)) {
            rawName = `${rawName}.${fType.toLowerCase()}`;
          }
        }
        const dlBtn = el.querySelector('button[aria-label^="Download"], button[mat-icon-button], a[download], .chip-lr.clickable');
        const key = `${rawName}::${fType}`;
        if (!seen.has(key)) {
          seen.add(key);
          files.push({ key, filename: rawName, type: fType || 'FILE', onScreen: true, el, downloadEl: dlBtn || el });
        }
      });
    }

    // Generic download links (ChatGPT / Claude / fallback)
    document.querySelectorAll('main a[download], main a[href^="blob:"], [data-testid*="file"] a').forEach((a) => {
      const fn = (a.getAttribute('download') || a.textContent || '').trim();
      if (!fn || fn.length > 180) return;
      const ext = fn.includes('.') ? fn.split('.').pop().toUpperCase() : 'FILE';
      const key = `${fn}::${ext}`;
      if (!seen.has(key)) {
        seen.add(key);
        files.push({ key, filename: fn, type: ext, onScreen: true, el: a, downloadEl: a });
      }
    });

    if (cid && files.length > 0) {
      const cache = loadLocalServedCache(cid);
      let addedNew = false;
      for (const f of files) {
        if (!cache.has(f.filename)) addedNew = true;
        cache.set(f.filename, { filename: f.filename, type: f.type });
      }
      if (addedNew) {
        saveLocalServedCache(cid, cache);
        sendMsgAsync({
          action: 'SAVE_CHAT_ARTIFACTS',
          chat_id: cid,
          served_files: Array.from(cache.values()),
        }, 1).catch(() => {});
      }
    }

    return files;
  }

  function getMergedServedFiles() {
    const live = discoverServedFiles();
    const merged = [...live];
    const seenNames = new Set(live.map(f => f.filename.toLowerCase()));
    const cid = getActiveChatId();

    const addRemembered = (fn, ft) => {
      const name = String(fn || '').trim();
      if (!name || seenNames.has(name.toLowerCase())) return;
      seenNames.add(name.toLowerCase());
      const ext = String(ft || (name.includes('.') ? name.split('.').pop() : 'FILE')).toUpperCase();
      merged.push({ key: `${name}::${ext}`, filename: name, type: ext, onScreen: false, el: null, downloadEl: null });
    };

    if (cid) {
      for (const sf of loadLocalServedCache(cid).values()) {
        addRemembered(sf.filename, sf.type);
      }
    }
    if (cid && dbArtifactsByChat.has(cid)) {
      for (const sf of (dbArtifactsByChat.get(cid).served_files || [])) {
        addRemembered(sf.filename || sf, sf.type);
      }
    }
    return merged;
  }

  function updateServedFilesBadge() {
    const btn = document.getElementById('ctx-files-btn');
    if (btn) {
      const files = getMergedServedFiles();
      btn.textContent = files.length > 0 ? `📦 Files (${files.length})` : '📦 Files';
    }
    const popup = document.getElementById('ctx-files-popup');
    if (popup && popup.style.display !== 'none' && !fileScrollRunning) {
      renderServedFilesPopup();
    }
  }

  let _ctxFilesScrollTimer = null;
  if (!window.__ctxFilesScrollListenerAdded) {
    window.__ctxFilesScrollListenerAdded = true;
    document.addEventListener('scroll', (ev) => {
      const target = ev && ev.target;
      if (target && target.closest && target.closest('#chat-context-drawer')) return;
      if (_ctxFilesScrollTimer) clearTimeout(_ctxFilesScrollTimer);
      _ctxFilesScrollTimer = setTimeout(() => {
        updateServedFilesBadge();
      }, 180);
    }, { capture: true, passive: true });
  }

  function renderServedFilesPopup() {
    const pillsWrap = document.getElementById('ctx-files-pills');
    const canvasesWrap = document.getElementById('ctx-files-canvases-wrap');
    const canvasesList = document.getElementById('ctx-files-canvases');
    const btnAll = document.getElementById('ctx-files-filter-all');
    const btnZip = document.getElementById('ctx-files-filter-zip');
    if (!pillsWrap) return;

    if (btnAll && btnZip) {
      const isZip = servedFilesFilter === 'zip';
      btnAll.style.borderColor = isZip ? '#334155' : '#38bdf8';
      btnAll.style.background = isZip ? '#1e293b' : '#0c4a6e';
      btnAll.style.color = isZip ? '#94a3b8' : '#e0f2fe';
      btnZip.style.borderColor = isZip ? '#38bdf8' : '#334155';
      btnZip.style.background = isZip ? '#0c4a6e' : '#1e293b';
      btnZip.style.color = isZip ? '#e0f2fe' : '#94a3b8';
    }

    while (pillsWrap.firstChild) pillsWrap.removeChild(pillsWrap.firstChild);
    const allFiles = getMergedServedFiles();
    const visible = servedFilesFilter === 'zip'
      ? allFiles.filter(f => f.type === 'ZIP' || f.filename.toLowerCase().endsWith('.zip'))
      : allFiles;

    if (visible.length === 0) {
      pillsWrap.appendChild(domEl('span', { style: 'font-size:11px;color:#64748b;' },
        allFiles.length === 0 ? 'No served files detected yet. Click "🔼 Scan Older" for earlier turns.' : 'No .zip files in this chat.'));
    } else {
      for (const f of visible) {
        const isDone = downloadedServedKeys.has(f.key);
        const isOffScreen = !f.onScreen;
        const icon = isDone ? '✓' : (isOffScreen ? '🔼' : '⬇');
        const borderCol = isDone ? '#15803d' : (isOffScreen ? '#78350f' : '#334155');
        const bgCol = isDone ? '#052e16' : (isOffScreen ? '#1c1917' : '#1e293b');
        const textCol = isDone ? '#86efac' : (isOffScreen ? '#fcd34d' : '#e2e8f0');
        const pill = domEl('button', {
          title: isOffScreen ? `Off-screen in chat — click to scroll up and download ${f.filename}` : `Download ${f.filename}`,
          style: `display:inline-flex;align-items:center;gap:5px;padding:4px 9px;border-radius:999px;font-size:11px;cursor:pointer;transition:all 0.15s;border:1px solid ${borderCol};background:${bgCol};color:${textCol};`
        },
          domEl('span', null, icon),
          domEl('span', { style: 'max-width:205px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;' }, f.filename),
          isOffScreen ? domEl('span', { style: 'font-size:9px;color:#fbbf24;' }, 'scroll') : null,
          domEl('span', { style: 'font-size:9px;padding:1px 5px;border-radius:999px;background:#0f172a;color:#38bdf8;border:1px solid #1e3a5f;' }, f.type)
        );
        pill.onclick = async () => {
          try {
            if (f.onScreen && f.downloadEl && typeof f.downloadEl.click === 'function') {
              f.downloadEl.click();
              downloadedServedKeys.add(f.key);
              renderServedFilesPopup();
              setStatus('synced', `Downloaded ${f.filename}`);
            } else {
              setStatus('syncing', `Scrolling to ${f.filename}...`);
              const located = await scrollToLocateServedFile(f.filename);
              if (located && located.downloadEl && typeof located.downloadEl.click === 'function') {
                located.downloadEl.click();
                downloadedServedKeys.add(f.key);
                renderServedFilesPopup();
                setStatus('synced', `Downloaded ${f.filename}`);
              } else {
                setStatus('error', `Could not locate ${f.filename} in DOM`);
              }
            }
          } catch (err) {
            console.error('[Chat Context] Pill download error:', err);
          }
        };
        pillsWrap.appendChild(pill);
      }
    }

    if (canvasesWrap && canvasesList) {
      while (canvasesList.firstChild) canvasesList.removeChild(canvasesList.firstChild);
      const cid = getActiveChatId();
      const dbArt = cid ? dbArtifactsByChat.get(cid) : null;
      const cvs = (dbArt && Array.isArray(dbArt.canvases)) ? dbArt.canvases : [];
      if (cvs.length > 0) {
        canvasesWrap.style.display = 'block';
        for (const cv of cvs) {
          const cvPill = domEl('button', {
            title: `Open canvas: ${cv.title || 'Untitled'}`,
            style: 'display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border-radius:999px;font-size:10px;cursor:pointer;border:1px solid #312e81;background:#1e1b4b;color:#c7d2fe;'
          },
            domEl('span', null, '🎨'),
            domEl('span', { style: 'max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;' }, cv.title || 'Untitled')
          );
          cvPill.onclick = () => {
            const fp = document.getElementById('ctx-files-popup');
            if (fp) fp.style.display = 'none';
            const inp = document.getElementById('ctx-search-input');
            const clr = document.getElementById('ctx-search-clear-btn');
            if (inp && cv.title) {
              inp.value = cv.title;
              if (clr) clr.style.display = 'block';
            }
            if (typeof switchTab === 'function') switchTab('canvases', false);
            if (typeof loadCanvases === 'function') loadCanvases(cv.title || '');
          };
          canvasesList.appendChild(cvPill);
        }
      } else {
        canvasesWrap.style.display = 'none';
      }
    }
  }

  function _finalizeGenericChat(source, label, convoId, url, titleStripRe, msgs) {
    const cleanMsgs = [];
    for (const m of (msgs || [])) {
      const text = String(m?.text || '').replace(/\n{3,}/g, '\n\n').trim();
      if (!text) continue;
      const role = m.role === 'user' ? 'user' : 'assistant';
      const prev = cleanMsgs[cleanMsgs.length - 1];
      if (prev && prev.role === role && prev.text === text) continue;
      cleanMsgs.push({ role, text });
    }
    if (cleanMsgs.length === 0) return null;
    let title = (document.title || '').replace(titleStripRe, '').trim();
    if (!title || title.toLowerCase() === label.toLowerCase()) {
      const firstUser = cleanMsgs.find(m => m.role === 'user');
      title = (firstUser ? firstUser.text : cleanMsgs[0].text).slice(0, 64).replace(/\n/g, ' ').trim();
    }
    return {
      id: convoId ? `${source}-${convoId}` : undefined,
      source,
      title: title || `${label} Chat`,
      url,
      messages: cleanMsgs,
      canvases: []
    };
  }

  function extractPerplexityChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/search\/([a-zA-Z0-9._-]+)/);
    const convoId = m ? m[1] : '';
    const url = convoId ? `https://www.perplexity.ai/search/${convoId}` : rawUrl.split('?')[0].split('#')[0];
    const msgs = [];
    const nodes = document.querySelectorAll('[data-testid="query-text"], h1.group\\/query, div.prose, [class*="markdown-content"]');
    if (nodes.length > 0) {
      nodes.forEach(el => {
        if (el.closest('#chat-context-drawer')) return;
        const isUser = el.matches('[data-testid="query-text"], h1.group\\/query');
        msgs.push({ role: isUser ? 'user' : 'assistant', text: (el.innerText || el.textContent || '').trim() });
      });
    } else {
      document.querySelectorAll('main h1, main article').forEach(el => {
        if (el.closest('#chat-context-drawer')) return;
        const isUser = el.tagName === 'H1';
        msgs.push({ role: isUser ? 'user' : 'assistant', text: (el.innerText || el.textContent || '').trim() });
      });
    }
    return _finalizeGenericChat('perplexity', 'Perplexity', convoId, url, /\s*[-–|]\s*Perplexity.*$/i, msgs);
  }

  function extractGrokChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/(?:chat|c|share)\/([a-zA-Z0-9_-]+)/);
    const convoId = m ? m[1] : '';
    const url = convoId ? `https://grok.com/chat/${convoId}` : rawUrl.split('?')[0].split('#')[0];
    const STATUS_ONLY = /^(?:planning next moves|working through it|generating special creative content|exploring generative art algorithms|localing dev)$/i;
    const items = [];
    const bubbleText = (el) => {
      const clone = el.cloneNode(true);
      clone.querySelectorAll('h2[data-no-copy], [data-testid="conversation-trace"], [data-testid="conversation-working"], [data-testid="conversation-tool-calls"], [data-testid="user-message-actions"], [data-testid="response-footer-actions"], button, svg, script, style').forEach(n => n.remove());
      return (clone.innerText || clone.textContent || '').replace(/\n{3,}/g, '\n\n').trim();
    };
    document.querySelectorAll('[data-testid="user-message"]').forEach(el => {
      if (el.closest('#chat-context-drawer')) return;
      const src = el.querySelector('[data-bubble-text]') || el;
      items.push({ el, role: 'user', text: bubbleText(src) });
    });
    document.querySelectorAll('[data-testid="assistant-message"]').forEach(el => {
      if (el.closest('#chat-context-drawer')) return;
      const prose = Array.from(el.querySelectorAll('[data-testid="conversation-prose"]'));
      const text = (prose.length ? prose.map(bubbleText).filter(Boolean).join('\n\n') : bubbleText(el)).trim();
      items.push({ el, role: 'assistant', text });
    });
    items.sort((a, b) => ((a.el.compareDocumentPosition(b.el) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1));
    const msgs = [];
    for (const item of items) {
      const text = item.text;
      if (!text || STATUS_ONLY.test(text.replace(/\s+/g, ' ').trim())) continue;
      const prev = msgs[msgs.length - 1];
      if (prev && prev.text === text) continue;
      msgs.push({ role: item.role, text });
    }
    return _finalizeGenericChat('grok', 'Grok', convoId, url, /\s*[-\u2013|]\s*Grok.*$/i, msgs);
  }

  function extractDeepSeekChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/chat\/s\/([a-zA-Z0-9_-]+)/);
    const convoId = m ? m[1] : '';
    const url = convoId ? `https://chat.deepseek.com/a/chat/s/${convoId}` : rawUrl.split('?')[0].split('#')[0];
    const msgs = [];
    const nodes = document.querySelectorAll('.ds-message, [data-virtual-list-item-key], .ds-markdown');
    nodes.forEach(el => {
      if (el.closest('#chat-context-drawer')) return;
      if (el.matches('.ds-markdown') && el.closest('.ds-message')) return;
      const isAssistant = el.matches('.ds-markdown') || Boolean(el.querySelector('.ds-markdown'));
      const text = (el.innerText || el.textContent || '').trim();
      if (text) msgs.push({ role: isAssistant ? 'assistant' : 'user', text });
    });
    return _finalizeGenericChat('deepseek', 'DeepSeek', convoId, url, /\s*[-–|]\s*DeepSeek.*$/i, msgs);
  }

  function extractMistralChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/chat\/([a-zA-Z0-9_-]+)/);
    const convoId = m ? m[1] : '';
    const url = convoId ? `https://chat.mistral.ai/chat/${convoId}` : rawUrl.split('?')[0].split('#')[0];
    const msgs = [];
    const nodes = document.querySelectorAll('[data-message-author-role], [data-testid*="message"]');
    nodes.forEach(el => {
      if (el.closest('#chat-context-drawer')) return;
      const roleAttr = (el.getAttribute('data-message-author-role') || el.getAttribute('data-testid') || '').toLowerCase();
      const isUser = roleAttr.includes('user') || roleAttr.includes('human');
      const text = (el.innerText || el.textContent || '').trim();
      if (text) msgs.push({ role: isUser ? 'user' : 'assistant', text });
    });
    if (msgs.length === 0) {
      document.querySelectorAll('main .prose').forEach((el, idx) => {
        if (el.closest('#chat-context-drawer')) return;
        const text = (el.innerText || el.textContent || '').trim();
        if (text) msgs.push({ role: idx % 2 === 0 ? 'user' : 'assistant', text });
      });
    }
    return _finalizeGenericChat('mistral', 'Mistral Le Chat', convoId, url, /\s*[-–|]\s*(?:Le Chat|Mistral).*$/i, msgs);
  }

  function extractAIStudioChat() {
    const rawUrl = window.location.href;
    const m = rawUrl.match(/\/prompts\/([a-zA-Z0-9_-]+)/);
    const convoId = m ? m[1] : '';
    const url = convoId ? `https://aistudio.google.com/prompts/${convoId}` : rawUrl.split('?')[0].split('#')[0];
    const msgs = [];
    const turns = document.querySelectorAll('ms-chat-turn, [data-turn-role]');
    turns.forEach(el => {
      if (el.closest('#chat-context-drawer')) return;
      const roleAttr = (el.getAttribute('data-turn-role') || el.querySelector('[data-turn-role]')?.getAttribute('data-turn-role') || '').toLowerCase();
      const isUser = roleAttr === 'user' || Boolean(el.querySelector('.chat-turn-container.user, [class*="user-turn"]'));
      const text = (el.innerText || el.textContent || '').trim();
      if (text) msgs.push({ role: isUser ? 'user' : 'assistant', text });
    });
    return _finalizeGenericChat('aistudio', 'Google AI Studio', convoId, url, /\s*[-–|]\s*Google AI Studio.*$/i, msgs);
  }

  function extractChat() {
    const host = window.location.hostname;
    let chat = null;
    if (host.includes('notebooklm.google.com') || host.includes('notebook.google.com')) {
      chat = extractNotebookLMChat();
    } else if (host.includes('claude.ai')) {
      chat = extractClaudeChat();
    } else if (host.includes('chatgpt.com') || host.includes('openai.com')) {
      chat = extractChatGPTChat();
    } else if (host.includes('gemini.google.com')) {
      chat = extractGeminiChat();
    } else if (host.includes('perplexity.ai')) {
      chat = extractPerplexityChat();
    } else if (host.includes('grok.com')) {
      chat = extractGrokChat();
    } else if (host.includes('chat.deepseek.com')) {
      chat = extractDeepSeekChat();
    } else if (host.includes('chat.mistral.ai')) {
      chat = extractMistralChat();
    } else if (host.includes('aistudio.google.com')) {
      chat = extractAIStudioChat();
    }
    // Self-learning DOM subtraction fallback for all other web AI hosts — also
    // preferred when a learned rule exists or when a heuristic extractor missed
    // one of the two roles (e.g., captured only assistant replies).
    const isCoreHost = host.includes('gemini.google.com')
      || host.includes('notebooklm.google.com')
      || host.includes('notebook.google.com')
      || host.includes('claude.ai')
      || host.includes('chatgpt.com')
      || host.includes('openai.com');
    const grokDomOk = host.includes('grok.com') && chat && chat.messages && chat.messages.length > 0;
    if (!isCoreHost && !grokDomOk && window.__chatContextAutoLearner) {
      // Single source of truth for non-core hosts: prefer the self-learning
      // extractor's output whenever it finds messages so heuristic extractors
      // cannot produce competing noisy syncs. Grok is excluded when the
      // stable data-testid extractor already returned document order.
      const learnedChat = window.__chatContextAutoLearner.extractChat();
      if (learnedChat && learnedChat.messages && learnedChat.messages.length > 0) {
        chat = learnedChat;
      }
    }
    if (chat) {
      const sf = getMergedServedFiles().map(({ filename, type }) => ({ filename, type }));
      if (sf.length > 0) chat.served_files = sf;
    }
    updateServedFilesBadge();
    return chat;
  }


  // =========================================================================
  // Gemini MAIN-World Artifact & Monaco Capture Bridge (v2.2.5)
  // =========================================================================
  const CC_GEMINI_CHANNEL = 'CHAT_CONTEXT_GEMINI_MAIN_V1';
  const CC_TPL_STORAGE_KEY = 'cc_gemini_rpc_tpls_v1';
  const _geminiMonacoModels = new Map();     // uri -> { text, lang }
  const _geminiNetArtifacts = new Map();     // artifactId -> { id, title, type, content, updated }
  const _geminiPendingTrapReqs = new Map();  // reqId -> resolve
  const _transientTimers = new Set();
  let _geminiMainReqSeq = 1;
  let _geminiSyncTimer = null;

  function scheduleTransientTimer(fn, delayMs) {
    if (_cleanedUp) return null;
    const tid = setTimeout(() => {
      _transientTimers.delete(tid);
      if (!_cleanedUp) fn();
    }, delayMs);
    _transientTimers.add(tid);
    return tid;
  }

  function clearTransientTimers() {
    for (const tid of _transientTimers) {
      clearTimeout(tid);
    }
    _transientTimers.clear();
  }

  function clearPendingTrapReqs() {
    for (const [reqId, resolver] of _geminiPendingTrapReqs.entries()) {
      try { resolver(null); } catch (_) {}
      _geminiPendingTrapReqs.delete(reqId);
    }
  }

  function postToGeminiMain(type, payload, reqId) {
    if (!window.location.hostname.includes('gemini.google.com')) return;
    try {
      window.postMessage(
        { __cc_channel: CC_GEMINI_CHANNEL, dir: 'iso->main', type, payload, reqId },
        window.location.origin
      );
    } catch (_) {}
  }

  function decodeBardVeMetadataKey(jslog) {
    if (!jslog || typeof jslog !== 'string') return null;
    const m = jslog.match(/BardVeMetadataKey:([A-Za-z0-9+/=_-]+)/);
    if (!m) return null;
    try {
      let b64 = m[1].replace(/-/g, '+').replace(/_/g, '/');
      while (b64.length % 4) b64 += '=';
      return JSON.parse(atob(b64));
    } catch (_) {
      return null;
    }
  }

  function discoverGeminiChipMetadata() {
    const items = [];
    if (!window.location.hostname.includes('gemini.google.com')) return items;
    const seen = new Set();

    document.querySelectorAll('immersive-entry-chip, generated-file').forEach((el) => {
      const tag = el.tagName.toLowerCase();
      const jslogEls = [el, ...el.querySelectorAll('[jslog*="BardVeMetadataKey"]')];
      let canvasId = '';
      let respId = '';
      for (const je of jslogEls) {
        const meta = decodeBardVeMetadataKey(je.getAttribute('jslog'));
        if (!meta) continue;
        const flat = JSON.stringify(meta);
        const cm = flat.match(/c_[0-9a-f]{8,}_[0-9a-f]{4,}_[A-Za-z0-9_.\-]+/);
        if (cm && !canvasId) canvasId = cm[0];
        const rm = flat.match(/r_[0-9a-f]{8,}/);
        if (rm && !respId) respId = rm[0];
      }
      const isClosed = !!el.querySelector('button[aria-label^="Open"], gem-processing-card button');
      const title = getCanvasTitleFromElement(el) || (el.textContent || '').trim().split(/\s+/).slice(0, 6).join(' ');
      const key = canvasId || (respId ? `${respId}:${title}` : '');
      if (key && !seen.has(key)) {
        seen.add(key);
        items.push({
          tag,
          kind: canvasId ? 'canvas' : 'file',
          id: canvasId || respId,
          title,
          isClosed,
          el,
        });
      }
    });
    return items;
  }

  function requestGeminiMonacoAndReplay() {
    if (!window.location.hostname.includes('gemini.google.com')) return;
    if (document.querySelector('.monaco-editor[data-uri], xap-code-editor')) {
      postToGeminiMain('CC_GET_MONACO', {}, `monaco_${_geminiMainReqSeq++}`);
    }
    const chips = discoverGeminiChipMetadata();
    const toReplay = chips
      .filter((it) => it.isClosed && it.id && !_geminiNetArtifacts.has(it.id))
      .map((it) => ({ id: it.id, kind: it.kind }));
    if (toReplay.length > 0) {
      postToGeminiMain('CC_REPLAY_IDS', { items: toReplay });
    }
  }

  function scheduleGeminiArtifactSync() {
    if (_geminiSyncTimer) clearTimeout(_geminiSyncTimer);
    _geminiSyncTimer = setTimeout(() => {
      _geminiSyncTimer = null;
      lastDomFingerprint = '';
      try { performSync(false); } catch (_) {}
    }, 600);
  }

  function deriveArtifactTitle(artifactId, fallbackTitle) {
    if (fallbackTitle && fallbackTitle.length > 2) return fallbackTitle;
    if (!artifactId) return 'Gemini Artifact';
    const stripped = artifactId.replace(/^c_[0-9a-f]+_[0-9a-f]+_/i, '');
    return stripped || artifactId;
  }

  if (window.location.hostname.includes('gemini.google.com')) {
    // Hydrate previously learned Learn-Once RPC templates from chrome.storage.local
    try {
      chrome.storage?.local?.get([CC_TPL_STORAGE_KEY], (res) => {
        if (chrome.runtime?.lastError) return;
        const list = res && Array.isArray(res[CC_TPL_STORAGE_KEY]) ? res[CC_TPL_STORAGE_KEY] : [];
        if (list.length > 0) postToGeminiMain('CC_HYDRATE_TPLS', list);
      });
    } catch (_) {}

    const CC_GEMINI_RPC_ID_RE = /^[A-Za-z0-9_-]{3,24}$/;
    const CC_GEMINI_BUILD_RE = /^[A-Za-z0-9._-]{3,80}$/;
    const CC_GEMINI_ART_ID_RE = /^(?:c_[0-9a-f]{8,}_[0-9a-f]{4,}_[A-Za-z0-9_.\-]+|r_[0-9a-f]{8,})$/;
    const CC_GEMINI_TPL_KINDS = new Set(['canvas', 'file']);
    const CC_GEMINI_ART_TYPES = new Set(['code', 'markdown']);
    const CC_GEMINI_MAIN_TYPES = new Set([
      'CC_MAIN_READY',
      'CC_MONACO_MODELS',
      'CC_TPL_LEARNED',
      'CC_NET_ARTIFACTS',
      'CC_BLOB_TRAP_RESULT',
    ]);
    let _tplStorageQueue = Promise.resolve();
    function enqueueTplWrite(fn) {
      _tplStorageQueue = _tplStorageQueue.then(fn, fn);
      return _tplStorageQueue;
    }

    const onGeminiMainMessage = (ev) => {
      if (ev.source !== window || ev.origin !== window.location.origin || !ev.data || typeof ev.data !== 'object' || ev.data.__cc_channel !== CC_GEMINI_CHANNEL || ev.data.dir !== 'main->iso') return;
      const { type, payload } = ev.data;
      if (typeof type !== 'string' || !CC_GEMINI_MAIN_TYPES.has(type)) return;

      if (type === 'CC_MAIN_READY') {
        try {
          chrome.storage?.local?.get([CC_TPL_STORAGE_KEY], (res) => {
            if (chrome.runtime?.lastError) return;
            const list = res && Array.isArray(res[CC_TPL_STORAGE_KEY]) ? res[CC_TPL_STORAGE_KEY] : [];
            if (list.length > 0) postToGeminiMain('CC_HYDRATE_TPLS', list);
            requestGeminiMonacoAndReplay();
          });
        } catch (_) {}
      } else if (type === 'CC_MONACO_MODELS' && payload && Array.isArray(payload.models)) {
        let updated = false;
        for (const m of payload.models.slice(0, 20)) {
          if (!m || typeof m.uri !== 'string' || !m.uri || m.uri.length > 512) continue;
          if (typeof m.text !== 'string' || !m.text || m.text.length > 5000000) continue;
          const lang = typeof m.lang === 'string' && m.lang.length <= 64 ? m.lang : '';
          const prev = _geminiMonacoModels.get(m.uri);
          if (!prev || prev.text.length !== m.text.length || prev.text !== m.text) {
            _geminiMonacoModels.set(m.uri, { text: m.text, lang });
            updated = true;
          }
        }
        if (updated) scheduleGeminiArtifactSync();
      } else if (type === 'CC_TPL_LEARNED' && payload && typeof payload === 'object') {
        const build = typeof payload.build === 'string' ? payload.build : '';
        const kind = typeof payload.kind === 'string' ? payload.kind : '';
        const rpcId = typeof payload.rpcId === 'string' ? payload.rpcId : '';
        const freqTpl = typeof payload.freqTpl === 'string' ? payload.freqTpl : '';
        if (
          !CC_GEMINI_BUILD_RE.test(build) ||
          !CC_GEMINI_TPL_KINDS.has(kind) ||
          !CC_GEMINI_RPC_ID_RE.test(rpcId) ||
          !freqTpl || freqTpl.length > 16384 || !freqTpl.includes('{{ID}}')
        ) {
          return;
        }
        const cleanTpl = { build, kind, rpcId, freqTpl };
        enqueueTplWrite(() => new Promise((resolve) => {
          try {
            chrome.storage?.local?.get([CC_TPL_STORAGE_KEY], (res) => {
              if (chrome.runtime?.lastError) { resolve(); return; }
              const prev = (res && Array.isArray(res[CC_TPL_STORAGE_KEY])) ? res[CC_TPL_STORAGE_KEY] : [];
              const next = prev.filter((t) => !(t && t.build === cleanTpl.build && t.kind === cleanTpl.kind));
              next.push(cleanTpl);
              chrome.storage.local.set({ [CC_TPL_STORAGE_KEY]: next.slice(-12) }, () => {
                void chrome.runtime?.lastError;
                resolve();
              });
            });
          } catch (_) {
            resolve();
          }
        }));
        // Immediately replay any other unopened chips on this page using the newly learned template
        scheduleTransientTimer(requestGeminiMonacoAndReplay, 250);
      } else if (type === 'CC_NET_ARTIFACTS' && payload && Array.isArray(payload.artifacts)) {
        let changed = false;
        const chips = discoverGeminiChipMetadata();
        const titleById = new Map(chips.map((c) => [c.id, c.title]));
        for (const art of payload.artifacts.slice(0, 30)) {
          if (
            !art ||
            typeof art.artifactId !== 'string' || !CC_GEMINI_ART_ID_RE.test(art.artifactId) ||
            typeof art.content !== 'string' || art.content.length < 30 || art.content.length > 5000000
          ) {
            continue;
          }
          const artType = typeof art.type === 'string' && CC_GEMINI_ART_TYPES.has(art.type) ? art.type : 'code';
          const prev = _geminiNetArtifacts.get(art.artifactId);
          if (!prev || art.content.length > prev.content.length) {
            _geminiNetArtifacts.set(art.artifactId, {
              id: art.artifactId,
              title: deriveArtifactTitle(art.artifactId, titleById.get(art.artifactId)),
              type: artType,
              content: art.content,
              updated: new Date().toISOString(),
            });
            changed = true;
          }
        }
        if (changed) scheduleGeminiArtifactSync();
      } else if (type === 'CC_BLOB_TRAP_RESULT' && payload && typeof payload.reqId === 'string' && payload.reqId.length <= 64) {
        const resolver = _geminiPendingTrapReqs.get(payload.reqId);
        if (resolver) {
          _geminiPendingTrapReqs.delete(payload.reqId);
          resolver(payload.result || null);
        }
      }
    };
    window.addEventListener('message', onGeminiMainMessage);
    window.__ccCleanupGeminiMsg = () => window.removeEventListener('message', onGeminiMainMessage);
  }

  function _isSkillFrontmatter(text) {
    return /^\s*---\s*\r?\n[\s\S]*?\bname\s*:[\s\S]*?\bdescription\s*:[\s\S]*?\r?\n---/i.test(text || '');
  }

  function extractChatGPTCanvases() {
    const canvases = [];
    const seenIds = new Set();
    const hasSkillCardInPage = Array.from(document.querySelectorAll('span[class*="group/resource-row"]')).some(row => {
      const label = row.querySelector('button[aria-label^="Open preview of "]')?.getAttribute('aria-label') || row.textContent || '';
      return /skill\.md/i.test(label);
    });

    // 1. ChatGPT Writing Blocks (replacement for deprecated Canvas)
    const wbNodes = document.querySelectorAll('[data-client-defined-widget="writing_block"], [data-testid="chatgpt-writing-block"]');
    wbNodes.forEach((node, idx) => {
      if (node.matches('[data-testid="chatgpt-writing-block"]') && node.parentElement?.closest('[data-client-defined-widget="writing_block"]')) {
        return;
      }
      const parsed = parseChatGPTWritingBlock(node, idx);
      const id = `chatgpt-wb-${parsed.wbId}`;
      if (seenIds.has(id)) return;
      seenIds.add(id);
      if (!parsed.content || parsed.content.length < 30) return;

      const turnHasSkillFile = Boolean(
        parsed.widget.closest('[data-chatgpt-assistant-response], [data-chatgpt-search-unit-key]')?.textContent?.match(/\bSKILL\.md\b/i)
      );
      const isSkill = parsed.isSkill || (turnHasSkillFile && hasSkillCardInPage && /\b(activation|workflow|purpose)\b/i.test(parsed.content));
      const type = isSkill ? 'skill' : (parsed.variant || 'document');

      canvases.push({
        id: isSkill ? `chatgpt-skill-${parsed.title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64) || parsed.wbId}` : id,
        title: parsed.title,
        type,
        content: parsed.content,
        updated: new Date().toISOString(),
      });
    });

    // 2. ChatGPT Downloadable File Cards (metadata-only pointers; never overwrite full Writing Blocks)
    document.querySelectorAll('span[class*="group/resource-row"]').forEach((row, idx) => {
      const parsed = parseChatGPTResourceRow(row);
      if (!parsed) return;
      const { filename, badge, isSkillFile } = parsed;

      const slug = filename.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64) || String(idx + 1);
      const id = `chatgpt-file-${slug}`;
      if (seenIds.has(id)) return;
      // Never clobber a full Writing Block with the same normalized title
      const normName = filename.replace(/\.[^.]+$/, '').replace(/[-_]+/g, ' ').toLowerCase();
      if (canvases.some(cv => cv.title.toLowerCase() === filename.toLowerCase() || cv.title.toLowerCase() === normName)) {
        return;
      }
      seenIds.add(id);

      canvases.push({
        id,
        title: filename,
        type: isSkillFile ? 'skill_ref' : 'file_ref',
        content: `Downloadable ChatGPT file: ${filename} (${badge})`,
        updated: new Date().toISOString(),
      });
    });

    return canvases;
  }

  function extractClaudeCanvases() {
    const canvases = [];
    const capturedFiles = new Set();

    // 1. Open Claude Side Pane ([data-testid="chat-side-pane"])
    const sidePane = document.querySelector('[data-testid="chat-side-pane"]');
    if (sidePane) {
      const activeTab = sidePane.querySelector('[data-vtb-id][data-selected="true"]') || sidePane.querySelector('[data-vtb-id]');
      const vtbId = (activeTab?.getAttribute('data-vtb-id') || '').trim();
      const tabLabel = (activeTab?.querySelector('[data-vtb-label="true"]')?.textContent || sidePane.getAttribute('aria-label') || '').trim();
      const skillViewer = sidePane.querySelector('[data-skill-file-viewer="true"]');
      const wiggleEl = sidePane.querySelector('#wiggle-file-content');

      if (skillViewer) {
        // Slug priority: parent folder of .../SKILL.md in data-vtb-id -> H1 -> tabLabel
        let slug = '';
        const folderMatch = vtbId.match(/\/([^/]+)\/SKILL\.md$/i);
        if (folderMatch && folderMatch[1]) {
          slug = folderMatch[1].trim();
        } else if (vtbId) {
          const baseMatch = vtbId.match(/\/([^/]+?)(?:\.skill|\.md)?$/i);
          if (baseMatch && baseMatch[1] && !/^skill$/i.test(baseMatch[1])) slug = baseMatch[1].trim();
        }

        const isRawMode = Boolean(sidePane.querySelector('input[type="radio"][value="raw"]:checked'));
        let fullSkillMd = '';

        if (isRawMode) {
          const rawEl = sidePane.querySelector('#wiggle-file-content pre, #wiggle-file-content code, #wiggle-file-content .cm-content') || wiggleEl;
          fullSkillMd = (rawEl?.innerText || rawEl?.textContent || '').trim();
        }

        if (!fullSkillMd) {
          const descEl = skillViewer.querySelector('[data-skill-description] .standard-markdown') || skillViewer.querySelector('[data-skill-description]');
          const desc = (descEl?.innerText || descEl?.textContent || '').replace(/^Description\s*/i, '').replace(/\s+/g, ' ').trim();

          const bodyNodes = Array.from(skillViewer.querySelectorAll('#wiggle-file-content .standard-markdown'))
            .filter(el => !el.closest('[data-skill-description]'));
          const bodyMd = bodyNodes
            .map(el => (typeof htmlToMarkdown === 'function' ? htmlToMarkdown(el) : (el.innerText || el.textContent || '')).trim())
            .filter(Boolean)
            .join('\n\n');

          if (!slug) {
            const h1Text = (bodyNodes[0]?.querySelector('h1')?.textContent || '').trim();
            if (h1Text) slug = h1Text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
          }
          if (!slug) slug = (tabLabel || 'claude-skill').replace(/\.md$/i, '').toLowerCase().replace(/[^a-z0-9]+/g, '-');

          if (bodyMd && _isSkillFrontmatter(bodyMd)) {
            fullSkillMd = bodyMd;
          } else if (bodyMd) {
            const escapedDesc = (desc || `Claude skill: ${slug}`).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
            fullSkillMd = `---\nname: ${slug}\ndescription: "${escapedDesc}"\n---\n\n${bodyMd}`;
          }
        }

        if (fullSkillMd && fullSkillMd.length >= 30) {
          const safeSlug = (slug || 'claude-skill').toLowerCase().replace(/[^a-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64) || 'claude-skill';
          canvases.push({
            id: `claude-skill-${safeSlug}`,
            title: safeSlug,
            type: 'skill',
            content: fullSkillMd,
            updated: new Date().toISOString(),
          });
          if (tabLabel) capturedFiles.add(tabLabel.toLowerCase());
          capturedFiles.add('skill.md');
        }
      } else if (wiggleEl) {
        // Non-skill side-pane file / artifact viewer
        let content = '';
        let type = 'markdown';
        const codeEl = wiggleEl.querySelector('pre code, pre, .cm-content');
        if (codeEl && !wiggleEl.querySelector('.standard-markdown')) {
          content = (codeEl.innerText || codeEl.textContent || '').trim();
          type = 'code';
        } else {
          content = (typeof htmlToMarkdown === 'function' ? htmlToMarkdown(wiggleEl) : (wiggleEl.innerText || wiggleEl.textContent || '')).trim();
        }
        if (content && content.length >= 30) {
          let title = tabLabel || (vtbId.split('/').pop() || 'Claude Artifact');
          const isSkill = /^skill\.md$/i.test(title) || _isSkillFrontmatter(content);
          if (isSkill) {
            const fmMatch = content.match(/^---\s*\n([\s\S]*?)\n---/);
            const nm = fmMatch ? fmMatch[1].match(/^name:\s*["']?(.*?)["']?$/m) : null;
            if (nm && nm[1].trim()) title = nm[1].trim();
            type = 'skill';
          }
          const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64) || 'artifact';
          canvases.push({
            id: isSkill ? `claude-skill-${slug}` : `claude-pane-${slug}`,
            title,
            type,
            content,
            updated: new Date().toISOString(),
          });
          if (tabLabel) capturedFiles.add(tabLabel.toLowerCase());
          capturedFiles.add(title.toLowerCase());
        }
      }
    }

    // 2. Collapsed In-Chat File / Skill Cards ([data-testid="file-card-block"])
    document.querySelectorAll('[data-testid="file-card-block"]').forEach((card, idx) => {
      const openBtn = card.querySelector('[data-testid="file-card-open"]');
      const fname = (
        openBtn?.textContent ||
        openBtn?.getAttribute('aria-label')?.replace(/^View\s+/i, '') ||
        ''
      ).trim();
      if (!fname) return;

      // Skip if this card is currently open & already captured from side pane
      if (openBtn?.getAttribute('aria-current') === 'true' && capturedFiles.size > 0) return;
      if (capturedFiles.has(fname.toLowerCase())) return;

      const descId = openBtn?.getAttribute('aria-describedby') || '';
      const badgeEl = descId ? document.getElementById(descId) : null;
      const badge = (badgeEl?.textContent || '').trim() || 'File';
      const isSkillRef = /^skill$/i.test(badge) || /^skill\.md$/i.test(fname);

      const slug = fname.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64) || String(idx + 1);
      canvases.push({
        id: `claude-ref-${slug}-${idx + 1}`,
        title: fname,
        type: isSkillRef ? 'skill_ref' : 'file_ref',
        content: `Claude ${isSkillRef ? 'Skill' : 'File'} card (${badge}): ${fname} — open side pane to capture full body`,
        updated: new Date().toISOString(),
      });
    });

    return canvases;
  }

  function isGeminiPermissionCard(elOrText) {
    const isEl = elOrText && typeof elOrText === 'object' && typeof elOrText.querySelector === 'function';
    const hasPermLinkEl = isEl && Boolean(elOrText.querySelector('a[href*="lm_task_permissions"]'));
    if (hasPermLinkEl) return true;
    const raw = isEl
      ? (elOrText.innerText || elOrText.textContent || '')
      : String(elOrText || '');
    const text = raw.replace(/\s+/g, ' ').trim();
    if (!text) return false;
    if (/support\.google\.com\/gemini\?p=lm_task_permissions/i.test(text)) return true;
    if (text.length > 2000) return false;
    const hasAsk = /\bLet Gemini use\b/i.test(text);
    const hasButtons = /\bDon['’]t allow\b/i.test(text) && /\b(?:Allow once|Always allow)\b/i.test(text);
    const hasPermDisclaimer =
      /\bChoose to let Gemini take action on this app without asking again\b/i.test(text) &&
      /\bReview permissions\b/i.test(text);
    return (hasAsk && hasButtons) || hasPermDisclaimer;
  }

  function extractCanvases() {
    const host = window.location.hostname || '';
    if (host.includes('chatgpt.com') || host.includes('openai.com')) {
      try { return extractChatGPTCanvases(); } catch (e) { console.warn('[Chat Context] ChatGPT canvas extraction error:', e); return []; }
    }
    if (host.includes('claude.ai')) {
      try { return extractClaudeCanvases(); } catch (e) { console.warn('[Chat Context] Claude canvas extraction error:', e); return []; }
    }
    const canvases = [];
    try {
      // Target strictly genuine top-level canvas chips and editor panels:
      const canvasContainers = document.querySelectorAll(
        'immersive-entry-chip, immersive-editor, immersive-panel, aside[class*="immersive"]'
      );

      canvasContainers.forEach((panel, idx) => {
        if (panel.id === 'chat-context-widget' || panel.closest?.('#chat-context-widget') || panel.id === 'chat-context-drawer' || panel.closest?.('#chat-context-drawer')) return;

        // Skip nested inner containers if an outer container is already matching
        if (panel.parentElement && panel.parentElement.closest('immersive-entry-chip, immersive-panel, immersive-editor')) {
          return;
        }
        if (isGeminiPermissionCard(panel)) return;

        let title = getCanvasTitleFromElement(panel);

        let content = '';
        let type = 'markdown';

        // Monaco editor (prefer 100% untruncated MAIN-world ITextModel over virtualized DOM lines)
        const monacoHost = panel.querySelector('.monaco-editor[data-uri]');
        if (monacoHost) {
          const uri = monacoHost.getAttribute('data-uri') || '';
          const fullModel = uri ? _geminiMonacoModels.get(uri) : null;
          if (fullModel && fullModel.text && fullModel.text.length >= 30) {
            content = fullModel.text;
            type = 'code';
          } else {
            postToGeminiMain('CC_GET_MONACO', {}, `monaco_${_geminiMainReqSeq++}`);
          }
        }
        if (!content) {
          const monacoLines = panel.querySelectorAll('.view-lines .view-line');
          if (monacoLines.length > 0) {
            content = Array.from(monacoLines).map(l => l.innerText).join('\n');
            type = 'code';
          }
        }

        // CodeMirror 6
        if (!content) {
          const cmLines = panel.querySelectorAll('.cm-content .cm-line');
          if (cmLines.length > 0) {
            content = Array.from(cmLines).map(l => l.innerText).join('\n');
            type = 'code';
          } else {
            const cmContent = panel.querySelector('.cm-content');
            if (cmContent) {
              content = cmContent.innerText;
              type = 'code';
            }
          }
        }

        // ProseMirror or contenteditable
        if (!content) {
          const editable = panel.querySelector('#extended-response-markdown-content .ProseMirror')
                        || panel.querySelector('#extended-response-markdown-content')
                        || panel.querySelector('.ProseMirror[aria-label*="Canvas" i]')
                        || panel.querySelector('.ProseMirror, .tiptap, [contenteditable="true"]');
          if (editable) {
            content = htmlToMarkdown(editable);
            type = 'markdown';
          }
        }

        // Document container within immersive chip
        if (!content) {
          const docContainer = panel.querySelector('.doc-preview, .document-content, .canvas-content');
          if (docContainer) {
            content = htmlToMarkdown(docContainer);
            type = 'markdown';
          }
        }

        // HTML web-preview iframe (srcdoc or same-origin)
        if (!content) {
          const previewFrames = panel.querySelectorAll('web-preview iframe, iframe');
          for (const ifr of previewFrames) {
            let htmlStr = ifr.getAttribute('srcdoc') || '';
            if (!htmlStr) {
              try {
                if (ifr.contentDocument && ifr.contentDocument.documentElement) {
                  htmlStr = '<!DOCTYPE html>\n' + ifr.contentDocument.documentElement.outerHTML;
                }
              } catch (e) {}
            }
            if (htmlStr && htmlStr.length >= 250) {
              content = htmlStr;
              type = 'html';
              break;
            }
          }
        }

        // Generic code block / pre / textarea fallback inside canvas panel
        if (!content) {
          const codeEl = panel.querySelector('pre code, pre, textarea');
          if (codeEl) {
            content = codeEl.tagName === 'TEXTAREA' ? (codeEl.value || '') : (codeEl.innerText || codeEl.textContent || '');
            if (content) type = 'code';
          }
        }

        content = (content || '').trim();

        // Clean toolbar residue from raw DOM title
        title = title.replace(/\s*(Contents\s*Share\s*&\s*Export\s*Create|Contents|Share\s*&\s*Export|Share|Export|Download|Close|Create)\s*$/i, '').replace(/\s+/g, ' ').trim();

        const isGenericTitle = !title || /^(canvas|artifact|card)\s*\d+$/i.test(title) || /^(untitled|canvas|document)$/i.test(title);

        // Content-first title extraction: Check frontmatter, top # Heading, or HTML title
        let contentTitle = '';
        const fmMatch = content.match(/^---\s*\n([\s\S]*?)\n---/);
        if (fmMatch) {
          const tMatch = fmMatch[1].match(/^title:\s*["']?(.*?)["']?$/m);
          if (tMatch && tMatch[1].trim()) {
            contentTitle = tMatch[1].trim();
          }
        }

        if (!contentTitle) {
          const bodyText = fmMatch ? content.slice(fmMatch[0].length) : content;
          const h1Match = bodyText.match(/^#\s+(.+)$/m);
          if (h1Match && h1Match[1].trim()) {
            contentTitle = h1Match[1].trim().replace(/^(?:H1|Title|Document)\s*:\s*/i, '').replace(/[*_`]/g, '').trim();
          }
        }

        if (!contentTitle && (type === 'code' || type === 'html')) {
          const htmlMatch = content.match(/<title>(.*?)<\/title>/i);
          if (htmlMatch && htmlMatch[1].trim()) {
            contentTitle = htmlMatch[1].trim();
          }
        }

        // Prioritize content title if DOM title is generic or if content heading is longer/more descriptive
        if (contentTitle && (isGenericTitle || contentTitle.length > title.length)) {
          title = contentTitle;
        } else if (!title) {
          title = `Canvas ${idx + 1}`;
        }

        // Enforce minimum 30 characters so short code snippets/schemas are captured
        if (content && content.length >= 30) {
          const normTitle = title.toLowerCase();
          const existing = canvases.find(c => c.title.toLowerCase() === normTitle);
          if (!existing) {
            canvases.push({
              id: `canvas-${idx + 1}`,
              title: title,
              type: type,
              content: content,
              updated: new Date().toISOString()
            });
          } else if (content.length > existing.content.length) {
            existing.content = content;
            existing.type = type;
          }
        }
      });

      // Also search for any inline artifact cards in chat that have expandable/embedded content
      const artifactCards = document.querySelectorAll('artifact-card, [data-test-id="artifact-card"]');
      artifactCards.forEach((card, idx) => {
        if (isGeminiPermissionCard(card)) return;
        const cardTitleEl = card.querySelector('.title, [data-test-id="card-title"], h3, h4');
        let cardTitle = cardTitleEl ? cardTitleEl.textContent.trim() : `Artifact ${idx + 1}`;
        cardTitle = cardTitle.replace(/\s*(Export|Download|Close)\s*$/i, '').replace(/\s+/g, ' ').trim();
        const codeBlock = card.querySelector('pre, code, .content');
        if (codeBlock) {
          const cardContent = codeBlock.innerText.trim();
          if (cardContent && cardContent.length > 10) {
            const normTitle = cardTitle.toLowerCase();
            const existing = canvases.find(c => c.title.toLowerCase() === normTitle);
            if (!existing) {
              canvases.push({
                id: `card-${idx + 1}`,
                title: cardTitle,
                type: 'code',
                content: cardContent,
                updated: new Date().toISOString()
              });
            } else if (cardContent.length > existing.content.length) {
              existing.content = cardContent;
              existing.type = 'code';
            }
          }
        }
      });
      // Capture open <generated-file-senna-preview> blocks (CSV/JSON/text previews in Gemini Task Chats)
      document.querySelectorAll('generated-file-senna-preview').forEach((prevEl, idx) => {
        const titleEl = prevEl.querySelector('.title, .title-container, h3, h4');
        let fTitle = titleEl ? titleEl.textContent.trim() : `Generated File ${idx + 1}`;
        fTitle = fTitle.replace(/\s*(Export|Download|Fullscreen|Close)\s*$/gi, '').replace(/\s+/g, ' ').trim();
        const bodyEl = prevEl.querySelector('pre, code, .content, .preview-content') || prevEl;
        let fContent = (bodyEl.innerText || bodyEl.textContent || '').trim();
        if (fTitle && fContent.startsWith(fTitle)) fContent = fContent.slice(fTitle.length).trim();
        fContent = fContent.replace(/^Export\s*/i, '').trim();
        if (fContent.length >= 30) {
          const normTitle = fTitle.toLowerCase();
          const existing = canvases.find(cv => cv.title.toLowerCase() === normTitle);
          if (!existing) {
            canvases.push({ id: `genfile-${idx + 1}`, title: fTitle, type: 'code', content: fContent, updated: new Date().toISOString() });
          } else if (fContent.length > existing.content.length) {
            existing.content = fContent;
          }
        }
      });

      // v2.10.0: Scoped Google Workspace artifact card capture (only genuine artifact/link cards, NOT casual links in model-response; hydrated to real files by Chat Context)
      if (window.location.hostname.includes('gemini.google.com')) {
        const seenDriveIds = new Set();
        document.querySelectorAll('remy-output-artifact-card a[href], link-block a[href]').forEach((aEl) => {
          const href = aEl.getAttribute('href') || '';
          const m = href.match(/https:\/\/(?:docs|drive)\.google\.com\/(document|spreadsheets|presentation|file)\/d\/([a-zA-Z0-9_-]{10,})/);
          if (!m) return;
          const kind = m[1];
          const driveId = m[2];
          if (seenDriveIds.has(driveId)) return;
          seenDriveIds.add(driveId);
          const cardEl = aEl.closest('remy-output-artifact-card, link-block') || aEl;
          const titleEl = cardEl.querySelector('.title, .artifact-title, .gds-title-m, h1, h2, h3, [data-test-id*="title"]');
          let dTitle = (titleEl ? (titleEl.innerText || titleEl.textContent) : (aEl.innerText || aEl.textContent) || '').replace(/\s+/g, ' ').trim();
          if (!dTitle || dTitle.length < 2) dTitle = `Google ${kind} (${driveId.slice(0, 8)})`;
          const cleanUrl = kind === 'file'
            ? `https://drive.google.com/file/d/${driveId}`
            : `https://docs.google.com/${kind}/d/${driveId}`;
          const cid = `gdrive-${driveId}`;
          if (!canvases.some(cv => cv.id === cid)) {
            canvases.push({
              id: cid,
              title: dTitle.slice(0, 140),
              content: `Google Workspace Artifact (${kind})\nDrive ID: ${driveId}\nURL: ${cleanUrl}`,
              type: 'gdrive_link',
            });
          }
        });

        // v2.3.0: Inline Skill Cards (<action-card> containing gem-banner-title-slot)
        document.querySelectorAll('action-card').forEach((cardEl, idx) => {
          if (cardEl.closest('remy-output-artifact-card') || cardEl.querySelector('remy-output-artifact-card')) return;
          if (isGeminiPermissionCard(cardEl)) return;
          const titleSlot = cardEl.querySelector('[data-test-id="gem-banner-title-slot"]');
          if (!titleSlot) return;
          let sTitle = (titleSlot.innerText || titleSlot.textContent || '').replace(/\s+/g, ' ').trim();
          if (!sTitle) sTitle = `Skill Card ${idx + 1}`;

          const bodyRoot = cardEl.querySelector('.markdown, message-content, .card-content, .content') || cardEl;
          let sContent = '';
          try {
            sContent = typeof htmlToMarkdown === 'function'
              ? htmlToMarkdown(bodyRoot).trim()
              : (bodyRoot.innerText || bodyRoot.textContent || '').trim();
          } catch (_e) {
            sContent = (bodyRoot.innerText || bodyRoot.textContent || '').trim();
          }
          if (sTitle && sContent.startsWith(sTitle)) {
            sContent = sContent.slice(sTitle.length).trim();
          }
          if (isGeminiPermissionCard(sContent)) return;
          if (sContent.length >= 20) {
            const normTitle = sTitle.toLowerCase();
            const slugId = normTitle.replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64) || String(idx + 1);
            const existing = canvases.find(cv => cv.title.toLowerCase() === normTitle);
            if (!existing) {
              canvases.push({
                id: `skill-card-${slugId}`,
                title: sTitle,
                type: 'skill',
                content: sContent,
                updated: new Date().toISOString(),
              });
            } else if (sContent.length > existing.content.length) {
              existing.content = sContent;
              existing.type = 'skill';
            }
          }
        });
      }

      // Merge passive-sniffed & Learn-Once RPC-replayed Gemini artifacts (unopened chips + full wire bodies)
      if (window.location.hostname.includes('gemini.google.com') && _geminiNetArtifacts.size > 0) {
        for (const art of _geminiNetArtifacts.values()) {
          if (!art || !art.content || art.content.length < 30) continue;
          const normTitle = (art.title || '').toLowerCase();
          const existing = canvases.find(cv => cv.id === art.id || (normTitle && cv.title.toLowerCase() === normTitle));
          if (!existing) {
            canvases.push({
              id: art.id,
              title: art.title,
              type: art.type || 'code',
              content: art.content,
              updated: art.updated || new Date().toISOString(),
            });
          } else if (art.content.length > existing.content.length) {
            existing.content = art.content;
            existing.type = art.type || existing.type;
          }
        }
      }
    } catch (e) {
      console.warn('[Chat Context] Canvas extraction error:', e);
    }

    return canvases;
  }

  function getDomFingerprint() {
    const nodes = document.querySelectorAll(
      'message-content, .model-response-text, [data-message-author-role], .user-message, .agent-turn, [data-chatgpt-search-unit-key], [data-testid="transcript-row"]'
    );
    const canvases = document.querySelectorAll(
      'immersive-entry-chip, immersive-panel, immersive-editor, generated-file, generated-file-senna-preview, [data-testid="chatgpt-writing-block"], [data-testid="chat-side-pane"], [data-skill-file-viewer="true"], [data-testid="file-card-block"]'
    );
    if ((!nodes || nodes.length === 0) && (!canvases || canvases.length === 0)) return '';
    const first = nodes && nodes.length ? nodes[0] : null;
    const last = nodes && nodes.length ? nodes[nodes.length - 1] : null;
    const lastCv = canvases && canvases.length ? canvases[canvases.length - 1] : null;
    const activeTab = document.querySelector('[data-vtb-id][data-selected="true"]')?.getAttribute('data-vtb-id') || '';
    const wiggleLen = (document.querySelector('#wiggle-file-content')?.textContent || '').length;
    return nodes.length + ':' + (first ? (first.textContent || '').slice(0, 40) : '') + ':' + (last ? (last.textContent || '').slice(-60) : '') + '|' + canvases.length + ':' + (lastCv ? (lastCv.textContent || '').length : 0) + '|' + activeTab + ':' + wiggleLen;
  }

  let backfillRunning = false;
  let backfillCancelled = false;
  let censorCheckPending = false;

  function sleepMs(ms) {
    return new Promise(r => setTimeout(r, ms));
  }

  async function sendMsgAsync(msg, retries = 3) {
    const delays = [100, 200, 400];
    for (let attempt = 0; attempt <= retries; attempt++) {
      const res = await new Promise(resolve => {
        try {
          chrome.runtime.sendMessage(msg, resp => {
            if (chrome.runtime.lastError) resolve({ success: false, error: chrome.runtime.lastError.message, _transient: true });
            else resolve(resp || { success: false });
          });
        } catch (err) {
          resolve({ success: false, error: String(err), _transient: true });
        }
      });
      if (res.success || !res._transient || attempt === retries || (res.error || '').includes('context invalidated')) {
        return res;
      }
      await sleepMs(delays[attempt] || 400);
    }
    return { success: false, error: 'Service worker unavailable' };
  }

  function collectSidebarChatsIntoMap(map) {
    const items = collectSidebarChats();
    let added = 0;
    for (const it of items) {
      if (!map.has(it.convoId)) {
        map.set(it.convoId, it);
        added++;
      }
    }
    return added;
  }

  async function scrollSidebarStep(collectedMap) {
    let moved = false;
    const scrollers = new Set(document.querySelectorAll(
      'infinite-scroller, .conversations-container, [data-test-id="conversations-list"], side-nav-content, mat-sidenav, nav'
    ));
    const links = document.querySelectorAll('a[href*="/app/"], a[href*="/gem/"], a[href*="/chat/"], nav a[href*="/c/"]');
    if (links.length > 0) {
      let el = links[links.length - 1].parentElement;
      while (el && el !== document.body) {
        if (el.scrollHeight > el.clientHeight + 20) {
          scrollers.add(el);
        }
        el = el.parentElement;
      }
      try {
        links[links.length - 1].scrollIntoView({ block: 'end' });
      } catch (e) {}
    }
    for (const s of scrollers) {
      if (s.scrollHeight > s.clientHeight + 20) {
        const prev = s.scrollTop;
        s.scrollTop = s.scrollHeight;
        s.dispatchEvent(new Event('scroll', { bubbles: true }));
        if (s.scrollTop !== prev) moved = true;
      }
      for (const child of s.querySelectorAll('div')) {
        if (child.scrollHeight > child.clientHeight + 20 && getComputedStyle(child).overflowY !== 'visible') {
          const prev = child.scrollTop;
          child.scrollTop = child.scrollHeight;
          child.dispatchEvent(new Event('scroll', { bubbles: true }));
          if (child.scrollTop !== prev) moved = true;
        }
      }
    }
    await sleepMs(1000);
    const added = collectSidebarChatsIntoMap(collectedMap);
    return { moved, added };
  }

  function normalizeChatTitle(t) {
    return String(t || '').trim().toLowerCase().replace(/\s+/g, ' ');
  }

  function collectSidebarChats() {
    const host = window.location.hostname;
    const seen = new Set();
    const items = [];
    let roots = [];
    let selector = 'a[href*="/app/"], a[href*="/gem/"]';
    if (host.includes('gemini.google.com')) {
      roots = Array.from(document.querySelectorAll('[data-test-id="all-conversations"], side-nav-content, mat-sidenav, infinite-scroller'));
    } else if (host.includes('claude.ai')) {
      selector = 'a[href*="/chat/"]';
      roots = Array.from(document.querySelectorAll('nav, aside, [data-testid*="sidebar"]'));
    } else if (host.includes('chatgpt.com') || host.includes('chat.openai.com')) {
      selector = 'a[href*="/c/"]';
      roots = Array.from(document.querySelectorAll('nav'));
    }
    const containers = roots.length > 0 ? roots : [document];
    const linkEls = [];
    for (const c of containers) {
      c.querySelectorAll(selector).forEach(el => linkEls.push(el));
    }

    linkEls.forEach(el => {
      if (el.closest('main, #chat-context-drawer, user-query, model-response')) return;
      const href = el.getAttribute('href') || el.href || '';
      if (!href || href.includes('accounts.google.com') || href.includes('SignOutOptions')) return;
      let convoId = '';
      let chatId = '';
      if (host.includes('gemini.google.com')) {
        const m = href.match(/\/(?:app|share|task|tasks|prompt|gem\/[^/]+)\/([a-zA-Z0-9_-]+)/);
        if (m) { convoId = m[1]; chatId = 'gemini-' + convoId; }
      } else if (host.includes('claude.ai')) {
        const m = href.match(/\/chat\/([a-zA-Z0-9_-]+)/);
        if (m) { convoId = m[1]; chatId = 'claude-' + convoId; }
      } else {
        const m = href.match(/\/c\/([a-zA-Z0-9_-]+)/);
        if (m) { convoId = m[1]; chatId = 'chatgpt-' + convoId; }
      }
      if (!convoId || convoId.length < 6 || seen.has(convoId)) return;
      seen.add(convoId);
      const titleEl = el.querySelector('.title-text, [tooltiptruncationtext]') || el;
      const title = (el.getAttribute('aria-label') || titleEl.textContent || '').trim();
      const fullUrl = href.startsWith('http') ? href : (window.location.origin + (href.startsWith('/') ? href : '/' + href));
      items.push({ convoId, chatId, title, url: fullUrl, el });
    });
    return items;
  }

  async function scrollChatToBeginning() {
    let prevMsgs = -1;
    let prevSh = -1;
    let stable = 0;
    for (let step = 0; step < 20 && backfillRunning; step++) {
      const scrollers = findChatScrollContainers();
      for (const s of scrollers) s.scrollTop = 0;
      window.scrollTo(0, 0);

      const msgs = document.querySelectorAll('user-query, model-response, [data-test-id="user-query"], [data-test-id="model-response"], [data-testid="vega-user-bubble"], [data-testid="vega-assistant-turn-stack"], [data-testid="transcript-row"], [data-chatgpt-search-unit-key]').length;
      const sh = scrollers.length ? Math.max(...scrollers.map(s => s.scrollHeight)) : document.body.scrollHeight;
      if (msgs === prevMsgs && sh === prevSh) {
        stable++;
        if (stable >= 2) break;
      } else {
        stable = 0;
      }
      prevMsgs = msgs;
      prevSh = sh;
      await sleepMs(650);
    }
  }

  let backfillPageRunning = false;

  async function toggleBackfillPage() {
    const btn = document.getElementById('ctx-backfill-page-btn');
    if (backfillPageRunning) {
      backfillPageRunning = false;
      if (btn) btn.textContent = 'Stopping...';
      return;
    }
    if (backfillRunning) {
      setStatus('syncing', 'Pause sidebar Backfill first');
      return;
    }

    backfillPageRunning = true;
    if (btn) {
      btn.textContent = '⏸ Stop Page';
      btn.style.color = '#fca5a5';
      btn.style.borderColor = '#7f1d1d';
    }

    const turnSelector = 'user-query, model-response, [data-test-id="user-query"], [data-test-id="model-response"], [data-testid="vega-user-bubble"], [data-testid="vega-assistant-turn-stack"], [data-testid="transcript-row"], [data-chatgpt-search-unit-key]';
    const spinnerSelector = '[role="progressbar"], mat-spinner, mat-progress-spinner, .loading-spinner, [aria-busy="true"]';
    const maxSteps = 300;
    const stableRequired = 6;
    let prevMsgs = -1;
    let prevSh = -1;
    let lastSyncedMsgs = -1;
    let stable = 0;
    let syncRuns = 0;
    const startedAt = Date.now();

    try {
      for (let step = 1; step <= maxSteps && backfillPageRunning; step++) {
        const scrollers = findChatScrollContainers();
        for (const s of scrollers) {
          try { s.scrollTop = 0; } catch (_) {}
        }
        try { window.scrollTo(0, 0); } catch (_) {}

        const msgs = document.querySelectorAll(turnSelector).length;
        const sh = scrollers.length ? Math.max(...scrollers.map(s => s.scrollHeight || 0)) : (document.body ? document.body.scrollHeight : 0);
        const isLoading = !!document.querySelector(spinnerSelector);
        const elapsedSec = Math.round((Date.now() - startedAt) / 1000);

        if (msgs !== prevMsgs || sh !== prevSh) {
          stable = 0;
          prevMsgs = msgs;
          prevSh = sh;
          setStatus('syncing', `⬆ ${msgs} msgs · step ${step} (${elapsedSec}s)`);
          // Incrementally persist newly loaded turns so pauses or tab lag never lose progress
          if (msgs > lastSyncedMsgs) {
            try {
              await performSync(false, true);
              lastSyncedMsgs = msgs;
              syncRuns++;
            } catch (_) {}
          }
          await sleepMs(1200);
        } else if (isLoading) {
          // Spinner / lazy-load active: keep waiting without counting toward completion
          setStatus('syncing', `⬆ ${msgs} msgs · waiting for load… (${elapsedSec}s)`);
          await sleepMs(2500);
        } else {
          stable++;
          const waitMs = Math.min(5000, 1800 + stable * 600);
          setStatus('syncing', `⬆ ${msgs} msgs · checking top (${stable}/${stableRequired}, ${elapsedSec}s)`);
          if (stable >= stableRequired) break;
          await sleepMs(waitMs);
        }
      }

      // Final pass to guarantee all currently loaded turns are persisted
      try {
        await performSync(true, true);
      } catch (_) {}

      const finalMsgs = document.querySelectorAll(turnSelector).length;
      const doneMsg = backfillPageRunning
        ? `Page backfill done (${finalMsgs} msgs, ${syncRuns + 1} syncs)`
        : `Page backfill paused (${finalMsgs} msgs)`;
      setStatus('synced', doneMsg);
    } catch (err) {
      setStatus('error', 'Page backfill error');
    } finally {
      backfillPageRunning = false;
      if (btn) {
        btn.textContent = '⬆ Backfill Page';
        btn.style.color = '#6ee7b7';
        btn.style.borderColor = '#065f46';
      }
    }
  }

  const BACKFILL_STORAGE_KEY = 'ctx_backfill_queue_v1';

  function loadBackfillState() {
    try {
      const raw = localStorage.getItem(BACKFILL_STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || !Array.isArray(parsed.queue)) return null;
      return parsed;
    } catch (e) {
      return null;
    }
  }

  function saveBackfillState(state) {
    try {
      localStorage.setItem(BACKFILL_STORAGE_KEY, JSON.stringify(state));
    } catch (e) {}
  }

  function clearBackfillState() {
    try {
      localStorage.removeItem(BACKFILL_STORAGE_KEY);
    } catch (e) {}
  }

  function refreshBackfillButtonLabel(btn) {
    if (!btn) return;
    const cancelBtn = document.getElementById('ctx-backfill-cancel-btn');
    const saved = loadBackfillState();
    const hasSaved = !!(saved && (saved.queue.length > 0 || !saved.sidebarDone));
    if (cancelBtn) {
      cancelBtn.style.display = (backfillRunning || hasSaved) ? 'inline-block' : 'none';
    }
    if (backfillRunning) return;
    if (hasSaved) {
      const suffix = saved.sidebarDone ? '' : '+';
      btn.textContent = `▶ Resume (${saved.queue.length}${suffix})`;
      btn.style.color = '#fcd34d';
      btn.style.borderColor = '#78350f';
    } else {
      btn.textContent = '🔄 Backfill';
      btn.style.color = '#93c5fd';
      btn.style.borderColor = '#283040';
    }
  }

  function cancelBackfill() {
    backfillCancelled = true;
    backfillRunning = false;
    clearBackfillState();
    const btn = document.getElementById('ctx-backfill-btn');
    const cancelBtn = document.getElementById('ctx-backfill-cancel-btn');
    if (cancelBtn) cancelBtn.style.display = 'none';
    if (btn) {
      btn.textContent = '🔄 Backfill';
      btn.style.color = '#93c5fd';
      btn.style.borderColor = '#283040';
    }
    setStatus('synced', 'Backfill cancelled');
  }

  async function toggleBackfill() {
    const btn = document.getElementById('ctx-backfill-btn');
    if (backfillRunning) {
      backfillRunning = false;
      if (btn) btn.textContent = 'Pausing...';
      return;
    }

    backfillCancelled = false;
    backfillRunning = true;
    refreshBackfillButtonLabel(btn);
    if (btn) {
      btn.textContent = '⏸ Pause...';
      btn.style.color = '#fca5a5';
      btn.style.borderColor = '#7f1d1d';
    }
    setStatus('syncing', 'Scanning sidebar...');

    const saved = loadBackfillState();
    const collectedMap = new Map();
    const queuedOrDone = new Set(saved && Array.isArray(saved.queuedOrDone) ? saved.queuedOrDone : []);
    let queue = [];
    let syncedCount = saved ? (saved.syncedCount || 0) : 0;
    let processedCount = saved ? (saved.processedCount || 0) : 0;
    let scanSteps = saved ? (saved.scanSteps || 0) : 0;
    let emptyRetries = 0;
    let sidebarDone = saved ? !!saved.sidebarDone : false;

    const persistState = () => {
      saveBackfillState({
        queue: queue.map(({ convoId, chatId, url }) => ({ convoId, chatId, url })),
        queuedOrDone: Array.from(queuedOrDone),
        syncedCount,
        processedCount,
        scanSteps,
        sidebarDone
      });
    };

    try {
      const recResp = await sendMsgAsync({ action: 'GET_RECORDED_IDS' });
      if (!recResp.success) {
        setStatus('error', 'Server offline');
        return;
      }
      const recordedSet = new Set(recResp.ids || []);
      const recordedTitleSet = new Set(recResp.titles || []);

      const isAlreadySynced = (it) => {
        if (!it) return true;
        // Skip strictly by chatId / convoId so different chats with similar/generic
        // titles (e.g. scheduled task chats) are never falsely skipped.
        if (it.chatId && recordedSet.has(it.chatId)) return true;
        if (it.convoId && recordedSet.has(it.convoId)) return true;
        return false;
      };

      if (saved && Array.isArray(saved.queue)) {
        queue = saved.queue.filter(it => !isAlreadySynced(it));
      }

      function enqueueNewMissing() {
        let addedToQueue = 0;
        for (const it of collectedMap.values()) {
          if (!isAlreadySynced(it) && !queuedOrDone.has(it.convoId)) {
            queuedOrDone.add(it.convoId);
            queue.push(it);
            addedToQueue++;
          }
        }
        return addedToQueue;
      }

      collectSidebarChatsIntoMap(collectedMap);
      enqueueNewMissing();

      while (backfillRunning) {
        if (queue.length > 0) {
          const it = queue.shift();
          if (isAlreadySynced(it)) {
            continue;
          }
          processedCount++;
          const totalKnown = processedCount + queue.length;
          const suffix = sidebarDone ? '' : '+';
          if (btn) btn.textContent = `⏸ Pause (${processedCount}/${totalKnown}${suffix})`;
          setStatus('syncing', `Backfill ${processedCount}/${totalKnown}${suffix}`);

          const cen = await sendMsgAsync({ action: 'CHECK_CENSORED', url: it.url, chat_id: it.chatId });
          if (cen && cen.censored) {
            persistState();
            continue;
          }

          const safeConvoSel = `a[href*="${typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(it.convoId) : String(it.convoId).replace(/"/g, '\\"')}"]`;
          let linkEl = (it.el && document.contains(it.el)) ? it.el : document.querySelector(safeConvoSel);
          if (!linkEl) {
            const scrollers = document.querySelectorAll('infinite-scroller, .conversations-container, side-nav-content, mat-sidenav');
            for (const s of scrollers) s.scrollTop = 0;
            await sleepMs(400);
            linkEl = document.querySelector(safeConvoSel);
          }
          if (linkEl) {
            linkEl.scrollIntoView({ block: 'center' });
            linkEl.click();
          } else {
            persistState();
            continue;
          }

          let navigated = false;
          for (let w = 0; w < 20 && backfillRunning; w++) {
            await sleepMs(450);
            const hasMsgs = document.querySelectorAll('user-query, model-response, [data-test-id="user-query"], [data-test-id="model-response"], [data-testid="vega-user-bubble"], [data-testid="vega-assistant-turn-stack"], message-content, [data-testid="transcript-row"], [data-chatgpt-search-unit-key]').length > 0;
            if (window.location.href.includes(it.convoId) && hasMsgs) {
              navigated = true;
              break;
            }
          }
          if (!backfillRunning) {
            queue.unshift(it);
            processedCount--;
            break;
          }
          if (!navigated && !window.location.href.includes(it.convoId)) {
            persistState();
            continue;
          }

          await sleepMs(600);
          await scrollChatToBeginning();
          if (!backfillRunning) {
            queue.unshift(it);
            processedCount--;
            break;
          }

          lastSentHash = '';
          lastDomFingerprint = '';
          const chat = extractChat();
          if (chat && chat.messages && chat.messages.length > 0 && window.location.href.includes(it.convoId)) {
            const resp = await sendMsgAsync({ action: 'SYNC_CHAT', payload: { ...chat, is_manual: false } });
            if (resp && resp.success) {
              syncedCount++;
              const savedCid = resp.chat_id || resp.data?.chat_id || chat.id;
              if (savedCid) {
                setStatus('syncing', 'Saving AI images...');
                const hRes = await harvestVisibleChatImages(savedCid, { maxPerPass: 60 });
                if (hRes && hRes.saved > 0) {
                  setStatus('synced', `Backfilled ${syncedCount} (+${hRes.saved} img)`);
                }
              }
              recordedSet.add(it.chatId);
              lastDomFingerprint = getDomFingerprint();
            }
          }
          persistState();
          await sleepMs(350);
        } else if (!sidebarDone) {
          scanSteps++;
          setStatus('syncing', `Scanning (${collectedMap.size} found)...`);
          const { moved, added } = await scrollSidebarStep(collectedMap);
          enqueueNewMissing();
          if (!moved && added === 0) {
            emptyRetries++;
            if (emptyRetries >= 4 || scanSteps >= 80) sidebarDone = true;
          } else {
            emptyRetries = 0;
            if (scanSteps >= 80) sidebarDone = true;
          }
          persistState();
        } else {
          break;
        }
      }

      if (backfillCancelled) {
        clearBackfillState();
        setStatus('synced', 'Backfill cancelled');
      } else if (backfillRunning && queue.length === 0 && sidebarDone) {
        clearBackfillState();
        setStatus('synced', processedCount === 0 ? `All ${collectedMap.size} synced ✓` : `Backfilled ${syncedCount}/${processedCount}`);
      } else {
        persistState();
        setStatus('synced', `Paused (${syncedCount} synced, ${queue.length}${sidebarDone ? '' : '+'} queued)`);
      }
    } catch (err) {
      console.error('[Chat Context] Backfill error:', err);
      if (!backfillCancelled) persistState();
      setStatus('error', 'Backfill error');
    } finally {
      backfillRunning = false;
      refreshBackfillButtonLabel(btn);
    }
  }

  function findLockedPreviewToggles() {
    const pairs = [];
    document.querySelectorAll('inline-preview, immersive-entry-chip, immersive-panel').forEach(panel => {
      const wp = panel.querySelector('web-preview');
      if (!wp) return;
      let readable = false;
      const ifr = wp.querySelector('iframe');
      if (ifr) {
        if (ifr.getAttribute('srcdoc')) readable = true;
        else {
          try { if (ifr.contentDocument && ifr.contentDocument.documentElement) readable = true; } catch (e) {}
        }
      }
      if (readable) return;
      const codeBtn = panel.querySelector('mat-button-toggle[value="code"] button');
      const prevBtn = panel.querySelector('mat-button-toggle[value="preview"].mat-button-toggle-checked button');
      if (codeBtn && prevBtn) pairs.push({ codeBtn, prevBtn });
    });
    return pairs;
  }

  let _nlmRpcCache = { nbId: '', ts: 0, data: null };

  async function enrichNotebookLMWithRpc(chat, isManual) {
    if (!chat || chat.source !== 'notebooklm') return chat;
    const m = window.location.pathname.match(/\/notebook\/([a-zA-Z0-9_-]+)/);
    const nbId = m ? m[1] : (chat.id ? chat.id.replace(/^notebooklm-/, '') : '');
    if (!nbId) return chat;

    let rpcData = null;
    const now = Date.now();
    if (!isManual && _nlmRpcCache.nbId === nbId && _nlmRpcCache.data && (now - _nlmRpcCache.ts) < 20000) {
      rpcData = _nlmRpcCache.data;
    } else {
      try {
        rpcData = await fetchNotebookLMDataViaRpc(nbId);
        if (rpcData) _nlmRpcCache = { nbId, ts: now, data: rpcData };
      } catch (e) {
        console.warn('[Chat Context] NotebookLM RPC enrich fallback to DOM:', e);
      }
    }
    if (!rpcData) return chat;

    const srcMap = new Map();
    for (const s of [...(rpcData.sources || []), ...(chat.notebook_sources || [])]) {
      if (!s || !s.title) continue;
      const k = s.title.toLowerCase();
      const prev = srcMap.get(k);
      srcMap.set(k, prev ? { ...prev, ...s, source_type: prev.source_type || s.source_type, url: prev.url || s.url } : { ...s });
    }
    const stMap = new Map();
    for (const st of [...(rpcData.studio || []), ...(chat.notebook_studio || [])]) {
      if (!st || !st.title) continue;
      const k = `${st.title.toLowerCase()}::${(st.media_type || '').toLowerCase()}`;
      const prev = stMap.get(k);
      stMap.set(k, prev ? {
        ...prev, ...st,
        duration: prev.duration || st.duration || '',
        source_count: Math.max(prev.source_count || 0, st.source_count || 0),
        media_url: prev.media_url || st.media_url || '',
        transcript: (prev.transcript && prev.transcript.length >= (st.transcript || '').length) ? prev.transcript : (st.transcript || ''),
        sources_used: (prev.sources_used && prev.sources_used.length) ? prev.sources_used : (st.sources_used || []),
      } : { ...st });
    }
    chat.notebook_sources = Array.from(srcMap.values());
    chat.notebook_studio = Array.from(stMap.values());

    if (!chat.messages || !chat.messages.length) {
      chat.messages = [{ role: 'assistant', text: `NotebookLM snapshot: ${chat.notebook_sources.length} sources, ${chat.notebook_studio.length} studio items.` }];
    } else if (chat.messages.length === 1 && /^NotebookLM snapshot:|^Notebook Overview \(/.test(chat.messages[0].text || '')) {
      chat.messages[0].text = chat.messages[0].text
        .replace(/\(\d+ sources, \d+ studio items\)/, `(${chat.notebook_sources.length} sources, ${chat.notebook_studio.length} studio items)`)
        .replace(/^NotebookLM snapshot: \d+ sources, \d+ studio items\./, `NotebookLM snapshot: ${chat.notebook_sources.length} sources, ${chat.notebook_studio.length} studio items.`);
    }
    return chat;
  }

  async function performSync(isManual = false, _skipPreviewFlip = false) {
    if (backfillRunning && !isManual) return;
    if (censorCheckPending && !isManual) return;
    if (isChatCensored) {
      if (isManual) setStatus('error', '⛔ Censored');
      return;
    }

    if (!isManual) {
      const fp = getDomFingerprint();
      if (fp && fp === lastDomFingerprint) return;
    } else if (!_skipPreviewFlip) {
      const toggles = findLockedPreviewToggles();
      if (toggles.length > 0) {
        setStatus('syncing', 'Reading HTML canvas...');
        toggles.forEach(t => t.codeBtn.click());
        setTimeout(() => {
          performSync(true, true);
          setTimeout(() => toggles.forEach(t => t.prevBtn.click()), 120);
        }, 350);
        return;
      }
    }

    if (!isManual && !ccSettings.autosync) return;

    let chat;
    try {
      chat = extractChat();
    } catch (err) {
      console.error('[Chat Context] extractChat failed:', err);
      if (isManual) setStatus('error', 'Extract error');
      return;
    }

    if (chat && chat.source === 'notebooklm') {
      if (isManual) setStatus('syncing', 'Scanning sources & media...');
      chat = await enrichNotebookLMWithRpc(chat, isManual);
    }

    if (!chat || !chat.messages || chat.messages.length === 0) {
      if (isManual) setStatus('error', 'No chat open');
      return;
    }

    const firstMsg = chat.messages[0];
    if (!isManual && window.location.hostname.includes('claude.ai') && !/^\/chat\/[A-Za-z0-9_-]+/.test(window.location.pathname)) return;
    const firstMsgSnippet = firstMsg ? (firstMsg.text || '').slice(0, 40) : '';
    const lastMsg = chat.messages[chat.messages.length - 1];
    const lastMsgSnippet = lastMsg ? (lastMsg.text || '').slice(-40) : '';
    if (window.location.hostname.includes('gemini.google.com')) {
      requestGeminiMonacoAndReplay();
    }
    if (window.location.hostname.includes('claude.ai')) {
      Promise.resolve(refreshArtifactFrames()).catch(() => {});
      if (_cachedArtifactFrames.length) {
        chat.canvases = chat.canvases || [];
        for (const fa of _cachedArtifactFrames) {
          if (fa && fa.content && fa.content.length >= MIN_CANVAS_CHARS) {
            const dup = chat.canvases.find((c) => c.title === fa.title && c.content.length === fa.content.length);
            if (!dup) chat.canvases.push(fa);
          }
        }
      }
    }
    if (Array.isArray(chat.canvases) && chat.canvases.length && window.__chatContextCanvasBridge?.shouldIgnoreCapture) {
      const keptCanvases = [];
      for (const cv of chat.canvases) {
        try {
          if (cv && cv.content && await window.__chatContextCanvasBridge.shouldIgnoreCapture(cv.content)) {
            continue;
          }
        } catch (_) {}
        keptCanvases.push(cv);
      }
      chat.canvases = keptCanvases;
    }
    const canvasHash = (chat.canvases || []).map(c => c.title + ':' + c.content.length).join('|');
    const nlmHash = chat.source === 'notebooklm'
      ? `:${(chat.notebook_sources || []).length}:${(chat.notebook_studio || []).length}:${(chat.notebook_sources || []).slice(0, 5).map(s => s.title).join(',')}`
      : '';
    const filesHash = (chat.served_files || []).map(f => f.filename).join('|');
    const currentHash = chat.url + ':' + chat.messages.length + ':' + firstMsgSnippet + ':' + lastMsgSnippet + ':' + canvasHash + nlmHash + ':' + filesHash;
    if (!isManual && currentHash === lastSentHash) {
      if (chat && chat.id) {
        const nowTs = Date.now();
        if (nowTs - __ccLastPassiveHarvestTs > 6000) {
          __ccLastPassiveHarvestTs = nowTs;
          harvestVisibleChatImages(chat.id, { maxPerPass: 50, onProgress: (p) => setStatus('syncing', `Saving ${p.saved}/${p.total} AI img...`) })
            .then((hRes) => {
              if (hRes && hRes.saved > 0) setStatus('synced', `+${hRes.saved} AI img saved`);
            })
            .catch(() => {});
        }
      }
      return;
    }

    setStatus('syncing', 'Syncing...');

    const payloadWithFlags = { ...chat, is_manual: isManual };
    sendMsgAsync({ action: 'SYNC_CHAT', payload: payloadWithFlags }).then((response) => {
      if (!response || !response.success) {
        const errMsg = response?.error || 'Server error';
        if (errMsg.includes('context invalidated') || errMsg.includes('Extension context')) {
          setStatus('error', 'Reload tab');
          cleanup();
        } else if (errMsg.includes('Failed to fetch') || errMsg.includes('NetworkError')) {
          setStatus('error', 'Server offline');
        } else if (errMsg.includes('500')) {
          setStatus('error', 'Server error (500)');
        } else {
          setStatus('error', 'Sync error');
        }
        console.warn('[Chat Context Sync]', errMsg);
      } else {
        lastSentHash = currentHash;
        lastDomFingerprint = getDomFingerprint();
        const savedChatId = response.chat_id || response.data?.chat_id || chat.id;
        const baseMsg = chat.source === 'notebooklm'
          ? `Synced (${(chat.notebook_sources || []).length} src, ${(chat.notebook_studio || []).length} studio)`
          : `Synced (${chat.messages.length}${chat.canvases && chat.canvases.length ? `, ${chat.canvases.length} 🎨` : ''})`;
        if (savedChatId) {
          setStatus('syncing', `${baseMsg} · AI img...`);
          harvestVisibleChatImages(savedChatId, {
            maxPerPass: 50,
            manual: isManual,
            onProgress: (p) => setStatus('syncing', `${baseMsg} · img ${p.saved}/${p.total}`),
          }).then((hRes) => {
            if (hRes && (hRes.saved > 0 || hRes.failed > 0)) {
              const parts = [];
              if (hRes.saved > 0) parts.push(`+${hRes.saved} AI img`);
              if (hRes.failed > 0) parts.push(`${hRes.failed} img fail`);
              setStatus(hRes.failed > 0 && hRes.saved === 0 ? 'error' : 'synced', `${baseMsg} · ${parts.join(', ')}`);
            } else if (isManual && hRes && hRes.totalSavedForChat > 0) {
              setStatus('synced', `${baseMsg} · ${hRes.totalSavedForChat} AI img saved`);
            } else {
              setStatus('synced', baseMsg);
            }
            if (hRes && (hRes.pending || hRes.remaining > 0)) {
              setTimeout(() => {
                harvestVisibleChatImages(savedChatId, { maxPerPass: 50 }).catch(() => {});
              }, 2500);
            }
          }).catch(() => {
            setStatus('synced', baseMsg);
          });
        } else {
          setStatus('synced', baseMsg);
        }
      }
    });
  }

  // Gemini @-mentions broken custom-MCP icon fix:
  // Gemini renders <img class="at-mentions-v2-item-icon" src=""> for custom MCP connectors.
  // Replace that empty-src broken icon for Chat Context with the inline SVG from ui/icon.svg
  // using DOM SVG APIs (no innerHTML / Trusted Types safe) while keeping Angular's <img> intact.
  let _ccGeminiMentionIconSeq = 0;
  function createChatContextInlineSvg(refImg) {
    const NS = 'http://www.w3.org/2000/svg';
    const gradId = `cc_gemini_icon_bg_${++_ccGeminiMentionIconSeq}`;
    const mk = (tag, attrs) => {
      const node = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
      return node;
    };
    const svg = mk('svg', {
      xmlns: NS,
      viewBox: '0 0 128 128',
      width: '20',
      height: '20',
      fill: 'none',
      'aria-hidden': 'true',
      focusable: 'false',
      'data-cc-gemini-mention-icon': '1',
      class: 'at-mentions-v2-item-icon',
    });
    if (refImg && refImg.attributes) {
      for (let i = 0; i < refImg.attributes.length; i++) {
        const attrName = refImg.attributes[i].name;
        if (attrName.startsWith('_ngcontent-')) {
          svg.setAttribute(attrName, '');
        }
      }
    }
    const cs = refImg && window.getComputedStyle ? window.getComputedStyle(refImg) : null;
    const cw = cs ? parseFloat(cs.width) : 0;
    const ch = cs ? parseFloat(cs.height) : 0;
    const sizePx = (cw >= 14 && cw <= 36 && Math.abs(cw - ch) <= 2) ? `${Math.round(cw)}px` : '20px';
    svg.style.width = sizePx;
    svg.style.height = sizePx;
    svg.style.minWidth = sizePx;
    svg.style.flexShrink = '0';
    svg.style.display = 'inline-block';
    svg.style.verticalAlign = 'middle';
    if (cs && cs.marginRight && parseFloat(cs.marginRight) > 0) {
      svg.style.marginRight = cs.marginRight;
    }

    const defs = mk('defs', {});
    const lg = mk('linearGradient', {
      id: gradId,
      x1: '12',
      y1: '8',
      x2: '116',
      y2: '122',
      gradientUnits: 'userSpaceOnUse',
    });
    lg.appendChild(mk('stop', { offset: '0%', 'stop-color': '#132038' }));
    lg.appendChild(mk('stop', { offset: '100%', 'stop-color': '#0b1220' }));
    defs.appendChild(lg);
    svg.appendChild(defs);

    svg.appendChild(mk('rect', { x: '4', y: '4', width: '120', height: '120', rx: '28', fill: `url(#${gradId})`, stroke: '#243552', 'stroke-width': '3' }));
    svg.appendChild(mk('path', { d: 'M61 20 C42 20 29 31 28 47 C19 52 17 66 24 77 C21 89 31 101 46 102 C52 107 58 108 61 105 Z', fill: '#0ea5e9' }));
    svg.appendChild(mk('rect', { x: '35', y: '45', width: '18', height: '8.5', rx: '4.25', fill: '#e0f2fe' }));
    svg.appendChild(mk('rect', { x: '30', y: '65', width: '23', height: '8.5', rx: '4.25', fill: '#e0f2fe' }));
    svg.appendChild(mk('path', { d: 'M67 20 L94 20 C106 20 114 28 114 40 L114 82 C114 89 110 95 104 99 L110 114 L89 102 L67 102 Z', fill: '#e0f2fe' }));
    svg.appendChild(mk('circle', { cx: '81', cy: '49', r: '5.5', fill: '#0b1220' }));
    svg.appendChild(mk('circle', { cx: '100', cy: '49', r: '5.5', fill: '#0b1220' }));
    svg.appendChild(mk('path', { d: 'M78 70 C88 73 97 71 103 64', stroke: '#0b1220', 'stroke-width': '7', 'stroke-linecap': 'round' }));
    return svg;
  }

  function isChatContextMentionButton(btn) {
    if (!btn) return false;
    const label = String(
      btn.getAttribute('aria-label') ||
      btn.querySelector('.at-mentions-v2-item-title')?.textContent ||
      ''
    ).trim().toLowerCase();
    const itemKey = String(btn.getAttribute('data-item-key') || '').toLowerCase();
    return label === 'chat context' || /^chat context\b/.test(label) || itemKey.includes('::chat context');
  }

  function patchGeminiChatContextMentionIcons() {
    if (!window.location.hostname.includes('gemini.google.com')) return;
    const buttons = document.querySelectorAll('button.at-mentions-v2-item');
    if (!buttons.length) return;
    for (let i = 0; i < buttons.length; i++) {
      const btn = buttons[i];
      const img = btn.querySelector('img.at-mentions-v2-item-icon');
      const existingSvg = btn.querySelector('svg[data-cc-gemini-mention-icon="1"]');
      const rawSrc = img ? String(img.getAttribute('src') || '').trim() : '';
      const shouldReplace = Boolean(img && !rawSrc && isChatContextMentionButton(btn));

      if (shouldReplace) {
        if (!existingSvg) {
          const svg = createChatContextInlineSvg(img);
          if (img.parentNode) img.parentNode.insertBefore(svg, img);
        }
        if (img.dataset.ccReplacedBrokenIcon !== '1') {
          img.style.setProperty('display', 'none', 'important');
          img.dataset.ccReplacedBrokenIcon = '1';
        }
      } else {
        if (existingSvg) existingSvg.remove();
        if (img && img.dataset.ccReplacedBrokenIcon === '1') {
          img.style.removeProperty('display');
          delete img.dataset.ccReplacedBrokenIcon;
        }
      }
    }
  }

  function isSelfMentionIconMutation(m) {
    if (!m || m.type !== 'childList') return false;
    const added = m.addedNodes || [];
    const removed = m.removedNodes || [];
    if (added.length === 0 && removed.length === 0) return false;
    for (let j = 0; j < added.length; j++) {
      if (added[j].nodeType !== 1 || !added[j].hasAttribute?.('data-cc-gemini-mention-icon')) return false;
    }
    for (let j = 0; j < removed.length; j++) {
      if (removed[j].nodeType !== 1 || !removed[j].hasAttribute?.('data-cc-gemini-mention-icon')) return false;
    }
    return true;
  }

  // 1. Observe chat DOM updates (children and character text changes)
  const observer = new MutationObserver((mutations) => {
    let hasExternalMutation = false;
    for (let i = 0; i < mutations.length; i++) {
      if (isSelfMentionIconMutation(mutations[i])) continue;
      const target = mutations[i].target;
      if (!target) continue;
      const el = target.nodeType === 1 ? target : target.parentElement;
      if (!el || (el.id !== 'chat-context-widget' && !el.closest?.('#chat-context-widget') && el.id !== 'chat-context-drawer' && !el.closest?.('#chat-context-drawer'))) {
        hasExternalMutation = true;
        break;
      }
    }
    if (!hasExternalMutation) return;

    patchGeminiChatContextMentionIcons();
    if (!document.getElementById('chat-context-widget')) createUI();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      performSync(false);
    }, 1500);
  });

  function getNormalizedCurrentUrl() {
    const raw = window.location.href;
    if (raw.includes('gemini.google.com')) return normalizeGeminiUrl(raw);
    if (raw.includes('claude.ai')) {
      const m = raw.match(/\/chat\/([a-zA-Z0-9_-]+)/);
      return m ? `https://claude.ai/chat/${m[1]}` : raw.split('?')[0].split('#')[0];
    }
    if (raw.includes('chatgpt.com') || raw.includes('chat.openai.com')) {
      const m = raw.match(/\/(?:c|share)\/([a-zA-Z0-9_-]+)/);
      return m ? `https://chatgpt.com/c/${m[1]}` : raw.split('?')[0].split('#')[0];
    }
    if (raw.includes('notebooklm.google.com') || raw.includes('notebook.google.com')) {
      const m = raw.match(/\/notebook\/([a-zA-Z0-9_-]+)/);
      return m ? `https://notebooklm.google.com/notebook/${m[1]}` : raw.split('?')[0].split('#')[0];
    }
    return raw.split('?')[0].split('#')[0];
  }

  function hasActiveChatId(normUrl) {
    const u = String(normUrl || '').trim();
    if (!u) return false;
    const rejectSlug = /^(?:new|home|settings|plugins|recents|projects|explore|gpts|apps|auth|login|account|billing|upgrade)$/i;
    if (u.includes('claude.ai')) {
      const m = u.match(/\/chat\/([a-zA-Z0-9_-]{6,})(?:[/?#]|$)/);
      return !!(m && !rejectSlug.test(m[1]));
    }
    if (u.includes('chatgpt.com') || u.includes('chat.openai.com')) {
      const m = u.match(/\/(?:c|share)\/([a-zA-Z0-9_-]{6,})(?:[/?#]|$)/);
      return !!(m && !rejectSlug.test(m[1]));
    }
    if (u.includes('gemini.google.com')) {
      const m = u.match(/\/(?:app|share|task|tasks|prompt|gem\/[^/]+)\/([a-zA-Z0-9_-]{6,})(?:[/?#]|$)/);
      return !!(m && !rejectSlug.test(m[1]));
    }
    if (u.includes('notebooklm.google.com') || u.includes('notebook.google.com')) {
      const m = u.match(/\/notebook\/([a-zA-Z0-9_-]{6,})(?:[/?#]|$)/);
      return !!(m && !rejectSlug.test(m[1]));
    }
    return false;
  }

  function getCanonicalChatId(normUrl) {
    if (!normUrl) return '';
    if (normUrl.includes('gemini.google.com')) {
      const m = normUrl.match(/\/(?:app|share|task|tasks|prompt|gem\/[^/]+)\/([a-zA-Z0-9_-]+)/);
      return m ? 'gemini-' + m[1] : '';
    }
    if (normUrl.includes('claude.ai')) {
      const m = normUrl.match(/\/chat\/([a-zA-Z0-9_-]+)/);
      return m ? 'claude-' + m[1] : '';
    }
    if (normUrl.includes('chatgpt.com') || normUrl.includes('chat.openai.com')) {
      const m = normUrl.match(/\/(?:c|share)\/([a-zA-Z0-9_-]+)/);
      return m ? 'chatgpt-' + m[1] : '';
    }
    if (normUrl.includes('notebooklm.google.com') || normUrl.includes('notebook.google.com')) {
      const m = normUrl.match(/\/notebook\/([a-zA-Z0-9_-]+)/);
      return m ? 'notebooklm-' + m[1] : '';
    }
    return '';
  }

  function updateCensorUI(censored) {
    const censorBtn = document.getElementById('chat-context-censor-btn');
    const syncBtn = document.getElementById('chat-context-sync-btn');
    if (censorBtn && syncBtn) {
      if (censored) {
        censorBtn.style.background = '#450a0a';
        censorBtn.style.borderColor = '#ef4444';
        censorBtn.title = 'Chat is censored (not saved)';
        syncBtn.disabled = true;
        syncBtn.style.opacity = '0.4';
        syncBtn.title = 'Sync disabled: chat is censored';
        setStatus('error', '⛔ Censored');
      } else {
        censorBtn.style.background = '#1e2733';
        censorBtn.style.borderColor = '#3b4252';
        censorBtn.title = 'Censor conversation: remove all saved copies and prevent future saving';
        syncBtn.disabled = false;
        syncBtn.style.opacity = '1';
        syncBtn.title = 'Sync current conversation to local database';
        const statusEl = document.getElementById('chat-context-status');
        if (statusEl && statusEl.textContent === '⛔ Censored') {
          setStatus('idle', 'Context');
        }
      }
    }
  }

  let censorCheckSeq = 0;

  function applyCensorCheck(normUrl, onReady) {
    const seq = ++censorCheckSeq;
    if (!hasActiveChatId(normUrl)) {
      isChatCensored = false;
      censorCheckPending = false;
      updateCensorUI(false);
      if (onReady) onReady();
      return;
    }
    censorCheckPending = true;
    const chatId = getCanonicalChatId(normUrl);
    sendMsgAsync({ action: 'CHECK_CENSORED', url: normUrl, chat_id: chatId }).then((resp) => {
      if (seq !== censorCheckSeq) return;
      censorCheckPending = false;
      isChatCensored = !!resp?.censored;
      updateCensorUI(isChatCensored);
      if (!isChatCensored && onReady) onReady();
    });
  }

  // 2. SPA URL watcher: Navigation API hook + popstate + 1s fallback poll
  let lastUrl = getNormalizedCurrentUrl();
  function handleRouteChange() {
    if (_cleanedUp) return;
    createUI();
    const currentNormUrl = getNormalizedCurrentUrl();
    if (currentNormUrl !== lastUrl) {
      lastUrl = currentNormUrl;
      lastSentHash = '';
      lastDomFingerprint = ''; // Reset hash so the new chat syncs immediately
      isChatCensored = false;
      // Clear per-chat artifact caches so canvases from the previous chat cannot bleed into the new chat
      _geminiNetArtifacts.clear();
      _geminiMonacoModels.clear();
      _cachedArtifactFrames = [];
      if (dbArtifactsByChat.size > 40) dbArtifactsByChat.clear();
      if (__ccHarvestedImgKeys.size > 500) __ccHarvestedImgKeys.clear();
      if (__ccFailedImgRetries.size > 200) __ccFailedImgRetries.clear();
      clearPendingTrapReqs();
      clearTransientTimers();
      clearTimeout(debounceTimer);
      clearTimeout(_geminiSyncTimer);
      applyCensorCheck(currentNormUrl, () => {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => performSync(false), 1200);
      });
    }
  }
  const onNavEvent = () => scheduleTransientTimer(handleRouteChange, 80);
  try {
    window.navigation?.addEventListener('navigate', onNavEvent);
    window.navigation?.addEventListener('navigatesuccess', onNavEvent);
  } catch (e) {}
  window.addEventListener('popstate', onNavEvent);
  const onRuntimeMessage = (msg, _sender, sendResponse) => {
    if (msg && msg.action === 'ROUTE_CHANGED') scheduleTransientTimer(handleRouteChange, 50);
    if (msg && msg.action === 'TOGGLE_DRAWER') { toggleDrawer(); sendResponse({ ok: true }); return false; }
    if (msg && msg.action === 'CAPTURE_DOM_SNAPSHOT') {
      try {
        const sel = String(msg.selector || '').trim();
        let selRoot = null;
        if (sel) {
          try {
            selRoot = document.querySelector(sel);
          } catch (selErr) {
            sendResponse({
              ok: false,
              error: 'invalid_selector',
              detail: String(selErr?.message || selErr),
              url: window.location.href,
              host: window.location.hostname,
              title: document.title || '',
              selector: sel,
            });
            return true;
          }
        }
        const root = selRoot || document.querySelector('main') || document.body;
        const clone = root ? root.cloneNode(true) : null;
        if (clone) {
          clone.querySelectorAll('script, style, svg, path, img, video, canvas, noscript, #chat-context-drawer').forEach(n => n.remove());
        }
        const extracted = (() => { try { return extractChat(); } catch (_) { return null; } })();
        const roles = Array.isArray(extracted?.messages)
          ? extracted.messages.reduce((acc, m) => { acc[m.role] = (acc[m.role] || 0) + 1; return acc; }, {})
          : {};
        sendResponse({
          ok: true,
          url: window.location.href,
          host: window.location.hostname,
          title: document.title || '',
          selector: sel || (document.querySelector('main') ? 'main' : 'body'),
          html: clone ? clone.outerHTML : '',
          learned_rule: window.__chatContextAutoLearner?.getRule?.() || null,
          extracted_preview: {
            source: extracted?.source || null,
            message_count: Array.isArray(extracted?.messages) ? extracted.messages.length : 0,
            roles,
            learned: Boolean(extracted?._learned),
          },
        });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
      return true;
    }
  };
  try {
    chrome.runtime.onMessage?.addListener(onRuntimeMessage);
  } catch (e) {}
  function pingActiveTab() {
    try {
      if (document.visibilityState === 'visible') {
        chrome.runtime?.sendMessage?.({ action: 'ACTIVE_TAB_PING', url: location.href, title: document.title || '' }, () => { void chrome.runtime?.lastError; });
      }
    } catch (e) {}
  }
  const onVisibilityChange = () => {
    if (document.visibilityState === 'visible') {
      pingActiveTab();
      handleRouteChange();
    }
  };
  window.addEventListener('focus', pingActiveTab);
  document.addEventListener('visibilitychange', onVisibilityChange);
  const initialPingTimer = setTimeout(pingActiveTab, 800);
  const routePollMs = window.navigation ? 5000 : 1500;
  let routePollInterval = setInterval(() => {
    if (document.visibilityState === 'visible') handleRouteChange();
  }, routePollMs);

  // 3. Global keyboard shortcut: Ctrl+Shift+K to toggle drawer, Esc to close
  const onKeyDown = (e) => {
    if (e.ctrlKey && e.shiftKey && (e.key === 'k' || e.key === 'K')) {
      e.preventDefault();
      toggleDrawer();
    } else if (e.key === 'Escape' && drawerEl && drawerEl.classList.contains('open')) {
      toggleDrawer(false);
    }
  };
  window.addEventListener('keydown', onKeyDown);

  let _cleanedUp = false;
  function cleanup() {
    if (_cleanedUp) return;
    _cleanedUp = true;
    try { observer.disconnect(); } catch (_) {}
    if (routePollInterval) { clearInterval(routePollInterval); routePollInterval = null; }
    if (_annotationScanInterval) { clearInterval(_annotationScanInterval); _annotationScanInterval = null; }
    if (_organizeStampInterval) { clearInterval(_organizeStampInterval); _organizeStampInterval = null; }
    clearTimeout(debounceTimer);
    clearTimeout(searchDebounceTimer);
    clearTimeout(_geminiSyncTimer);
    clearTimeout(statusResetTimer);
    clearTimeout(initialPingTimer);
    clearTransientTimers();
    clearPendingTrapReqs();
    revokeActiveViewerBlobUrl();
    try {
      window.navigation?.removeEventListener('navigate', onNavEvent);
      window.navigation?.removeEventListener('navigatesuccess', onNavEvent);
    } catch (_) {}
    window.removeEventListener('popstate', onNavEvent);
    window.removeEventListener('focus', pingActiveTab);
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('keydown', onKeyDown);
    window.removeEventListener('pagehide', cleanup);
    if (window.__ccActiveSearchPort) {
      try { window.__ccActiveSearchPort.disconnect(); } catch (_) {}
      window.__ccActiveSearchPort = null;
    }
    try { chrome.runtime?.onMessage?.removeListener(onRuntimeMessage); } catch (_) {}
    try { if (typeof onStorageChanged === 'function') chrome.storage?.onChanged?.removeListener(onStorageChanged); } catch (_) {}
    if (typeof window.__ccCleanupGeminiMsg === 'function') {
      try { window.__ccCleanupGeminiMsg(); } catch (_) {}
    }
  }
  window.addEventListener('pagehide', cleanup);

  // 4. Lifecycle initialization
  function init() {
    createUI();
    patchGeminiChatContextMentionIcons();
    if (document.body) {
      observer.observe(document.body, { childList: true, subtree: true, characterData: true });
      applyCensorCheck(getNormalizedCurrentUrl(), () => {
        scheduleTransientTimer(() => performSync(false), 1500);
      });
    }
  }

  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    init();
  } else {
    window.addEventListener('DOMContentLoaded', init, { once: true });
  }

  // Auto-refresh open Side Drawer whenever an AI saves a summary/tag via MCP
  let _ctxLastOrganizeStamp = '';
  let _organizeStampInterval = setInterval(() => {
    try {
      if (document.visibilityState === 'hidden') return;
      if (!drawerEl || !drawerEl.classList.contains('open')) return;
      if (currentTab !== 'canvases' && currentTab !== 'related' && currentTab !== 'search') return;
      safeSendMessage({ action: 'GET_ORGANIZE_STAMP' }, (resp) => {
        if (!resp || !resp.ok || !resp.data) return;
        const latest = String(resp.data.latest_summarized_at || '');
        if (!latest) return;
        if (_ctxLastOrganizeStamp && latest !== _ctxLastOrganizeStamp) {
          _ctxLastOrganizeStamp = latest;
          cachedCanvases = null;
          cachedRelated = null;
          searchResultCache.clear();
          const q = document.getElementById('ctx-search-input')?.value.trim() || '';
          if (currentTab === 'canvases') loadCanvases(q);
          else if (currentTab === 'related') loadRelatedChats(true);
          else if (currentTab === 'search' && q) executeSearch(q);
        } else if (!_ctxLastOrganizeStamp) {
          _ctxLastOrganizeStamp = latest;
        }
      });
    } catch (e) {}
  }, 8000);

// ── Chat Image Harvester (inside IIFE so sendMsgAsync is in scope; original format by default) ──
const __ccHarvestedImgKeys = new Set();
const __ccHarvestingInFlight = new Set();
const __ccFailedImgRetries = new Map();
let _isHarvestingImages = false;
let __ccStorageSettingsCache = { ts: 0, settings: null };
let __ccLastPassiveHarvestTs = 0;

function __ccFastHash(str) {
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (let i = 0; i < str.length; i++) {
    const ch = str.charCodeAt(i);
    h1 ^= ch;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= ch ^ (i & 0xff);
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  return ((h1 >>> 0).toString(16).padStart(8, '0')) + ((h2 >>> 0).toString(16).padStart(8, '0'));
}

async function __ccGetStorageSettings(force = false) {
  const now = Date.now();
  if (!force && __ccStorageSettingsCache.settings && now - __ccStorageSettingsCache.ts < 30000) {
    return __ccStorageSettingsCache.settings;
  }
  try {
    const resp = await sendMsgAsync({ action: 'GET_STORAGE_SETTINGS' });
    if (resp && resp.ok && resp.settings) {
      __ccStorageSettingsCache = { ts: now, settings: resp.settings };
      return resp.settings;
    }
  } catch (err) {
    console.warn('[Chat Context Media] Failed to fetch storage settings:', err?.message || err);
  }
  return { store_user_images: false, store_ai_images: true, max_image_mb: 15 };
}

async function __ccImgToBase64(imgEl, maxMb = 15) {
  const src = imgEl.currentSrc || imgEl.src || '';
  if (!src) return { ok: false, error: 'Empty src' };
  if (src.startsWith('data:image/')) {
    const semi = src.indexOf(';');
    return { ok: true, data_b64: src, mime_type: (semi > 5 ? src.slice(5, semi) : '') || 'image/png' };
  }
  const maxBytes = Math.max(1, Math.min(100, Number(maxMb) || 15)) * 1024 * 1024;
  try {
    const res = await fetch(src, { credentials: 'include' });
    if (res.ok) {
      const blob = await res.blob();
      if (blob.size > maxBytes) {
        return { ok: false, skipped: true, error: `Exceeds max_image_mb (${Math.round(blob.size / 1048576)}MB)` };
      }
      if (blob.size > 0) {
        const dataUrl = await new Promise((resolve, reject) => {
          const fr = new FileReader();
          fr.onloadend = () => resolve(String(fr.result || ''));
          fr.onerror = reject;
          fr.readAsDataURL(blob);
        });
        return { ok: true, data_b64: dataUrl, mime_type: blob.type || 'image/png' };
      }
    } else if (/^https?:\/\//i.test(src)) {
      return { ok: false, retryInBg: true, error: `HTTP ${res.status}` };
    }
  } catch (err) {
    if (/^https?:\/\//i.test(src)) {
      return { ok: false, retryInBg: true, error: String(err?.message || err) };
    }
    // Canvas fallback for same-origin/blob images when fetch fails
    try {
      const w = imgEl.naturalWidth || 0;
      const h = imgEl.naturalHeight || 0;
      if (w > 0 && h > 0) {
        const c = document.createElement('canvas');
        c.width = w;
        c.height = h;
        const ctx2d = c.getContext('2d');
        if (ctx2d) {
          ctx2d.drawImage(imgEl, 0, 0);
          const dataUrl = c.toDataURL('image/png');
          return { ok: true, data_b64: dataUrl, mime_type: 'image/png' };
        }
      }
    } catch (_) {}
    return { ok: false, error: String(err?.message || err) };
  }
  return { ok: false, retryInBg: /^https?:\/\//i.test(src), error: 'Unable to read image bytes' };
}

const __ccChatSavedImgCounts = new Map();

function __ccIsJunkImage(imgEl, src) {
  if (!src || src.startsWith('chrome-extension://')) return true;
  if (imgEl.closest('#chat-context-drawer, #chat-context-widget, bard-avatar, .avatar, [data-testid*="avatar"], header, nav, footer, button, message-actions, saveai-chat-export-btn, [role="banner"], [role="navigation"], [data-testid*="logo"], [class*="brand-logo"], [class*="gemini-sparkle"]')) {
    return true;
  }
  const lowSrc = src.toLowerCase();
  if (
    lowSrc.includes('gstatic.com/lamda/images/gemini_sparkle') ||
    lowSrc.includes('gstatic.com/images/branding/') ||
    lowSrc.includes('googleusercontent.com/a/') ||
    lowSrc.includes('lh3.googleusercontent.com/a-') ||
    lowSrc.includes('/avatar') ||
    lowSrc.includes('favicon') ||
    lowSrc.includes('logo') ||
    lowSrc.endsWith('.svg') ||
    lowSrc.includes('image/svg+xml')
  ) {
    return true;
  }
  const alt = String(imgEl.alt || '').toLowerCase();
  if (/\b(avatar|profile|logo|icon|sparkle|gemini)\b/.test(alt)) return true;
  return false;
}

function __ccClassifyImageRole(imgEl) {
  if (imgEl.closest('[data-message-author-role="user"], user-query, [data-testid*="user-query"], [data-testid*="user-message"], .user-message')) {
    return 'user';
  }
  if (imgEl.closest('[data-message-author-role="assistant"], [data-message-author-role="model"], model-response, .model-response-text, .agent-turn, [data-testid*="assistant"], [data-testid*="response"]')) {
    return 'assistant';
  }
  return 'unknown';
}

async function harvestVisibleChatImages(chatId, opts = {}) {
  const prevTotal = __ccChatSavedImgCounts.get(chatId) || 0;
  const result = { saved: 0, skipped: 0, failed: 0, remaining: 0, pending: false, lastError: '', totalSavedForChat: prevTotal };
  if (!chatId || _isHarvestingImages) return result;
  _isHarvestingImages = true;
  const maxPerPass = Math.max(1, Math.min(120, Number(opts.maxPerPass) || 50));
  const forceRefreshSettings = !!opts.manual;
  try {
    const cfg = await __ccGetStorageSettings(forceRefreshSettings);
    const allowAi = cfg.store_ai_images !== false;
    if (!allowAi) return result;
    const root = document.querySelector('main') || document.body;
    if (!root) return result;
    const imgs = Array.from(root.querySelectorAll('img'));
    const nowTs = Date.now();
    const candidates = [];

    for (const img of imgs) {
      const src = img.currentSrc || img.src || '';
      if (__ccIsJunkImage(img, src)) continue;
      if (!img.complete) {
        result.pending = true;
        continue;
      }
      const w = img.naturalWidth || img.width || 0;
      const h = img.naturalHeight || img.height || 0;
      if (w < 128 || h < 128) continue;

      const role = __ccClassifyImageRole(img);
      if (role !== 'assistant') continue;

      const fullHash = __ccFastHash(src);
      const key = `${chatId}::${fullHash}::${src.length}`;
      if (__ccHarvestedImgKeys.has(key) || __ccHarvestingInFlight.has(key)) continue;
      const retryInfo = __ccFailedImgRetries.get(key);
      if (retryInfo && !opts.manual) {
        if (retryInfo.count >= 3 || nowTs < retryInfo.nextTryTs) continue;
      }
      candidates.push({ img, src, role, key });
    }

    const total = candidates.length;
    let processed = 0;

    for (const { img, src, role, key } of candidates) {
      if (processed >= maxPerPass) {
        result.remaining++;
        continue;
      }
      processed++;
      __ccHarvestingInFlight.add(key);

      try {
        const altText = (img.alt || '').slice(0, 300);
        const safeSourceUrl = src.startsWith('data:') ? '' : src.slice(0, 1000);
        let resp = null;
        const encoded = await __ccImgToBase64(img, cfg.max_image_mb || 15);
        if (encoded && encoded.ok && encoded.data_b64) {
          resp = await sendMsgAsync({
            action: 'UPLOAD_MEDIA',
            payload: {
              chat_id: chatId,
              role,
              source_url: safeSourceUrl,
              mime_type: encoded.mime_type,
              alt_text: altText,
              data_b64: encoded.data_b64,
            },
          });
        } else if (encoded && encoded.retryInBg && /^https?:\/\//i.test(src)) {
          resp = await sendMsgAsync({
            action: 'FETCH_AND_UPLOAD_MEDIA',
            payload: {
              chat_id: chatId,
              role,
              source_url: src,
              alt_text: altText,
              max_image_mb: cfg.max_image_mb || 15,
            },
          });
        } else if (encoded && encoded.skipped) {
          __ccHarvestedImgKeys.add(key);
          result.skipped++;
          continue;
        } else {
          resp = { ok: false, error: encoded?.error || 'Image read failed' };
        }

        if (resp && (resp.ok || resp.skipped)) {
          __ccHarvestedImgKeys.add(key);
          __ccFailedImgRetries.delete(key);
          if (resp.skipped) {
            result.skipped++;
          } else {
            result.saved++;
            const nextTotal = (__ccChatSavedImgCounts.get(chatId) || 0) + 1;
            __ccChatSavedImgCounts.set(chatId, nextTotal);
            result.totalSavedForChat = nextTotal;
            if (typeof opts.onProgress === 'function') {
              try { opts.onProgress({ saved: result.saved, total, totalSavedForChat: nextTotal }); } catch (_) {}
            }
          }
        } else {
          const errText = resp?.error || 'Upload failed';
          const prev = __ccFailedImgRetries.get(key) || { count: 0, nextTryTs: 0 };
          const nextCount = prev.count + 1;
          __ccFailedImgRetries.set(key, { count: nextCount, nextTryTs: Date.now() + 4000 * nextCount });
          result.failed++;
          result.lastError = errText;
          console.warn(`[Chat Context Media] Image harvest failed (${nextCount}/3):`, errText, src.slice(0, 120));
        }
      } finally {
        __ccHarvestingInFlight.delete(key);
      }
    }
  } catch (err) {
    result.failed++;
    result.lastError = String(err?.message || err);
    console.warn('[Chat Context Media] Harvester error:', result.lastError);
  } finally {
    _isHarvestingImages = false;
  }
  return result;
}
window.__ccHarvestVisibleChatImages = harvestVisibleChatImages;

})();
