// ==UserScript==
// @name         Chat Context — Gemini Live Sync
// @namespace    http://127.0.0.1:8767/
// @version      2.3.5
// @description  Live-syncs Gemini conversations and Living Canvases to your local Chat Context server (1:1 parity with content.js).
// @author       Jarrod Hamilton
// @match        https://gemini.google.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_setValue
// @grant        GM_getValue
// @connect      127.0.0.1
// @connect      localhost
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  const VERSION = '2.3.5';
  const CANDIDATE_PORTS = [8767, 8768, 8769, 8770, 8771, 8772, 8765, 8766];
  const PORT_CACHE_KEY = 'chat_context_active_port';
  const MIN_CANVAS_CHARS = 30;
  const DEBOUNCE_MS = 1500;
  const ROUTE_POLL_MS = 1000;
  const PROBE_TIMEOUT_MS = 1500;
  const REQUEST_TIMEOUT_MS = 12000;
  const BASE_URL_CACHE_TTL_MS = 45000;
  const API_TOKEN_KEY = 'chat_context_api_token';
  const BADGE_ID = 'chat-context-badge';

  const TURN_SELECTOR = [
    'user-query',
    'model-response',
    '[data-test-id="user-query"]',
    '[data-test-id="model-response"]',
  ].join(', ');

  const FALLBACK_TURN_SELECTORS = [
    '.conversation-container user-query-content, .conversation-container model-response-text',
    '.query-content, .response-content',
    '[data-message-author-role]',
  ];

  let cachedBaseUrl = null;
  let portDiscoveryPromise = null;
  let lastObservedUrl = window.location.href;
  let lastSyncedFingerprint = '';
  let lastCheckedCensoredKey = '';
  let lastCensoredResult = false;
  let syncTimer = null;
  let isSyncing = false;
  let pendingResync = false;
  let cachedBaseUrlVerifiedAt = 0;
  let observer = null;

  function gmRequest({ method = 'GET', url, data = null, headers = {}, timeout = REQUEST_TIMEOUT_MS }) {
    return new Promise((resolve, reject) => {
      if (typeof GM_xmlhttpRequest !== 'function') {
        reject(new Error('GM_xmlhttpRequest is unavailable'));
        return;
      }
      const reqHeaders = { ...headers };
      try {
        if (!reqHeaders['Authorization'] && typeof GM_getValue === 'function') {
          const tok = GM_getValue(API_TOKEN_KEY, '');
          if (tok && typeof tok === 'string' && tok.trim()) {
            reqHeaders['Authorization'] = `Bearer ${tok.trim()}`;
          }
        }
      } catch {}
      let payload = undefined;
      if (data !== null && data !== undefined) {
        payload = typeof data === 'string' ? data : JSON.stringify(data);
        if (!reqHeaders['Content-Type']) {
          reqHeaders['Content-Type'] = 'application/json';
        }
      }
      try {
        GM_xmlhttpRequest({
          method,
          url,
          data: payload,
          headers: reqHeaders,
          timeout,
          onload(res) {
            resolve({
              status: res.status,
              responseText: res.responseText || '',
              responseHeaders: res.responseHeaders || '',
            });
          },
          onerror(err) {
            const msg = (err && (err.error || err.statusText)) || 'Network error';
            reject(new Error(`GM_xmlhttpRequest error for ${url}: ${msg}`));
          },
          ontimeout() {
            const te = new Error(`Timeout after ${Math.round(timeout / 1000)}s for ${url}`); te.isTimeout = true; reject(te);
          },
        });
      } catch (err) {
        reject(err);
      }
    });
  }

  async function probePort(port) {
    const baseUrl = `http://127.0.0.1:${port}`;
    try {
      const res = await gmRequest({
        method: 'GET',
        url: `${baseUrl}/api/status`,
        timeout: PROBE_TIMEOUT_MS,
      });
      if (res.status >= 200 && res.status < 300) {
        return baseUrl;
      }
    } catch {}
    return null;
  }

  async function discoverBaseUrl(forceRefresh = false) {
    if (!forceRefresh && cachedBaseUrl && (Date.now() - cachedBaseUrlVerifiedAt) < BASE_URL_CACHE_TTL_MS) return cachedBaseUrl;
    if (portDiscoveryPromise) return portDiscoveryPromise;

    portDiscoveryPromise = (async () => {
      let cachedPort = null;
      try {
        if (typeof GM_getValue === 'function') {
          const stored = GM_getValue(PORT_CACHE_KEY, null);
          if (typeof stored === 'number' && CANDIDATE_PORTS.includes(stored)) {
            cachedPort = stored;
          }
        }
      } catch {}

      const orderedPorts = [];
      if (cachedPort !== null && !forceRefresh) orderedPorts.push(cachedPort);
      for (const port of CANDIDATE_PORTS) {
        if (!orderedPorts.includes(port)) orderedPorts.push(port);
      }

      for (const port of orderedPorts) {
        const foundUrl = await probePort(port);
        if (foundUrl) {
          cachedBaseUrl = foundUrl;
          cachedBaseUrlVerifiedAt = Date.now();
          try {
            if (typeof GM_setValue === 'function') GM_setValue(PORT_CACHE_KEY, port);
          } catch {}
          return foundUrl;
        }
      }
      cachedBaseUrl = null;
      return null;
    })();

    try {
      return await portDiscoveryPromise;
    } finally {
      portDiscoveryPromise = null;
    }
  }

  async function apiFetch(path, options = {}) {
    let baseUrl = await discoverBaseUrl(false);
    if (!baseUrl) throw new Error('Chat Context server not found on candidate ports');
    try {
      const res = await gmRequest({ ...options, url: `${baseUrl}${path}` });
      cachedBaseUrlVerifiedAt = Date.now();
      return res;
    } catch (err) {
      cachedBaseUrl = null;
      baseUrl = await discoverBaseUrl(true);
      if (!baseUrl) throw err;
      return gmRequest({ ...options, url: `${baseUrl}${path}` });
    }
  }

  function normalizeGeminiUrl(rawUrl = window.location.href) {
    try {
      const parsed = new URL(rawUrl, 'https://gemini.google.com');
      let pathname = parsed.pathname.replace(/^\/u\/\d+(?=\/|$)/, '') || '/';
      pathname = pathname.replace(/\/+$/, '') || '/';
      return `https://gemini.google.com${pathname}`;
    } catch {
      return 'https://gemini.google.com/';
    }
  }

  function getCanonicalChatId(rawUrl = window.location.href) {
    try {
      const parsed = new URL(rawUrl, 'https://gemini.google.com');
      let pathname = parsed.pathname.replace(/^\/u\/\d+(?=\/|$)/, '') || '/';
      pathname = pathname.replace(/\/+$/, '') || '/';
      let m;
      if ((m = pathname.match(/^\/app\/([^/?#]+)$/))) return `gemini-${m[1]}`;
      if ((m = pathname.match(/^\/share\/([^/?#]+)$/))) return `gemini-share-${m[1]}`;
      if ((m = pathname.match(/^\/gem\/[^/?#]+\/([^/?#]+)$/))) return `gemini-${m[1]}`;
      if ((m = pathname.match(/^\/tasks?\/([^/?#]+)$/))) return `gemini-task-${m[1]}`;
      if ((m = pathname.match(/^\/prompt\/([^/?#]+)$/))) return `gemini-prompt-${m[1]}`;
      return null;
    } catch {
      return null;
    }
  }

  function cleanCloneForMarkdown(root) {
    const clone = root.cloneNode(true);
    const removeSelectors = [
      'button', '[role="button"]', 'mat-icon', '.sr-only', '.visually-hidden',
      '.copy-button', '.tts-button', '.feedback-container', '.response-footer',
      '.code-block-decoration button', 'sources-carousel', '.attachment-preview-remove',
    ];
    for (const sel of removeSelectors) {
      clone.querySelectorAll(sel).forEach((n) => n.remove());
    }
    return clone;
  }

  function extractCodeBlockLanguage(preEl) {
    const codeEl = preEl.querySelector('code');
    if (codeEl) {
      for (const cls of codeEl.classList) {
        if (cls.startsWith('language-')) return cls.slice('language-'.length).trim();
      }
    }
    const wrapper = preEl.closest('code-block, .code-block');
    if (wrapper) {
      const headerSpan = wrapper.querySelector('.code-block-decoration span, .code-header span, [data-test-id="code-language"]');
      if (headerSpan) {
        const lang = headerSpan.textContent.trim().toLowerCase();
        if (lang && lang.length < 32 && !lang.includes(' ')) return lang;
      }
    }
    return '';
  }

  function extractTableMarkdown(tableEl) {
    const rows = Array.from(tableEl.querySelectorAll('tr'));
    if (!rows.length) return '';
    const parsedRows = rows.map((tr) =>
      Array.from(tr.querySelectorAll('th, td')).map((cell) =>
        htmlToMarkdown(cell, { inline: true }).replace(/\|/g, '\\|').replace(/\n+/g, ' ').trim()
      )
    );
    const colCount = Math.max(...parsedRows.map((r) => r.length), 1);
    const normRows = parsedRows.map((r) => {
      const copy = [...r];
      while (copy.length < colCount) copy.push('');
      return copy;
    });
    const header = `| ${normRows[0].join(' | ')} |`;
    const sep = `| ${Array(colCount).fill('---').join(' | ')} |`;
    const body = normRows.slice(1).map((r) => `| ${r.join(' | ')} |`);
    return `\n\n${[header, sep, ...body].join('\n')}\n\n`;
  }

  function htmlToMarkdown(rootNode, opts = {}) {
    if (!rootNode) return '';
    function walk(node, listDepth = 0) {
      if (!node) return '';
      if (node.nodeType === Node.TEXT_NODE) return node.nodeValue.replace(/[ \t\r\n]+/g, ' ');
      if (node.nodeType !== Node.ELEMENT_NODE) return '';
      const tag = node.tagName.toLowerCase();
      if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'svg') return '';
      if (node.hasAttribute('data-math')) {
        const tex = node.getAttribute('data-math').trim();
        if (tex) return node.classList.contains('math-block') ? `\n\n$$\n${tex}\n$$\n\n` : `$${tex}$`;
      }
      if (node.classList.contains('katex')) {
        const ann = node.querySelector('annotation[encoding="application/x-tex"]');
        if (ann && ann.textContent.trim()) {
          const tex = ann.textContent.trim();
          return node.closest('.katex-display') ? `\n\n$$\n${tex}\n$$\n\n` : `$${tex}$`;
        }
      }
      if (tag === 'pre') {
        const codeEl = node.querySelector('code') || node;
        const lang = extractCodeBlockLanguage(node);
        const rawCode = (codeEl.textContent || '').replace(/\n+$/, '');
        const fence = rawCode.includes('```') ? '````' : '```';
        return `\n\n${fence}${lang}\n${rawCode}\n${fence}\n\n`;
      }
      if (tag === 'code' && !node.closest('pre')) {
        const txt = (node.textContent || '').trim();
        if (!txt) return '';
        return txt.includes('`') ? `\`\` ${txt} \`\`` : `\`${txt}\``;
      }
      if (tag === 'table') return extractTableMarkdown(node);
      if (tag === 'br') return '\n';
      if (tag === 'hr') return '\n\n---\n\n';
      const childrenOut = () => Array.from(node.childNodes).map((c) => walk(c, listDepth)).join('');
      if (/^h[1-6]$/.test(tag)) {
        const text = childrenOut().trim();
        return text ? `\n\n${'#'.repeat(Number(tag[1]))} ${text}\n\n` : '';
      }
      if (tag === 'strong' || tag === 'b') { const inner = childrenOut().trim(); return inner ? `**${inner}**` : ''; }
      if (tag === 'em' || tag === 'i') { const inner = childrenOut().trim(); return inner ? `*${inner}*` : ''; }
      if (tag === 'del' || tag === 's') { const inner = childrenOut().trim(); return inner ? `~~${inner}~~` : ''; }
      if (tag === 'a') {
        const href = node.getAttribute('href') || '';
        const text = childrenOut().trim();
        if (!href || href.startsWith('javascript:')) return text;
        return `[${text || href}](${href})`;
      }
      if (tag === 'blockquote') {
        const inner = childrenOut().trim();
        if (!inner) return '';
        return `\n\n${inner.split('\n').map((l) => `> ${l}`).join('\n')}\n\n`;
      }
      if (tag === 'ul' || tag === 'ol') {
        const isOrdered = tag === 'ol';
        const items = Array.from(node.children).filter((c) => c.tagName && c.tagName.toLowerCase() === 'li');
        const lines = items.map((li, idx) => {
          const indent = '  '.repeat(listDepth);
          const prefix = isOrdered ? `${idx + 1}. ` : '- ';
          const body = Array.from(li.childNodes).map((c) => walk(c, listDepth + 1)).join('').replace(/^\n+|\n+$/g, '').replace(/\n{2,}/g, '\n' + indent + '  ');
          return `${indent}${prefix}${body}`;
        });
        return `\n${lines.join('\n')}\n`;
      }
      if (tag === 'p') { const inner = childrenOut().trim(); return inner ? `\n\n${inner}\n\n` : ''; }
      if (tag === 'div' || tag === 'section' || tag === 'article' || tag === 'header' || tag === 'footer') {
        const inner = childrenOut();
        return opts.inline ? inner : `\n${inner}\n`;
      }
      return childrenOut();
    }
    return walk(rootNode, 0).replace(/[ \t]+\n/g, '\n').replace(/\n[ \t]+/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
  }

  function getTurnElements() {
    let nodes = Array.from(document.querySelectorAll(TURN_SELECTOR)).filter(
      (el) => !(el.parentElement && el.parentElement.closest(TURN_SELECTOR))
    );
    if (nodes.length === 0) {
      for (const fallbackSel of FALLBACK_TURN_SELECTORS) {
        const found = Array.from(document.querySelectorAll(fallbackSel));
        if (found.length > 0) { nodes = found; break; }
      }
    }
    return nodes;
  }

  function extractChatTitle() {
    for (const sel of ['.conversation-title', '[data-test-id="conversation-title"]', 'mat-toolbar .title', 'h1.conversation-title']) {
      const el = document.querySelector(sel);
      if (el && el.textContent.trim()) return el.textContent.trim();
    }
    return (document.title || '').replace(/\s*[-–|]\s*Google Gemini\s*$/i, '').trim() || 'Gemini Chat';
  }

  function extractGeminiTurns() {
    const turnEls = getTurnElements();
    const messages = [];
    for (const el of turnEls) {
      const isUser =
        el.matches('user-query, [data-test-id="user-query"], [data-message-author-role="user"], .query-content') ||
        (typeof el.className === 'string' && el.className.includes('user-query'));
      const role = isUser ? 'user' : 'assistant';
      const contentRoot = isUser
        ? el.querySelector('.query-text, .user-query-bubble-with-background, [data-test-id="query-text"], .query-content') || el
        : el.querySelector('message-content, .model-response-text, .markdown, [data-test-id="model-response-text"], .response-content') || el;
      const md = htmlToMarkdown(cleanCloneForMarkdown(contentRoot));
      if (md) messages.push({ role, content: md, idx: messages.length });
    }
    return messages;
  }

  function resolveCanvasTitle(containerEl, content, fallbackIndex) {
    const headerSelectors = [
      '[data-test-id="artifact-title"]', '.artifact-title', '.canvas-title',
      '.immersive-header-title', 'header h1', 'header h2', '[class*="title"]',
    ];
    const searchRoots = [
      containerEl && containerEl.closest('immersive-panel, [class*="immersive"], [class*="canvas"], [class*="artifact"]'),
      containerEl && containerEl.parentElement,
    ].filter(Boolean);
    for (const root of searchRoots) {
      for (const sel of headerSelectors) {
        const hdr = root.querySelector(sel);
        if (hdr && hdr.textContent.trim() && hdr.textContent.trim().length <= 120) return hdr.textContent.trim();
      }
    }
    const htmlTitleMatch = content.match(/<title[^>]*>([^<]+)<\/title>/i);
    if (htmlTitleMatch && htmlTitleMatch[1].trim()) return htmlTitleMatch[1].trim();
    const fmMatch = content.match(/^---\s*\r?\n([\s\S]*?)\r?\n---/);
    if (fmMatch) {
      const titleLine = fmMatch[1].match(/^title:\s*["']?(.+?)["']?\s*$/im);
      if (titleLine && titleLine[1].trim()) return titleLine[1].trim();
    }
    const h1Match = content.match(/^#\s+(.+?)\s*$/m);
    if (h1Match && h1Match[1].trim()) return h1Match[1].trim();
    return `Canvas ${fallbackIndex + 1}`;
  }

  function inferCanvasLanguage(content, fallback = 'markdown') {
    const trimmed = content.trim();
    if (/^<!doctype\s+html|^<html[\s>]/i.test(trimmed)) return 'html';
    if (/^<\?xml|^<svg[\s>]/i.test(trimmed)) return 'svg';
    return fallback;
  }

  function extractCanvases() {
    const rawCanvases = [];
    document.querySelectorAll('iframe[srcdoc]').forEach((iframe) => {
      const srcdoc = (iframe.getAttribute('srcdoc') || '').trim();
      if (srcdoc.length >= MIN_CANVAS_CHARS) {
        rawCanvases.push({ title: resolveCanvasTitle(iframe, srcdoc, rawCanvases.length), content: srcdoc, language: inferCanvasLanguage(srcdoc, 'html') });
      }
    });
    document.querySelectorAll('.cm-content').forEach((cm) => {
      const lines = Array.from(cm.querySelectorAll('.cm-line'));
      const text = (lines.length > 0 ? lines.map((l) => l.textContent || '').join('\n') : cm.innerText || cm.textContent || '').trim();
      if (text.length >= MIN_CANVAS_CHARS) {
        rawCanvases.push({ title: resolveCanvasTitle(cm, text, rawCanvases.length), content: text, language: inferCanvasLanguage(text, 'markdown') });
      }
    });
    const panelSelectors = [
      'immersive-panel pre', 'immersive-panel textarea',
      '[class*="canvas"] pre', '[class*="canvas"] textarea',
      '[class*="artifact"] pre', '[class*="artifact"] textarea',
    ].join(', ');
    document.querySelectorAll(panelSelectors).forEach((el) => {
      if (el.closest(TURN_SELECTOR) || el.closest('.cm-content')) return;
      const text = (el.tagName.toLowerCase() === 'textarea' ? el.value : el.textContent || '').trim();
      if (text.length >= MIN_CANVAS_CHARS) {
        rawCanvases.push({ title: resolveCanvasTitle(el, text, rawCanvases.length), content: text, language: inferCanvasLanguage(text, 'text') });
      }
    });
    document.querySelectorAll('artifact-card, [data-test-id="artifact-card"]').forEach((card) => {
      const titleEl = card.querySelector('[data-test-id="artifact-title"], .artifact-title, h1, h2, h3, .title');
      const bodyEl = card.querySelector('.artifact-content, .card-content, pre, code') || card;
      const text = (bodyEl.textContent || '').trim();
      if (text.length >= MIN_CANVAS_CHARS) {
        const title = (titleEl && titleEl.textContent.trim()) || resolveCanvasTitle(card, text, rawCanvases.length);
        rawCanvases.push({ title, content: text, language: inferCanvasLanguage(text, 'markdown') });
      }
    });

    const seen = new Set();
    const deduped = [];
    for (const cv of rawCanvases) {
      const key = `${cv.title.toLowerCase()}::${cv.content.replace(/\s+/g, ' ').trim()}`;
      if (!seen.has(key)) { seen.add(key); deduped.push(cv); }
    }
    return deduped;
  }

  async function isChatCensored(chatId, canonicalUrl) {
    const cacheKey = `${chatId}::${canonicalUrl}`;
    if (lastCheckedCensoredKey === cacheKey) return lastCensoredResult;
    try {
      const res = await apiFetch(
        `/api/chat/is-censored?chat_id=${encodeURIComponent(chatId)}&url=${encodeURIComponent(canonicalUrl)}`,
        { method: 'GET', timeout: 4000 }
      );
      if (res.status >= 200 && res.status < 300) {
        const data = JSON.parse(res.responseText || '{}');
        const censored = Boolean(data.censored || data.is_censored);
        lastCheckedCensoredKey = cacheKey;
        lastCensoredResult = censored;
        return censored;
      }
    } catch {}
    return false;
  }

  function computeFingerprint(chatId, title, messages, canvases) {
    const first = messages[0]?.content?.slice(0, 80) || '';
    const last = messages[messages.length - 1]?.content?.slice(-80) || '';
    const msgChars = messages.reduce((acc, m) => acc + m.content.length, 0);
    const canvasSig = canvases.map((c) => `${c.title}:${c.content.length}`).join('|');
    return `${chatId}::${title}::${messages.length}::${msgChars}::${first}::${last}::${canvasSig}`;
  }

  function ensureBadge() {
    let badge = document.getElementById(BADGE_ID);
    if (badge) return badge;
    if (!document.body) return null;
    badge = document.createElement('button');
    badge.id = BADGE_ID;
    badge.type = 'button';
    badge.textContent = 'Context';
    badge.title = `Chat Context Gemini Sync v${VERSION} — Click to sync now`;
    Object.assign(badge.style, {
      position: 'fixed', bottom: '16px', right: '16px', zIndex: '99999',
      padding: '6px 12px', borderRadius: '999px', border: '1px solid rgba(255,255,255,0.16)',
      backgroundColor: '#374151', color: '#f9fafb', fontSize: '12px',
      fontFamily: 'system-ui, -apple-system, sans-serif', fontWeight: '600',
      lineHeight: '1.2', cursor: 'pointer', boxShadow: '0 2px 8px rgba(0,0,0,0.28)',
      transition: 'background-color 0.2s ease, opacity 0.2s ease', opacity: '0.92',
    });
    badge.addEventListener('click', () => syncNow(true));
    document.body.appendChild(badge);
    return badge;
  }

  function updateBadge(state, label, tooltip) {
    const badge = ensureBadge();
    if (!badge) return;
    const colors = {
      idle: '#374151',
      syncing: '#2563eb',
      synced: '#059669',
      censored: '#d97706',
      error: '#dc2626',
      offline: '#4b5563',
    };
    badge.style.backgroundColor = colors[state] || '#374151';
    badge.textContent = label || 'Context';
    if (tooltip) badge.title = tooltip;
  }

  async function syncNow(force = false) {
    const canonicalUrl = normalizeGeminiUrl(window.location.href);
    const chatId = getCanonicalChatId(window.location.href);
    if (!chatId) { updateBadge('idle', 'Context'); return; }
    if (isSyncing) { pendingResync = true; return; }

    isSyncing = true;
    try {
      const censored = await isChatCensored(chatId, canonicalUrl);
      if (censored) {
        updateBadge('censored', 'Censored', 'Chat is censored in Chat Context — sync skipped');
        return;
      }

      const title = extractChatTitle();
      const messages = extractGeminiTurns();
      const canvases = extractCanvases();
      if (messages.length === 0 && canvases.length === 0) {
        updateBadge('idle', 'Context');
        return;
      }

      const fp = computeFingerprint(chatId, title, messages, canvases);
      if (!force && fp === lastSyncedFingerprint) {
        updateBadge('synced', `Synced (${messages.length})`, `${messages.length} turns, ${canvases.length} canvases`);
        return;
      }

      updateBadge('syncing', 'Syncing...');
      const res = await apiFetch('/api/ingest/chat', {
        method: 'POST',
        data: {
          id: chatId,
          source: 'gemini',
          url: canonicalUrl,
          title,
          messages,
          canvases,
          is_manual: Boolean(force),
          userscript_version: VERSION,
        },
        timeout: REQUEST_TIMEOUT_MS,
      });

      if (res.status >= 200 && res.status < 300) {
        lastSyncedFingerprint = fp;
        const cvSuffix = canvases.length > 0 ? ` · ${canvases.length}C` : '';
        updateBadge('synced', `Synced (${messages.length}${cvSuffix})`, `Synced ${messages.length} turns and ${canvases.length} canvases to ${cachedBaseUrl}`);
      } else {
        updateBadge('error', `Err ${res.status}`, `Server returned HTTP ${res.status}`);
      }
    } catch (err) {
      if (err && err.isTimeout) {
        updateBadge('error', 'Timeout', err.message || 'Request timed out after 12s');
      } else {
        updateBadge('offline', 'Offline', err && err.message ? err.message : 'Chat Context server offline');
      }
    } finally {
      isSyncing = false;
      if (pendingResync) { pendingResync = false; scheduleSync(DEBOUNCE_MS); }
    }
  }

  function scheduleSync(delay = DEBOUNCE_MS) {
    if (syncTimer) clearTimeout(syncTimer);
    syncTimer = setTimeout(() => { syncTimer = null; syncNow(false); }, delay);
  }

  function onRouteChange(nextUrl) {
    if (nextUrl === lastObservedUrl) return;
    lastObservedUrl = nextUrl;
    lastSyncedFingerprint = '';
    lastCheckedCensoredKey = '';
    lastCensoredResult = false;
    scheduleSync(800);
  }

  if (window.navigation && typeof window.navigation.addEventListener === 'function') {
    window.navigation.addEventListener('navigate', (e) => {
      onRouteChange((e && e.destination && e.destination.url) || window.location.href);
    });
  }
  setInterval(() => {
    if (window.location.href !== lastObservedUrl) onRouteChange(window.location.href);
  }, ROUTE_POLL_MS);

  observer = new MutationObserver((mutations) => {
    for (const m of mutations) {
      const targetEl = m.target && (m.target.nodeType === 1 ? m.target : m.target.parentElement);
      if (targetEl && targetEl.closest && targetEl.closest(`#${BADGE_ID}`)) continue;
      scheduleSync(DEBOUNCE_MS);
      break;
    }
  });
  if (document.body) {
    observer.observe(document.body, { childList: true, subtree: true, characterData: true });
    ensureBadge();
  }
  scheduleSync(1200);
})();
