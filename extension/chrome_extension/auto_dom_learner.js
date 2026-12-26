/**
 * ============================================================================
 * Self-Learning DOM Subtraction Chat Detector — Chat Context
 * ============================================================================
 * Automatically learns user & assistant message selectors on any web AI chat
 * platform by:
 *   1. Capturing a baseline snapshot of static DOM nodes/text on page load.
 *   2. Anchoring user turns to the text submitted via Enter / Send button.
 *   3. Anchoring assistant turns to non-baseline elements whose text grows
 *      incrementally (streaming) after submission without keystrokes.
 *   4. Computing the Lowest Common Ancestor (chat container) and deriving
 *      stable CSS selectors (preferring data-*, role, custom tags, and
 *      non-hashed semantic classes).
 *   5. Persisting learned rules per hostname in chrome.storage.local.
 * ============================================================================
 */
(() => {
  if (window.__chatContextAutoLearner) return;

  const STORAGE_KEY = 'cc_auto_dom_rules_v1';
  const IGNORED_ANCESTOR_SEL = '#chat-context-drawer, nav, aside, header, footer, form, textarea, input, [contenteditable="true"]';
  const STRIP_CHROME_SEL = 'button, [role="button"], nav, aside, svg, script, style, noscript, [aria-hidden="true"]';
  const STABLE_ATTRS = [
    'data-message-author-role',
    'data-turn-role',
    'data-author',
    'data-role',
    'data-testid',
    'data-test-id',
    'data-message-id',
    'data-element',
    'role'
  ];

  // Host metadata for URL ID extraction, source naming, and title cleanup
  const HOST_PROFILES = [
    { match: 'perplexity.ai', source: 'perplexity', label: 'Perplexity', idRe: /\/search\/([a-zA-Z0-9._-]+)/, urlTpl: id => `https://www.perplexity.ai/search/${id}`, titleStrip: /\s*[-–|]\s*Perplexity.*$/i },
    { match: 'grok.com', source: 'grok', label: 'Grok', idRe: /\/(?:chat|c|share)\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://grok.com/chat/${id}`, titleStrip: /\s*[-–|]\s*Grok.*$/i },
    { match: 'chat.deepseek.com', source: 'deepseek', label: 'DeepSeek', idRe: /\/chat\/s\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://chat.deepseek.com/a/chat/s/${id}`, titleStrip: /\s*[-–|]\s*DeepSeek.*$/i },
    { match: 'chat.mistral.ai', source: 'mistral', label: 'Mistral Le Chat', idRe: /\/chat\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://chat.mistral.ai/chat/${id}`, titleStrip: /\s*[-–|]\s*(?:Le Chat|Mistral).*$/i },
    { match: 'aistudio.google.com', source: 'aistudio', label: 'Google AI Studio', idRe: /\/prompts\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://aistudio.google.com/prompts/${id}`, titleStrip: /\s*[-–|]\s*Google AI Studio.*$/i },
    { match: 'copilot.microsoft.com', source: 'copilot', label: 'Microsoft Copilot', idRe: /\/chats\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://copilot.microsoft.com/chats/${id}`, titleStrip: /\s*[-–|]\s*(?:Microsoft\s+)?Copilot.*$/i },
    { match: 'poe.com', source: 'poe', label: 'Poe', idRe: /\/chat\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://poe.com/chat/${id}`, titleStrip: /\s*[-–|]\s*Poe.*$/i },
    { match: 'chat.qwen.ai', source: 'qwen', label: 'Qwen Chat', idRe: /\/c\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://chat.qwen.ai/c/${id}`, titleStrip: /\s*[-–|]\s*Qwen.*$/i },
    { match: 'kimi.moonshot.cn', source: 'kimi', label: 'Kimi', idRe: /\/chat\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://kimi.moonshot.cn/chat/${id}`, titleStrip: /\s*[-–|]\s*Kimi.*$/i },
    { match: 'kimi.com', source: 'kimi', label: 'Kimi', idRe: /\/chat\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://www.kimi.com/chat/${id}`, titleStrip: /\s*[-–|]\s*Kimi.*$/i },
    { match: 'kimi.ai', source: 'kimi', label: 'Kimi', idRe: /\/chat\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://kimi.ai/chat/${id}`, titleStrip: /\s*[-–|]\s*Kimi.*$/i },
    { match: 'meta.ai', source: 'meta-ai', label: 'Meta AI', idRe: /\/(?:prompt|c|chat)\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://www.meta.ai/prompt/${id}`, titleStrip: /\s*[-–|]\s*Meta AI.*$/i },
    { match: 'huggingface.co', source: 'huggingchat', label: 'HuggingChat', idRe: /\/chat\/conversation\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://huggingface.co/chat/conversation/${id}`, titleStrip: /\s*[-–|]\s*HuggingChat.*$/i },
    { match: 'duck.ai', source: 'duck-ai', label: 'Duck.ai', idRe: /\/(?:chat|c)\/([a-zA-Z0-9_-]+)/, urlTpl: id => `https://duck.ai/`, titleStrip: /\s*[-–|]\s*(?:Duck\.ai|DuckDuckGo).*$/i }
  ];

  function getHostProfile(host) {
    const h = String(host || window.location.hostname || '').toLowerCase();
    for (const p of HOST_PROFILES) {
      if (h === p.match || h.endsWith('.' + p.match)) return p;
    }
    const slug = h.replace(/^www\./, '').split('.')[0] || 'web-ai';
    return {
      match: h,
      source: slug,
      label: slug.charAt(0).toUpperCase() + slug.slice(1),
      idRe: /\/(?:chat|c|s|conversation|thread|search|prompts?)\/([a-zA-Z0-9._-]+)/,
      urlTpl: () => window.location.href.split('?')[0].split('#')[0],
      titleStrip: /\s*[-–|]\s*[^-–|]+$/
    };
  }

  function normText(s) {
    return String(s || '').replace(/\s+/g, ' ').trim();
  }

  function isHiddenStyle(style) {
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden' || style.contentVisibility === 'hidden') return true;
    if (style.clip && /^rect\(0(px)?[, ]/.test(style.clip)) return true;
    if (style.clipPath && /inset\(100%/.test(style.clipPath)) return true;
    const w = parseFloat(style.width);
    const h = parseFloat(style.height);
    if (style.overflow === 'hidden' && ((w <= 1 && h <= 1) || h === 0)) return true;
    return false;
  }

  function extractCleanText(el, skipHidden) {
    if (!el || el.nodeType !== 1) return '';
    try {
      const clone = el.cloneNode(true);
      if (skipHidden) {
        // Remove visually hidden descendants (collapsed reasoning drawers,
        // screen-reader-only nodes) via live computed styles. Clone indexes
        // match live indexes because cloneNode(true) is structurally identical.
        const liveDesc = el.querySelectorAll('*');
        const cloneDesc = clone.querySelectorAll('*');
        for (let i = 0; i < liveDesc.length; i++) {
          if (isHiddenStyle(getComputedStyle(liveDesc[i]))) cloneDesc[i].remove();
        }
      }
      clone.querySelectorAll(STRIP_CHROME_SEL).forEach(n => n.remove());
      return String(clone.innerText || clone.textContent || '')
        .replace(/\n{3,}/g, '\n\n')
        .trim();
    } catch (_) {
      return String(el.innerText || el.textContent || '').trim();
    }
  }

  function isSemanticClass(cls) {
    if (!cls || cls.length < 3 || cls.length > 48) return false;
    if (/[:/\[\]!@#%^&*()+={}|\\;"'<>,.?]/.test(cls)) return false; // Tailwind arbitrary/variant
    if (/^(?:css|sc|tw|chakra|Mui|mat|ng)-[a-z0-9]{4,}$/i.test(cls)) return false;
    if (/^_[a-zA-Z0-9]{5,}$/.test(cls)) return false; // CSS module hash
    if (/^[a-z]{1,2}-\d+(\.\d+)?$/.test(cls)) return false; // p-4, m-2, w-full, gap-2
    if (/^(?:flex|grid|block|inline|hidden|relative|absolute|fixed|sticky|overflow|rounded|border|shadow|text|bg|font|leading|tracking|items|justify|self|space|gap|max|min|w|h|p|px|py|pt|pb|pl|pr|m|mx|my|mt|mb|ml|mr|z|opacity|transition|duration|ease|cursor|select|pointer)(?:-|$)/.test(cls)) {
      return false;
    }
    if (/[0-9a-f]{6,}/i.test(cls)) return false; // embedded hex hash
    return true;
  }

  function cssEscapeVal(v) {
    if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
      return CSS.escape(v);
    }
    return String(v).replace(/([ !"#$%&'()*+,./:;<=>?@[\\\]^`{|}~])/g, '\\$1');
  }

  function buildElementSelector(el) {
    if (!el || el.nodeType !== 1) return '';
    const tag = el.tagName.toLowerCase();

    // 1. Prefer stable data-* / role attributes
    for (const attr of STABLE_ATTRS) {
      const val = el.getAttribute(attr);
      if (!val || val.length > 80) continue;
      // Skip per-message unique IDs like UUIDs or long numbers
      if (attr === 'data-message-id' || /[0-9a-f]{8}-[0-9a-f]{4}/i.test(val) || /^\d{6,}$/.test(val)) {
        return `[${attr}]`;
      }
      return `[${attr}="${val.replace(/"/g, '\\"')}"]`;
    }

    // 2. Custom Web Component tag (e.g. ms-chat-turn, cib-message)
    if (tag.includes('-')) return tag;

    // 3. Semantic non-hashed class names
    const classes = Array.from(el.classList || []).filter(isSemanticClass);
    if (classes.length > 0) {
      return `${tag}.${classes.slice(0, 2).map(cssEscapeVal).join('.')}`;
    }

    return tag;
  }

  function findLCA(a, b) {
    if (!a || !b) return null;
    const ancestors = new Set();
    let cur = a;
    while (cur && cur.nodeType === 1) {
      ancestors.add(cur);
      cur = cur.parentElement;
    }
    cur = b;
    while (cur && cur.nodeType === 1) {
      if (ancestors.has(cur)) return cur;
      cur = cur.parentElement;
    }
    return document.body;
  }

  function climbToTurnRoot(el, container) {
    let cur = el;
    while (cur && cur.parentElement && cur.parentElement !== container) {
      // Stop if current element already has a strong role/message attribute
      if (STABLE_ATTRS.some(a => cur.hasAttribute(a))) return cur;
      if (cur.tagName.toLowerCase().includes('-')) return cur;
      cur = cur.parentElement;
    }
    return cur || el;
  }

  class AutoDOMLearner {
    constructor() {
      this.host = window.location.hostname.toLowerCase();
      this.rules = {};
      this.baselineNodes = new WeakSet();
      this.baselineTexts = new Set();
      this.pendingPrompt = null;
      this.lastDraft = { text: '', ts: 0 };
      this.lastKeystrokeTs = 0;
      this.lastUrl = window.location.href;
      this.userCandidate = null;
      this.assistantStats = new Map(); // el -> { len, growthCount, firstTs, lastTs }
      this.observer = null;
      this.learnTimer = null;
      this._dirtyElements = new Set();
      this._dirtyFlushTimer = null;

      this._loadRules();
      this._captureBaseline();
      this._attachListeners();
      this._startObserver();
    }

    _loadRules() {
      try {
        if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
          chrome.storage.local.get([STORAGE_KEY], (res) => {
            if (chrome.runtime && chrome.runtime.lastError) return;
            if (res && res[STORAGE_KEY] && typeof res[STORAGE_KEY] === 'object') {
              this.rules = res[STORAGE_KEY];
            }
          });
        }
      } catch (_) {}
    }

    _saveRule(host, rule) {
      this.rules[host] = rule;
      try {
        if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
          chrome.storage.local.get([STORAGE_KEY], (res) => {
            if (chrome.runtime && chrome.runtime.lastError) return;
            const existing = (res && res[STORAGE_KEY] && typeof res[STORAGE_KEY] === 'object') ? res[STORAGE_KEY] : {};
            const merged = { ...existing, [host]: rule };
            this.rules = merged;
            chrome.storage.local.set({ [STORAGE_KEY]: merged }, () => {
              void (chrome.runtime && chrome.runtime.lastError);
            });
          });
        }
      } catch (_) {}
    }

    getRule(host) {
      return this.rules[String(host || this.host).toLowerCase()] || null;
    }

    resetRule(host) {
      const h = String(host || this.host).toLowerCase();
      delete this.rules[h];
      try {
        if (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) {
          chrome.storage.local.get([STORAGE_KEY], (res) => {
            if (chrome.runtime && chrome.runtime.lastError) return;
            const existing = (res && res[STORAGE_KEY] && typeof res[STORAGE_KEY] === 'object') ? { ...res[STORAGE_KEY] } : {};
            delete existing[h];
            this.rules = existing;
            chrome.storage.local.set({ [STORAGE_KEY]: existing }, () => {
              void (chrome.runtime && chrome.runtime.lastError);
            });
          });
        }
      } catch (_) {}
    }

    _captureBaseline() {
      this.baselineNodes = new WeakSet();
      this.baselineTexts = new Set();
      const root = document.querySelector('main') || document.body;
      if (!root) return;
      try {
        const all = root.querySelectorAll('*');
        for (let i = 0; i < all.length && i < 4000; i++) {
          const el = all[i];
          this.baselineNodes.add(el);
          if (el.children.length === 0) {
            const t = normText(el.textContent);
            if (t.length >= 2 && t.length <= 200) {
              this.baselineTexts.add(t);
            }
          }
        }
      } catch (_) {}
    }

    _readActiveInputText() {
      const active = document.activeElement;
      const candidates = [];
      if (active && (active.tagName === 'TEXTAREA' || active.tagName === 'INPUT' || active.isContentEditable)) {
        candidates.push(active);
      }
      document.querySelectorAll('textarea, [contenteditable="true"], [role="textbox"]').forEach(el => {
        if (!el.closest('#chat-context-drawer')) candidates.push(el);
      });
      for (const el of candidates) {
        const raw = (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') ? el.value : (el.innerText || el.textContent || '');
        const clean = normText(raw);
        if (clean.length >= 2) return clean;
      }
      // Fallback to recently typed draft in case React cleared the input before click/submit
      if (this.lastDraft.text && (Date.now() - this.lastDraft.ts) < 6000) {
        return this.lastDraft.text;
      }
      return '';
    }

    _armPrompt(text) {
      const norm = normText(text);
      if (norm.length < 2) return;
      // Remove prompt text from baselineTexts in case it was captured during navigation
      this.baselineTexts.delete(norm);
      this.pendingPrompt = { text: norm, ts: Date.now() };
      this._lastUserText = norm;
      this.userCandidate = null;
      this.assistantStats.clear();
      if (this.learnTimer) clearTimeout(this.learnTimer);
      // Evaluate candidate pair after streaming settles
      this.learnTimer = setTimeout(() => this._attemptLearn(), 3500);
    }

    _attachListeners() {
      this._draftTimer = null;
      this._onRecordDraft = (e) => {
        if (e.target && e.target.closest && e.target.closest('#chat-context-drawer')) return;
        if (this._draftTimer) clearTimeout(this._draftTimer);
        this._draftTimer = setTimeout(() => {
          const txt = this._readActiveInputText();
          if (txt) this.lastDraft = { text: txt, ts: Date.now() };
        }, 180);
      };
      this._onKeydown = (e) => {
        if (e.target && e.target.closest && e.target.closest('#chat-context-drawer')) return;
        this.lastKeystrokeTs = Date.now();
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          const txt = this._readActiveInputText();
          if (txt) this._armPrompt(txt);
        }
      };
      this._onPointerdown = (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('button, [role="button"]') : null;
        if (!btn || btn.closest('#chat-context-drawer')) return;
        const txt = this._readActiveInputText();
        if (txt) this.lastDraft = { text: txt, ts: Date.now() };
      };
      this._onClick = (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('button, [role="button"]') : null;
        if (!btn || btn.closest('#chat-context-drawer')) return;
        const label = `${btn.getAttribute('aria-label') || ''} ${btn.getAttribute('title') || ''} ${btn.textContent || ''}`.toLowerCase();
        const nearForm = Boolean(btn.closest('form') || (btn.parentElement && btn.parentElement.querySelector('textarea, [contenteditable="true"]')));
        if (btn.type === 'submit' || nearForm || /\b(send|submit|ask|go)\b/i.test(label)) {
          const txt = this._readActiveInputText();
          if (txt) this._armPrompt(txt);
        }
      };
      this._onSubmit = () => {
        const txt = this._readActiveInputText();
        if (txt) this._armPrompt(txt);
      };
      this._onPageHide = () => this.cleanup();

      document.addEventListener('input', this._onRecordDraft, true);
      document.addEventListener('keyup', this._onRecordDraft, true);
      document.addEventListener('keydown', this._onKeydown, true);
      document.addEventListener('pointerdown', this._onPointerdown, true);
      document.addEventListener('click', this._onClick, true);
      document.addEventListener('submit', this._onSubmit, true);
      window.addEventListener('pagehide', this._onPageHide);
    }

    cleanup() {
      if (this.learnTimer) { clearTimeout(this.learnTimer); this.learnTimer = null; }
      if (this._draftTimer) { clearTimeout(this._draftTimer); this._draftTimer = null; }
      if (this._dirtyFlushTimer) { clearTimeout(this._dirtyFlushTimer); this._dirtyFlushTimer = null; }
      if (this.observer) {
        try { this.observer.disconnect(); } catch (_) {}
        this.observer = null;
      }
      if (this._onRecordDraft) {
        document.removeEventListener('input', this._onRecordDraft, true);
        document.removeEventListener('keyup', this._onRecordDraft, true);
      }
      if (this._onKeydown) document.removeEventListener('keydown', this._onKeydown, true);
      if (this._onPointerdown) document.removeEventListener('pointerdown', this._onPointerdown, true);
      if (this._onClick) document.removeEventListener('click', this._onClick, true);
      if (this._onSubmit) document.removeEventListener('submit', this._onSubmit, true);
      if (this._onPageHide) window.removeEventListener('pagehide', this._onPageHide);
    }

    _isEligibleNode(el) {
      if (!el || el.nodeType !== 1) return false;
      if (el.closest(IGNORED_ANCESTOR_SEL)) return false;
      const tag = el.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'SVG' || tag === 'PATH') return false;
      return true;
    }

    _findTightestPromptNode(root, pTxt) {
      if (!root || !this._isEligibleNode(root)) return null;
      const probe = pTxt.slice(0, Math.min(80, pTxt.length));
      const rootTxt = normText(extractCleanText(root));
      if (!rootTxt.includes(probe)) return null;

      // Descend to the tightest child element that still contains the full probe
      let best = root;
      let improved = true;
      let guard = 0;
      while (improved && guard++ < 20) {
        improved = false;
        for (const child of best.children) {
          if (!this._isEligibleNode(child)) continue;
          const cTxt = normText(extractCleanText(child));
          if (cTxt.includes(probe)) {
            best = child;
            improved = true;
            break;
          }
        }
      }
      const bestTxt = normText(extractCleanText(best));
      if (bestTxt.length <= Math.max(pTxt.length * 1.8, pTxt.length + 80)) {
        return best;
      }
      return null;
    }

    _scanForPromptElement(pTxt) {
      const scope = document.querySelector('main') || document.body;
      if (!scope || !pTxt) return null;
      const probe = pTxt.slice(0, Math.min(80, pTxt.length));
      let best = null;
      let bestLen = Infinity;
      const all = scope.querySelectorAll('div, p, span, article, section, li');
      for (let i = 0; i < all.length && i < 3000; i++) {
        const el = all[i];
        if (!this._isEligibleNode(el)) continue;
        const txt = normText(extractCleanText(el));
        if (txt.includes(probe) && txt.length <= Math.max(pTxt.length * 1.8, pTxt.length + 80)) {
          if (txt.length < bestLen || (txt.length === bestLen && best && best.contains(el))) {
            best = el;
            bestLen = txt.length;
          }
        }
      }
      return best;
    }

    _considerElement(el) {
      if (!this.pendingPrompt) return;
      const age = Date.now() - this.pendingPrompt.ts;
      if (age > 25000) {
        this.pendingPrompt = null;
        this.assistantStats.clear();
        return;
      }
      if (!this._isEligibleNode(el)) return;

      const txt = normText(extractCleanText(el));
      if (txt.length < 2) return;

      // 1. Match User Prompt (check BEFORE baselineTexts so SPA navigation never hides it)
      const pTxt = this.pendingPrompt.text;
      const tightUser = this._findTightestPromptNode(el, pTxt);
      if (tightUser) {
        if (!this.userCandidate || this.userCandidate.contains(tightUser)) {
          this.userCandidate = tightUser;
        }
        return;
      }

      if (this.baselineTexts.has(txt)) return;

      // 2. Match Assistant Streaming Response (grows incrementally without keystrokes)
      if (this.userCandidate && (this.userCandidate.contains(el) || el.contains(this.userCandidate))) {
        return;
      }
      if (Date.now() - this.lastKeystrokeTs < 350) return;

      const prev = this.assistantStats.get(el);
      const now = Date.now();
      if (!prev) {
        this.assistantStats.set(el, { len: txt.length, growthCount: 1, firstTs: now, lastTs: now });
      } else if (txt.length > prev.len) {
        prev.len = txt.length;
        prev.growthCount += 1;
        prev.lastTs = now;
        if (this.learnTimer) clearTimeout(this.learnTimer);
        this.learnTimer = setTimeout(() => this._attemptLearn(), 1800);
      }
    }

    _startObserver() {
      if (this.observer) return;
      const target = document.body || document.documentElement;
      if (!target) return;
      const flushDirty = () => {
        this._dirtyFlushTimer = null;
        if (!this.pendingPrompt) {
          this._dirtyElements.clear();
          return;
        }
        const batch = Array.from(this._dirtyElements);
        this._dirtyElements.clear();
        for (const el of batch) {
          this._considerElement(el);
        }
      };
      this.observer = new MutationObserver((mutations) => {
        if (window.location.href !== this.lastUrl) {
          this.lastUrl = window.location.href;
          this.host = window.location.hostname.toLowerCase();
          // Do NOT overwrite baseline while actively learning a just-submitted prompt
          // (e.g. home page -> /chat/<id> navigation right after sending turn 1)
          if (!this.pendingPrompt) {
            this._captureBaseline();
          }
        }
        if (!this.pendingPrompt) return;
        for (const m of mutations) {
          if (m.type === 'characterData' && m.target && m.target.parentElement) {
            this._dirtyElements.add(m.target.parentElement);
          } else if (m.type === 'childList') {
            for (const node of m.addedNodes) {
              if (node.nodeType === 1) {
                this._dirtyElements.add(node);
              } else if (node.nodeType === 3 && node.parentElement) {
                this._dirtyElements.add(node.parentElement);
              }
            }
          }
        }
        if (this._dirtyElements.size > 0 && !this._dirtyFlushTimer) {
          this._dirtyFlushTimer = setTimeout(flushDirty, 150);
        }
      });
      this.observer.observe(target, { childList: true, subtree: true, characterData: true });
    }

    _pickBestAssistant() {
      let bestEl = null;
      let bestScore = -1;
      for (const [el, st] of this.assistantStats.entries()) {
        if (!document.contains(el)) continue;
        if (this.userCandidate && (this.userCandidate.contains(el) || el.contains(this.userCandidate))) continue;
        // Prefer elements that visibly streamed (growthCount >= 2) and have substantial text
        const score = (st.growthCount * 50) + Math.min(st.len, 600);
        if (score > bestScore && st.len >= 8) {
          bestScore = score;
          bestEl = el;
        }
      }
      return bestEl;
    }

    _attemptLearn() {
      if (!this.userCandidate && this.pendingPrompt) {
        this.userCandidate = this._scanForPromptElement(this.pendingPrompt.text);
      }
      const userEl = this.userCandidate;
      const asstEl = this._pickBestAssistant();
      if (!userEl || !asstEl) return null;

      const container = findLCA(userEl, asstEl);
      if (!container || container === document.documentElement) return null;

      const uRoot = climbToTurnRoot(userEl, container);
      const aRoot = climbToTurnRoot(asstEl, container);
      if (uRoot === aRoot) return null;

      const containerSel = container === document.body ? 'body' : (buildElementSelector(container) || 'main');
      let userSel = buildElementSelector(uRoot);
      let assistantSel = buildElementSelector(aRoot);
      let sharedSel = userSel === assistantSel;

      // When both turns derive the same selector (identical turn markup), turns
      // that are every-other-child of a common parent can be differentiated
      // with :nth-child parity selectors instead of a shared selector.
      if (sharedSel && uRoot.parentElement && uRoot.parentElement === aRoot.parentElement) {
        try {
          const parentSel = buildElementSelector(uRoot.parentElement);
          const kids = Array.from(uRoot.parentElement.children);
          const matchIdxs = [];
          kids.forEach((c, i) => { if (c.matches(userSel)) matchIdxs.push(i); });
          const alternates = matchIdxs.length >= 2 && matchIdxs.every((v, i) => i === 0 || v - matchIdxs[i - 1] === 2);
          const uPos = matchIdxs.indexOf(kids.indexOf(uRoot));
          if (alternates && uPos >= 0) {
            const firstParity = matchIdxs[0] % 2 === 0 ? 'odd' : 'even';
            const userParity = uPos % 2 === 0 ? firstParity : (firstParity === 'odd' ? 'even' : 'odd');
            userSel = parentSel + ' > :nth-child(' + userParity + ')';
            assistantSel = parentSel + ' > :nth-child(' + (userParity === 'odd' ? 'even' : 'odd') + ')';
            sharedSel = false;
          }
        } catch (_) {}
      }

      if (!userSel || !assistantSel) return null;

      const rule = {
        host: this.host,
        containerSel,
        userSel,
        assistantSel,
        sharedSel,
        lastUserText: this.pendingPrompt ? this.pendingPrompt.text : '',
        learnedAt: new Date().toISOString(),
        version: 2
      };

      this._saveRule(this.host, rule);
      this.pendingPrompt = null;
      return rule;
    }

    _dedupeTurnEls(els) {
      // Drop elements that contain another matched element: keeps the deepest
      // turn-level matches, preventing merged-blob and duplicate turns.
      return els.filter(el => !els.some(other => other !== el && el.contains(other)));
    }

    _attributeRoles(els) {
      // Role attribution for a shared-selector match list in document order.
      // Anchor on the last submitted user prompt text; fallback to the first
      // plain-text block (user bubbles are plain text, assistant replies
      // render rich markdown DOM). Then enforce turn alternation outward.
      const roles = new Array(els.length).fill(null);
      const rich = el => !!el.querySelector('p, ul, ol, pre, code, table, blockquote, h1, h2, h3, li');
      let anchor = -1;
      const savedRule = this.getRule(this.host) || {};
      const anchorTxt = normText(this._lastUserText || savedRule.lastUserText || '');
      if (anchorTxt) {
        const probe = anchorTxt.slice(0, 80);
        for (let i = 0; i < els.length; i++) {
          if (normText(extractCleanText(els[i], true)).includes(probe)) { anchor = i; break; }
        }
      }
      if (anchor === -1) {
        for (let i = 0; i < els.length; i++) {
          const t = normText(extractCleanText(els[i], true));
          if (t && !rich(els[i])) { anchor = i; break; }
        }
      }
      if (anchor === -1) anchor = 0;
      roles[anchor] = 'user';
      for (let i = anchor - 1; i >= 0; i--) roles[i] = roles[i + 1] === 'user' ? 'assistant' : 'user';
      for (let i = anchor + 1; i < els.length; i++) roles[i] = roles[i - 1] === 'user' ? 'assistant' : 'user';
      return roles;
    }

    _extractWithRule(rule) {
      const scope = (rule.containerSel && document.querySelector(rule.containerSel)) || document.querySelector('main') || document.body;
      if (!scope) return [];

      let els = [];
      let roles = [];
      if (rule.sharedSel) {
        els = this._dedupeTurnEls(
          Array.from(scope.querySelectorAll(rule.userSel)).filter(el => !el.closest(IGNORED_ANCESTOR_SEL))
        );
        roles = this._attributeRoles(els);
      } else {
        const userEls = this._dedupeTurnEls(
          Array.from(scope.querySelectorAll(rule.userSel)).filter(el => !el.closest(IGNORED_ANCESTOR_SEL))
        );
        const asstEls = this._dedupeTurnEls(
          Array.from(scope.querySelectorAll(rule.assistantSel)).filter(el => !el.closest(IGNORED_ANCESTOR_SEL))
        );
        const pairs = [];
        userEls.forEach(el => pairs.push({ el, role: 'user' }));
        asstEls.forEach(el => pairs.push({ el, role: 'assistant' }));
        pairs.sort((a, b) => (a.el.compareDocumentPosition(b.el) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
        els = pairs.map(p => p.el);
        roles = pairs.map(p => p.role);
      }

      const entries = [];
      els.forEach((el, i) => {
        const text = extractCleanText(el, true);
        if (text) entries.push({ role: roles[i], text });
      });
      return entries;
    }

    _extractGenericFallback() {
      const scope = document.querySelector('main') || document.body;
      if (!scope) return [];

      // Tier 1: Explicit author/role attributes used by many React/Tailwind AI UIs
      const roleNodes = scope.querySelectorAll(
        '[data-message-author-role], [data-turn-role], [data-author], [data-role="user"], [data-role="assistant"]'
      );
      if (roleNodes.length > 0) {
        const msgs = [];
        roleNodes.forEach(el => {
          if (el.closest(IGNORED_ANCESTOR_SEL)) return;
          const r = (
            el.getAttribute('data-message-author-role') ||
            el.getAttribute('data-turn-role') ||
            el.getAttribute('data-author') ||
            el.getAttribute('data-role') ||
            ''
          ).toLowerCase();
          const role = (r === 'user' || r === 'human') ? 'user' : 'assistant';
          const text = extractCleanText(el, true);
          if (text) msgs.push({ role, text });
        });
        if (msgs.length > 0) return msgs;
      }

      // Tier 2: Common message-testid / article / markdown containers (subtracting baseline static text)
      const candidates = Array.from(scope.querySelectorAll(
        '[data-testid*="message"], [data-testid*="turn"], article, [class*="message-content"], [class*="chat-message"]'
      )).filter(el => !el.closest(IGNORED_ANCESTOR_SEL));
      const els = this._dedupeTurnEls(candidates).filter(el => {
        const t = normText(extractCleanText(el, true));
        return t.length >= 2 && !this.baselineTexts.has(t);
      });
      if (els.length === 0) return [];
      const roles = this._attributeRoles(els);
      const hintRole = el => {
        const hint = `${el.getAttribute('data-testid') || ''} ${String(el.className || '')}`.toLowerCase();
        const isUser = /\b(user|human|prompt|query|question|self-end|items-end)\b/.test(hint);
        const isAsst = /\b(assistant|bot|model|ai|answer|response|reply|markdown|prose)\b/.test(hint);
        return isUser && !isAsst ? 'user' : (isAsst && !isUser ? 'assistant' : null);
      };
      const msgs = [];
      els.forEach((el, i) => {
        const text = extractCleanText(el, true);
        if (text) msgs.push({ role: hintRole(el) || roles[i], text });
      });
      return msgs;
    }

    extractChat() {
      const host = window.location.hostname.toLowerCase();
      const profile = getHostProfile(host);
      const rawUrl = window.location.href;
      const m = rawUrl.match(profile.idRe);
      const convoId = m ? m[1] : '';
      const url = convoId ? profile.urlTpl(convoId) : rawUrl.split('?')[0].split('#')[0];

      if (host === 'grok.com' || host.endsWith('.grok.com')) {
        const grokItems = [];
        const grokText = (el) => {
          const clone = el.cloneNode(true);
          clone.querySelectorAll('h2[data-no-copy], [data-testid="conversation-trace"], [data-testid="conversation-working"], [data-testid="conversation-tool-calls"], button, svg, script, style').forEach(n => n.remove());
          return (clone.innerText || clone.textContent || '').replace(/\n{3,}/g, '\n\n').trim();
        };
        document.querySelectorAll('[data-testid="user-message"]').forEach(el => {
          if (el.closest('#chat-context-drawer')) return;
          grokItems.push({ el, role: 'user', text: grokText(el.querySelector('[data-bubble-text]') || el) });
        });
        document.querySelectorAll('[data-testid="assistant-message"]').forEach(el => {
          if (el.closest('#chat-context-drawer')) return;
          const prose = Array.from(el.querySelectorAll('[data-testid="conversation-prose"]'));
          const text = (prose.length ? prose.map(grokText).filter(Boolean).join('\n\n') : grokText(el)).trim();
          grokItems.push({ el, role: 'assistant', text });
        });
        grokItems.sort((a, b) => ((a.el.compareDocumentPosition(b.el) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1));
        const grokMsgs = [];
        for (const item of grokItems) {
          if (!item.text) continue;
          const prev = grokMsgs[grokMsgs.length - 1];
          if (prev && prev.text === item.text) continue;
          grokMsgs.push({ role: item.role, text: item.text });
        }
        if (grokMsgs.length > 0) {
          let title = (document.title || '').replace(profile.titleStrip, '').trim();
          if (!title || title.toLowerCase() === 'grok') {
            const firstUser = grokMsgs.find(x => x.role === 'user');
            title = (firstUser ? firstUser.text : grokMsgs[0].text).slice(0, 64).replace(/\n/g, ' ').trim();
          }
          return {
            id: convoId ? `grok-${convoId}` : undefined,
            source: 'grok',
            title: title || 'Grok Chat',
            url,
            messages: grokMsgs,
            _learned: false
          };
        }
      }

      let rule = this.getRule(host);
      // Ignore learned shared selectors too generic to identify turns (e.g. a
      // bare tag); the generic fallback handles those sites better.
      if (rule && rule.sharedSel && (!rule.userSel || /^[a-z][a-z0-9]*$/i.test(rule.userSel))) rule = null;
      let rawMsgs = rule ? this._extractWithRule(rule) : [];
      let usedLearned = Boolean(rule && rawMsgs.length > 0);
      if (rawMsgs.length === 0) {
        rawMsgs = this._extractGenericFallback();
      }

      const cleanMsgs = [];
      for (const item of rawMsgs) {
        const text = String(item?.text || '').replace(/\n{3,}/g, '\n\n').trim();
        if (!text) continue;
        const role = item.role === 'user' ? 'user' : 'assistant';
        const prev = cleanMsgs[cleanMsgs.length - 1];
        if (prev && prev.role === role && prev.text === text) continue;
        cleanMsgs.push({ role, text });
      }
      if (cleanMsgs.length === 0) return null;

      let title = (document.title || '').replace(profile.titleStrip, '').trim();
      if (!title || title.toLowerCase() === profile.label.toLowerCase()) {
        const firstUser = cleanMsgs.find(x => x.role === 'user');
        title = (firstUser ? firstUser.text : cleanMsgs[0].text).slice(0, 64).replace(/\n/g, ' ').trim();
      }

      return {
        id: convoId ? `${profile.source}-${convoId}` : undefined,
        source: profile.source,
        title: title || `${profile.label} Chat`,
        url,
        messages: cleanMsgs,
        canvases: [],
        _learned: usedLearned
      };
    }
  }

  window.__chatContextAutoLearner = new AutoDOMLearner();
})();
