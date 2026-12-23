/**
 * Auto-Scribe Content Script
 * Intercepts text entered into textareas, inputs, and contenteditable editors
 * (Reddit ProseMirror/Shreddit, Facebook Lexical, Twitter/X, forums, etc.)
 * Only persists text exceeding a configurable character threshold (> n chars).
 */

(() => {
  const _h = (window.location.hostname || '').toLowerCase();
  if (
    !_h ||
    _h === '127.0.0.1' || _h === 'localhost' ||
    _h.endsWith('gemini.google.com') || _h.endsWith('chatgpt.com') ||
    _h.endsWith('chat.openai.com') || _h.endsWith('claude.ai') ||
    _h.endsWith('notebooklm.google.com') || _h.endsWith('notebook.google.com') ||
    _h.endsWith('claudeusercontent.com')
  ) {
    return;
  }

  // Prevent double injection
  if (window.__AUTO_SCRIBE_LOADED__) return;
  window.__AUTO_SCRIBE_LOADED__ = true;

  // Default configuration
  let config = {
    minChars: 30,
    debounceMs: 300,
    enabled: false,
    captureMode: 'all',
    showIndicator: true,
    ignoredDomains: ['mail.google.com', 'docs.google.com']
  };

  // Check if current domain is blacklisted
  function getEffectiveHost() {
    try {
      const h = (window.top && window.top.location.hostname) || window.location.hostname;
      return h.replace(/^www\./, '').toLowerCase();
    } catch (e) {
      return window.location.hostname.replace(/^www\./, '').toLowerCase();
    }
  }
  const currentHost = getEffectiveHost();

  // State
  let cleanedUp = false;
  let listenersAttached = false;
  let wysiwygObserving = false;
  let activeElement = null;
  let lastActiveElement = null;
  let lastActiveDraftId = null;
  let debounceTimer = null;
  let activeObserverDebounceTimer = null;
  let submitCheckTimer = null;
  let currentWorkingTextMap = new WeakMap();
  let lastSaveTimeMap = new WeakMap();
  let sessionKeyMap = new WeakMap();
  let savedDraftMap = new WeakMap();
  const sensitiveElements = new WeakSet();
  let submittedDrafts = new Set();
  let lastSubmitTime = 0;
  let activeObserver = null;
  let indicatorEl = null;
  let fadeTimeout = null;
  let lastSavedText = '';

  function isContextInvalidatedError(err) {
    const msg = String(err?.message || err || '').toLowerCase();
    return msg.includes('context invalidated') || msg.includes('extension context');
  }

  function isDomainIgnored(host, ignoredDomains) {
    if (!host || !Array.isArray(ignoredDomains)) return false;
    return ignoredDomains.some((d) => {
      const dom = String(d || '').trim().replace(/^www\./, '').toLowerCase();
      if (!dom) return false;
      return host === dom || host.endsWith('.' + dom);
    });
  }

  function isCaptureAllowed() {
    if (cleanedUp || !config.enabled) return false;
    if (isDomainIgnored(currentHost, config.ignoredDomains)) return false;
    return true;
  }

  // Load settings from background
  try {
    if (!chrome.runtime?.id) throw new Error('context invalidated');
    chrome.runtime.sendMessage({ action: 'SCRIBE_GET_SETTINGS' }, (res) => {
      if (chrome.runtime.lastError) {
        if (isContextInvalidatedError(chrome.runtime.lastError)) cleanup();
        return;
      }
      if (res && res.settings) {
        config = { ...config, ...res.settings };
        syncCaptureAttachment();
      }
    });
  } catch (e) {
    if (isContextInvalidatedError(e)) cleanup();
  }

  const onStorageChanged = (changes, area) => {
    if (cleanedUp) return;
    if (area === 'local' && changes.cc_autoscribe_settings && changes.cc_autoscribe_settings.newValue) {
      config = { ...config, ...changes.cc_autoscribe_settings.newValue };
      if (!isCaptureAllowed()) {
        hideIndicator();
      }
      syncCaptureAttachment();
    }
  };
  try {
    chrome.storage.onChanged.addListener(onStorageChanged);
  } catch (_) {}

  function getDeepTarget(e) {
    return (e && e.composedPath && e.composedPath()[0]) || (e && e.target) || null;
  }

  /**
   * Resolve any element or child node to its canonical root editable container
   */
  function getEditableRoot(el) {
    if (!el) return null;
    if (el.nodeType === 3) el = el.parentElement;
    if (!el || !el.tagName) return null;

    const tag = el.tagName.toLowerCase();
    if (tag === 'textarea' || tag === 'input') {
      return el;
    }

    const ce = el.closest('[contenteditable="true"], [role="textbox"], .ProseMirror, .public-DraftEditor-content, [data-lexical-editor="true"], .ql-editor, body.cke_editable');
    if (ce) return ce;
    if (el.isContentEditable || el.contentEditable === 'true') return el;
    if (el.ownerDocument && el.ownerDocument.designMode === 'on') return el.ownerDocument.body;
    return null;
  }

  /**
   * Helper: Check if element is sensitive or password
   */
  function isSensitiveElement(el) {
    const root = getEditableRoot(el);
    if (!root || !root.tagName) return true;
    if (sensitiveElements.has(root)) return true;
    const tag = root.tagName.toLowerCase();
    if (tag === 'input') {
      const type = (root.getAttribute('type') || 'text').toLowerCase();
      if (['password', 'hidden', 'email', 'number', 'tel', 'date', 'checkbox', 'radio', 'file'].includes(type)) {
        sensitiveElements.add(root);
        return true;
      }
    }
    const ac = (root.getAttribute('autocomplete') || '').toLowerCase();
    if (
      ac.includes('password') ||
      ac.includes('cc-') ||
      ac.includes('current-password') ||
      ac.includes('new-password') ||
      ac.includes('one-time-code')
    ) {
      sensitiveElements.add(root);
      return true;
    }
    const name = (
      (root.getAttribute('name') || '') + ' ' +
      (root.id || '') + ' ' +
      (root.getAttribute('aria-label') || '') + ' ' +
      (root.getAttribute('placeholder') || '')
    ).toLowerCase();
    if (/\b(pass|password|passwd|pin|cvv|cvc|card|otp|2fa|totp|mfa|recovery|seed|mnemonic|api[-_ ]?key|secret|auth[-_ ]?token)\b/.test(name)) {
      sensitiveElements.add(root);
      return true;
    }
    return false;
  }

  /**
   * Helper: Extract clean text from element
   */
  function extractText(el) {
    if (!el) return '';
    const tag = el.tagName ? el.tagName.toLowerCase() : '';

    if (tag === 'textarea' || tag === 'input') {
      const val = (el.value || '').trim();
      const ph = (el.placeholder || '').trim();
      return (ph && val === ph) ? '' : val;
    }

    if (el.isContentEditable || el.getAttribute('contenteditable') === 'true' || el.getAttribute('role') === 'textbox') {
      const clone = el.cloneNode(true);
      // Strip decorations, hidden artifacts, and Lexical/ProseMirror cursor placeholders
      clone.querySelectorAll('[aria-hidden="true"], [data-lexical-cursor="true"], .empty-placeholder, [class*="placeholder" i], [data-placeholder]').forEach(n => {
        if (n.classList && (n.classList.contains('placeholder') || n.className.toString().toLowerCase().includes('placeholder'))) {
          n.remove();
        } else if (n.hasAttribute('aria-hidden') || n.hasAttribute('data-lexical-cursor')) {
          n.remove();
        }
      });
      
      // Preserve line breaks
      clone.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
      clone.querySelectorAll('p, div, li, h1, h2, h3, h4, h5, h6').forEach(b => {
        b.prepend('\n');
      });

      let text = clone.textContent || '';
      text = text.replace(/[\u200B\uFEFF]/g, ''); // strip zero-width characters
      text = text.replace(/\n{3,}/g, '\n\n').trim();

      // Check if text is just the placeholder text
      const placeholder = (el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || el.getAttribute('aria-label') || '').trim();
      if (placeholder && text.toLowerCase() === placeholder.toLowerCase()) {
        return '';
      }

      return text;
    }

    return '';
  }

  /**
   * Context extraction: subreddit, post title, Facebook group, or page title
   */
  function detectContext() {
    const host = currentHost;
    let contextTitle = '';

    // Reddit Context Extraction
    if (host.includes('reddit.com')) {
      // Subreddit from URL
      const subMatch = window.location.pathname.match(/\/r\/([^\/]+)/i);
      const sub = subMatch ? `r/${subMatch[1]}` : '';
      
      // Post title
      const h1 = document.querySelector('h1, shreddit-post [slot="title"], [data-testid="post-title"]');
      const title = h1 ? h1.textContent.trim() : '';
      if (sub && title) {
        contextTitle = `${sub}: ${title}`;
      } else if (sub) {
        contextTitle = sub;
      } else if (title) {
        contextTitle = title;
      }
    }
    // Facebook Context Extraction
    else if (host.includes('facebook.com')) {
      const groupHeader = document.querySelector('h1, span[dir="auto"] strong, [role="main"] h2');
      if (groupHeader && groupHeader.textContent.trim()) {
        contextTitle = `Facebook: ${groupHeader.textContent.trim().slice(0, 80)}`;
      }
    }
    // Twitter / X Context Extraction
    else if (host.includes('x.com') || host.includes('twitter.com')) {
      const tweetTarget = document.querySelector('[data-testid="tweetTextarea_0_label"], [data-testid="tweet"]');
      if (tweetTarget) {
        contextTitle = `X / Twitter: ${document.title.replace(/ \/ X$/, '').trim()}`;
      }
    }

    if (!contextTitle) {
      try {
        contextTitle = (window.top && window.top.document.title) || document.title || window.location.pathname;
      } catch (e) {
        contextTitle = document.title || window.location.pathname;
      }
    }

    // Clean up generic suffixes
    contextTitle = contextTitle
      .replace(/ - Google Chrome$/i, '')
      .replace(/ - Reddit$/i, '')
      .replace(/ \| Facebook$/i, '')
      .trim();

    return contextTitle;
  }

  /**
   * Generate stable draft ID for the active field session
   */
  function getSessionId(el) {
    if (!sessionKeyMap.has(el)) {
      const path = window.location.pathname.replace(/\/$/, '') || 'root';
      const rand = Math.random().toString(36).slice(2, 8);
      const tag = el.tagName ? el.tagName.toLowerCase() : 'div';
      const cleanPath = path.replace(/[^a-zA-Z0-9_\-]/g, '_').slice(0, 30);
      const id = `draft_${currentHost}_${cleanPath}_${rand}`;
      sessionKeyMap.set(el, id);
    }
    return sessionKeyMap.get(el);
  }

  /**
   * Delete draft from background storage when text is removed
   */
  function deleteSavedDraft(id) {
    if (!id || cleanedUp) return;
    try {
      if (!chrome.runtime?.id) { cleanup(); return; }
      chrome.runtime.sendMessage({
        action: 'SCRIBE_DELETE_DRAFT',
        id: id
      }, () => {
        if (chrome.runtime.lastError && isContextInvalidatedError(chrome.runtime.lastError)) cleanup();
      });
    } catch (e) {
      if (isContextInvalidatedError(e)) cleanup();
    }
    lastSavedText = '';
    lastActiveDraftId = null;
    activeEmptyCheck = null;
  }

  /**
   * Mark draft as posted in background
   */
  function markDraftPosted(id, fallbackPayload) {
    if (!id) return;
    if (!chrome.runtime?.id) {
      cleanup();
      return;
    }
    try {
      chrome.runtime.sendMessage({
        action: 'SCRIBE_MARK_POSTED',
        id: id,
        payload: fallbackPayload || null
      }, () => {
        if (chrome.runtime.lastError && isContextInvalidatedError(chrome.runtime.lastError)) {
          cleanup();
        }
      });
      const targetEl = activeElement || lastActiveElement;
      if (targetEl) {
        updateIndicator('saved', targetEl);
      }
    } catch (e) {
      if (isContextInvalidatedError(e)) cleanup();
    }
  }

  /**
   * Observe active editor mutations (catches programmatic clearing by website JS)
   */
  function observeElement(el) {
    if (!el || !window.MutationObserver) return;
    if (activeObserver) activeObserver.disconnect();

    activeObserver = new MutationObserver((mutations) => {
      // Ignore mutations caused by our own indicator widget
      const isOurIndicator = mutations.every(m => {
        return Array.from(m.addedNodes).concat(Array.from(m.removedNodes)).every(n => {
          return n.id === '__auto_scribe_field_indicator' || (n.classList && n.classList.contains('__auto_scribe'));
        });
      });
      if (isOurIndicator) return;

      if (activeElement) {
        clearTimeout(activeObserverDebounceTimer);
        activeObserverDebounceTimer = setTimeout(() => {
          activeObserverDebounceTimer = null;
          if (!cleanedUp && isCaptureAllowed() && activeElement) {
            evaluateTextChange(activeElement);
          }
        }, 250);
      }
    });

    activeObserver.observe(el, {
      childList: true,
      subtree: true,
      characterData: true
    });
  }

  function getEffectiveUrl() {
    try {
      return (window.top && window.top.location.href) || window.location.href;
    } catch (e) {
      return window.location.href;
    }
  }

  function getEffectiveTitle() {
    try {
      return (window.top && window.top.document.title) || document.title || '';
    } catch (e) {
      return document.title || '';
    }
  }

  /**
   * Save draft snapshot to storage
   */
  function persistDraft(el, text, statusOverride = null) {
    if (!isCaptureAllowed()) return;
    if ((config.captureMode === 'posted_only' || config.captureMode === 'posted') && statusOverride !== 'posted') return;
    if (!text || text.length < config.minChars) return;

    const draftId = getSessionId(el);
    lastActiveElement = el;
    lastActiveDraftId = draftId;

    const contextTitle = detectContext();
    const wordCount = text.split(/\s+/).filter(Boolean).length;
    const nowIso = new Date().toISOString();
    const isPosted = statusOverride === 'posted';

    const payload = {
      id: draftId,
      site: currentHost,
      url: getEffectiveUrl(),
      page_title: getEffectiveTitle(),
      context_title: contextTitle,
      text: text,
      char_count: text.length,
      word_count: wordCount,
      updated_at: nowIso,
      status: isPosted ? 'posted' : 'draft',
      posted_at: isPosted ? nowIso : undefined
    };

    lastSavedText = text;
    savedDraftMap.set(el, text);
    lastSaveTimeMap.set(el, Date.now());

    try {
      if (!chrome.runtime?.id) { cleanup(); return; }
      chrome.runtime.sendMessage({
        action: 'SCRIBE_SAVE_DRAFT',
        payload: payload
      }, (res) => {
        if (chrome.runtime.lastError) {
          if (isContextInvalidatedError(chrome.runtime.lastError)) {
            cleanup();
            return;
          }
          console.warn('[Auto-Scribe] Save failed:', chrome.runtime.lastError.message);
          hideIndicator();
          return;
        }
        if (res && res.success === false) {
          console.warn('[Auto-Scribe] Storage error:', res.error);
          hideIndicator();
          return;
        }
        if (res && res.id) {
          sessionKeyMap.set(el, res.id);
          lastActiveDraftId = res.id;
        }
        updateIndicator('saved', el);
      });
    } catch (err) {
      if (isContextInvalidatedError(err)) cleanup();
      else hideIndicator();
    }
  }

  /**
   * Core evaluator: handles text changes, deletions, and post-submissions
   */
  function evaluateTextChange(target) {
    if (!isCaptureAllowed()) return;
    const root = getEditableRoot(target);
    if (!root || isSensitiveElement(root)) return;

    activeElement = root;
    lastActiveElement = root;

    const text = extractText(root);
    const draftId = getSessionId(root);
    const prevSaved = savedDraftMap.get(root) || '';

    if (text.length >= config.minChars) {
      if (submittedDrafts.has(draftId)) return;
      currentWorkingTextMap.set(root, text);
      updateIndicator('saving', root);
      clearTimeout(debounceTimer);

      const lastSavedAt = lastSaveTimeMap.get(root) || 0;
      const elapsed = Date.now() - lastSavedAt;
      const isFirstThresholdCross = !prevSaved || prevSaved.length < config.minChars;

      // Capture IMMEDIATELY upon crossing minChars, or every 500ms while typing continuously
      if (isFirstThresholdCross || elapsed >= 500) {
        persistDraft(root, text);
      } else {
        debounceTimer = setTimeout(() => {
          persistDraft(root, text);
        }, Math.min(config.debounceMs || 300, 300));
      }
    } else {
      // Text dropped below threshold or was cleared completely
      hideIndicator();
      clearTimeout(debounceTimer);

      const hadText = currentWorkingTextMap.get(root) || prevSaved || '';
      if (hadText && hadText.length >= config.minChars) {
        const isRecentSubmit = (activeEmptyCheck && activeEmptyCheck.did === draftId && !activeEmptyCheck.done) ||
                               submittedDrafts.has(draftId) ||
                               (Date.now() - lastSubmitTime < 2500);

        if (isRecentSubmit) {
          console.log('[Auto-Scribe] ✓ Submission confirmed on text drop:', draftId);
          if (activeEmptyCheck) activeEmptyCheck.done = true;
          submittedDrafts.add(draftId);
          persistDraft(root, hadText, 'posted');
        } else {
          console.log('[Auto-Scribe] ✗ Manual text deletion without submit. Deleting draft:', draftId);
          deleteSavedDraft(draftId);
        }
        currentWorkingTextMap.delete(root);
        savedDraftMap.delete(root);
        sessionKeyMap.delete(root); // Refresh session ID for any subsequent post in this box
      }
    }
  }

  /**
   * Helper: Check if element is inside a Canvas, document editor, or code workspace
   * (In canvases, Enter creates newlines/paragraphs, not post submissions)
   */
  function isCanvasOrDocEditor(el) {
    if (!el) return false;
    const tag = (el.tagName || '').toLowerCase();
    if (tag === 'textarea' || tag === 'input') return false;
    if (el.getAttribute && el.getAttribute('role') === 'textbox') return false;
    if (el.closest && el.closest('rich-textarea, #prompt-textarea, [data-testid*="prompt"], [data-testid*="chat-input"], .text-input-field')) {
      return false;
    }

    const target = el.closest ? el : el.parentElement;
    if (!target) return false;
    return !!target.closest(
      '[data-testid*="canvas-editor" i], [id*="canvas-editor" i], [class*="canvas-editor" i], ' +
      '.monaco-editor, .cm-editor, .CodeMirror, [data-testid*="code-editor"]'
    );
  }

  let activeEmptyCheck = null;
  let lastSubmitArmTime = 0;

  /**
   * Arms a check to observe if the active text box empties or unmounts after an Enter key or submit button click
   */
  function triggerPotentialSubmit(source, sourceTarget = null) {
    if (!isCaptureAllowed()) return;
    const now = Date.now();
    lastSubmitTime = now;

    const resolvedSource = sourceTarget ? getEditableRoot(sourceTarget) : null;
    const target = resolvedSource || activeElement || lastActiveElement;
    if (!target) return;

    // Never trigger submit clearance checks on a canvas/document editor!
    if (isCanvasOrDocEditor(target)) return;

    // Strictly check CURRENT text in the box or working text in memory
    const currentText = extractText(target) || currentWorkingTextMap.get(target) || '';
    if (!currentText || currentText.length < config.minChars) {
      return;
    }

    const did = getSessionId(target);
    if (!did) return;

    // Deduplicate rapid pointerdown + click on the same submit action
    if (activeEmptyCheck && !activeEmptyCheck.done && activeEmptyCheck.did === did && activeEmptyCheck.text === currentText && (now - lastSubmitArmTime < 1000)) {
      return;
    }

    lastSubmitArmTime = now;

    // Immediately buffer/save as 'draft' (or 'posted' if native form submit) so zero text is lost
    const isFormSubmit = source === 'form-submit';
    clearTimeout(debounceTimer);
    persistDraft(target, currentText, isFormSubmit ? 'posted' : 'draft');
    if (isFormSubmit) {
      submittedDrafts.add(did);
    }

    activeEmptyCheck = {
      target: target,
      did: did,
      text: currentText,
      context: detectContext(),
      done: isFormSubmit
    };

    console.log(`[Auto-Scribe] 🎯 Submit check ARMED for draft: ${did} (${currentText.length} chars from ${source}).`);

    if (isFormSubmit) return;

    if (submitCheckTimer) {
      clearTimeout(submitCheckTimer);
      submitCheckTimer = null;
    }
    const delays = [60, 150, 350, 700, 1200, 2000, 3500];
    let stepIdx = 0;
    let prevDelay = 0;

    function scheduleNextCheck() {
      if (cleanedUp || !activeEmptyCheck || activeEmptyCheck.done || activeEmptyCheck.did !== did) return;
      if (stepIdx >= delays.length) return;
      const targetDelay = delays[stepIdx++];
      const waitMs = Math.max(0, targetDelay - prevDelay);
      prevDelay = targetDelay;

      submitCheckTimer = setTimeout(() => {
        submitCheckTimer = null;
        if (cleanedUp || !activeEmptyCheck || activeEmptyCheck.done || activeEmptyCheck.did !== did) return;

        const isUnmounted = !activeEmptyCheck.target || !document.contains(activeEmptyCheck.target);
        let remText = '';
        if (!isUnmounted) {
          remText = extractText(activeEmptyCheck.target);
        }

        const isCleared = isUnmounted || !remText || (remText.length < config.minChars && remText !== activeEmptyCheck.text);

        if (isCleared) {
          console.log(`[Auto-Scribe] ✅ BOX CLEARED at ${targetDelay}ms! MARKING AS POSTED:`, activeEmptyCheck.did);
          activeEmptyCheck.done = true;
          submittedDrafts.add(activeEmptyCheck.did);
          persistDraft(activeEmptyCheck.target, activeEmptyCheck.text, 'posted');
          currentWorkingTextMap.delete(activeEmptyCheck.target);
          savedDraftMap.delete(activeEmptyCheck.target);
          sessionKeyMap.delete(activeEmptyCheck.target);

          if (!isUnmounted) {
            updateIndicator('saved', activeEmptyCheck.target);
          } else {
            hideIndicator();
          }
        } else {
          scheduleNextCheck();
        }
      }, waitMs);
    }

    scheduleNextCheck();
  }

  /**
   * Helper: Check if click is on an actual submit/post/comment button
   */
  function isSubmitClick(e) {
    // Clicking inside an editable text box is never clicking a submit button
    if (getEditableRoot(getDeepTarget(e))) return false;

    const path = e.composedPath ? e.composedPath() : [e.target];
    for (const node of path) {
      if (!node || node.nodeType !== 1) continue;

      const tag = node.tagName.toLowerCase();
      const role = (node.getAttribute('role') || '').toLowerCase();
      const type = (node.getAttribute('type') || '').toLowerCase();
      const slot = (node.getAttribute('slot') || '').toLowerCase();

      const isButton = tag === 'button' ||
                       (tag === 'input' && (type === 'submit' || type === 'button')) ||
                       role === 'button' ||
                       slot === 'submit-button' ||
                       type === 'submit';
      if (!isButton) continue;

      if (node.disabled || node.getAttribute('aria-disabled') === 'true') continue;

      const testId = (node.getAttribute('data-testid') || '').toLowerCase();
      const aria = (node.getAttribute('aria-label') || '').toLowerCase();
      const title = (node.getAttribute('title') || '').toLowerCase();
      const className = (node.className || '').toString().toLowerCase();
      const idStr = (node.id || '').toLowerCase();
      const nameStr = (node.getAttribute('name') || '').toLowerCase();
      const text = (node.innerText || node.textContent || node.value || '').trim().toLowerCase();

      if (slot === 'submit-button' || type === 'submit') {
        return true;
      }
      if (testId.includes('submit') || testId.includes('send') || testId === 'comment-button' || testId === 'post-button') {
        return true;
      }
      if (/^(comment|post|reply|send|publish|tweet|submit|save)$/i.test(text)) {
        return true;
      }
      const wordRegex = /\b(comment|post|reply|send|publish|tweet|submit|share|save)\b/i;
      if (wordRegex.test(aria) || wordRegex.test(title)) {
        return true;
      }
      if (/submit|send-button|arrow_upward/i.test(className) || idStr.includes('submit') || nameStr.includes('submit')) {
        return true;
      }
      if (node.querySelector('[data-icon*="send"], [class*="send-button"], [class*="submit"]')) {
        return true;
      }
    }
    return false;
  }

  /**
   * Flush on blur or visibility change
   */
  function handleFlush() {
    if (!isCaptureAllowed()) return;
    clearTimeout(debounceTimer);
    const target = activeElement || lastActiveElement;
    if (target) {
      const text = extractText(target);
      const prevSaved = savedDraftMap.get(target);
      if (text && text.length >= config.minChars && text !== prevSaved) {
        persistDraft(target, text);
      }
    }
  }

  // Event Listeners
  const onDocInput = (e) => {
    if (!isCaptureAllowed()) return;
    const root = getEditableRoot(getDeepTarget(e));
    if (root && !isSensitiveElement(root)) {
      observeElement(root);
      evaluateTextChange(root);
    }
  };
  const onDocKeyup = (e) => {
    if (!isCaptureAllowed()) return;
    const root = getEditableRoot(getDeepTarget(e));
    if (root && !isSensitiveElement(root)) {
      evaluateTextChange(root);
    }
  };
  const onDocCompositionEnd = (e) => {
    if (!isCaptureAllowed()) return;
    const root = getEditableRoot(getDeepTarget(e));
    if (root && !isSensitiveElement(root)) {
      evaluateTextChange(root);
    }
  };
  const onDocFocusin = (e) => {
    if (!isCaptureAllowed()) return;
    const root = getEditableRoot(getDeepTarget(e));
    if (root && !isSensitiveElement(root)) {
      activeElement = root;
      lastActiveElement = root;
      observeElement(root);
    }
  };
  const onDocKeydown = (e) => {
    if (!isCaptureAllowed()) return;
    if (e.key === 'Enter') {
      if (e.shiftKey) return; // Shift+Enter is newline
      const deep = getDeepTarget(e);
      if (isCanvasOrDocEditor(deep)) return; // Canvas / document editors use Enter for newlines
      triggerPotentialSubmit('Enter-keydown', deep);
    }
  };
  const onDocPointerdown = (e) => {
    if (isCaptureAllowed() && isSubmitClick(e)) {
      triggerPotentialSubmit('submit-button-pointerdown');
    }
  };
  const onDocClick = (e) => {
    if (isCaptureAllowed() && isSubmitClick(e)) {
      triggerPotentialSubmit('submit-button-click');
    }
  };
  const onDocSubmit = (e) => {
    if (!isCaptureAllowed()) return;
    triggerPotentialSubmit('form-submit', getDeepTarget(e));
  };
  const onDocVisibilityChange = () => {
    if (document.visibilityState === 'hidden') handleFlush();
  };

  function attachCaptureListeners() {
    if (cleanedUp || listenersAttached) return;
    listenersAttached = true;
    document.addEventListener('input', onDocInput, true);
    document.addEventListener('keyup', onDocKeyup, true);
    document.addEventListener('compositionend', onDocCompositionEnd, true);
    document.addEventListener('focusin', onDocFocusin, true);
    document.addEventListener('keydown', onDocKeydown, true);
    document.addEventListener('pointerdown', onDocPointerdown, true);
    document.addEventListener('click', onDocClick, true);
    document.addEventListener('submit', onDocSubmit, true);
    document.addEventListener('blur', handleFlush, true);
    window.addEventListener('beforeunload', handleFlush);
    document.addEventListener('visibilitychange', onDocVisibilityChange);
  }

  function detachCaptureListeners() {
    if (!listenersAttached) return;
    listenersAttached = false;
    clearTimeout(activeObserverDebounceTimer);
    activeObserverDebounceTimer = null;
    if (activeObserver) {
      try { activeObserver.disconnect(); } catch (_) {}
      activeObserver = null;
    }
    document.removeEventListener('input', onDocInput, true);
    document.removeEventListener('keyup', onDocKeyup, true);
    document.removeEventListener('compositionend', onDocCompositionEnd, true);
    document.removeEventListener('focusin', onDocFocusin, true);
    document.removeEventListener('keydown', onDocKeydown, true);
    document.removeEventListener('pointerdown', onDocPointerdown, true);
    document.removeEventListener('click', onDocClick, true);
    document.removeEventListener('submit', onDocSubmit, true);
    document.removeEventListener('blur', handleFlush, true);
    window.removeEventListener('beforeunload', handleFlush);
    document.removeEventListener('visibilitychange', onDocVisibilityChange);
    detachBridgedFrameListeners();
  }

  // -----------------------------------------------------------------
  // WYSIWYG Iframe Bridge (CKEditor, TinyMCE, Drupal wysiwyg-processed)
  // -----------------------------------------------------------------
  let bridgedDocs = new WeakSet();
  const bridgedFrameControllers = [];
  let wysiwygScanRaf = null;

  function detachBridgedFrameListeners() {
    while (bridgedFrameControllers.length > 0) {
      const ctrl = bridgedFrameControllers.pop();
      try { ctrl.abort(); } catch (_) {}
    }
    bridgedDocs = new WeakSet();
  }

  function scheduleWysiwygScan() {
    if (wysiwygScanRaf !== null) return;
    wysiwygScanRaf = requestAnimationFrame(() => {
      wysiwygScanRaf = null;
      scanAndBridgeWysiwygIframes();
    });
  }

  function attachToFrameDocument(frameDoc) {
    if (!frameDoc || bridgedDocs.has(frameDoc)) return;
    try {
      bridgedDocs.add(frameDoc);
      const ctrl = new AbortController();
      const opts = { capture: true, signal: ctrl.signal };
      bridgedFrameControllers.push(ctrl);

      frameDoc.addEventListener('input', (e) => {
        const root = getEditableRoot(e.target) || frameDoc.body;
        if (root && !isSensitiveElement(root)) {
          observeElement(root);
          evaluateTextChange(root);
        }
      }, opts);

      frameDoc.addEventListener('keyup', (e) => {
        const root = getEditableRoot(e.target) || frameDoc.body;
        if (root && !isSensitiveElement(root)) {
          evaluateTextChange(root);
        }
      }, opts);

      frameDoc.addEventListener('focusin', (e) => {
        const root = getEditableRoot(e.target) || frameDoc.body;
        if (root && !isSensitiveElement(root)) {
          activeElement = root;
          lastActiveElement = root;
          observeElement(root);
        }
      }, opts);

      frameDoc.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          if (e.shiftKey) return;
          const deep = getDeepTarget(e);
          if (isCanvasOrDocEditor(deep)) return;
          triggerPotentialSubmit('Enter-keydown', deep);
        }
      }, opts);

      frameDoc.addEventListener('submit', (e) => {
        triggerPotentialSubmit('form-submit', getDeepTarget(e));
      }, opts);

      frameDoc.addEventListener('blur', () => {
        handleFlush();
      }, opts);
    } catch (err) {}
  }

  function scanAndBridgeWysiwygIframes() {
    if (!isCaptureAllowed()) return;
    const iframes = document.querySelectorAll('iframe.cke_wysiwyg_frame, iframe[class*="wysiwyg"], iframe[title*="Rich Text"], .cke_contents iframe');
    iframes.forEach(iframe => {
      try {
        const doc = iframe.contentDocument || (iframe.contentWindow && iframe.contentWindow.document);
        if (doc && (doc.readyState === 'complete' || doc.readyState === 'interactive' || doc.body)) {
          attachToFrameDocument(doc);
        } else {
          iframe.addEventListener('load', () => {
            try {
              if (!isCaptureAllowed()) return;
              const loadedDoc = iframe.contentDocument || (iframe.contentWindow && iframe.contentWindow.document);
              if (loadedDoc) attachToFrameDocument(loadedDoc);
            } catch (e) {}
          }, { once: true });
        }
      } catch (err) {}
    });
  }

  const wysiwygObserver = new MutationObserver((mutations) => {
    if (!isCaptureAllowed()) return;
    let hasIframe = false;
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (node.nodeType !== 1) continue;
        if (node.tagName === 'IFRAME' || (node.firstElementChild && node.querySelector && node.querySelector('iframe'))) {
          hasIframe = true;
          break;
        }
      }
      if (hasIframe) break;
    }
    if (hasIframe) {
      scheduleWysiwygScan();
    }
  });
  function syncCaptureAttachment() {
    if (isCaptureAllowed()) {
      attachCaptureListeners();
      scanAndBridgeWysiwygIframes();
      if (!wysiwygObserving) {
        const wysiwygRoot = document.documentElement || document.body || document;
        if (wysiwygRoot) {
          wysiwygObserver.observe(wysiwygRoot, { childList: true, subtree: true });
          wysiwygObserving = true;
        }
      }
    } else {
      detachCaptureListeners();
      if (wysiwygObserving) {
        try { wysiwygObserver.disconnect(); } catch (_) {}
        wysiwygObserving = false;
      }
    }
  }
  syncCaptureAttachment();

  // -----------------------------------------------------------------
  // In-Input Status Indicator (Bottom-Left of active text entry box)
  // Simple icon: Circle when saving, Tick when saved
  // -----------------------------------------------------------------

  function ensureStyles() {
    if (document.getElementById('__auto_scribe_styles')) return;
    const style = document.createElement('style');
    style.id = '__auto_scribe_styles';
    style.textContent = `
      @keyframes scribe-spin {
        0% { transform: rotate(0deg); }
        100% { transform: rotate(360deg); }
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function ensureIndicator() {
    if (indicatorEl && document.contains(indicatorEl)) return indicatorEl;
    ensureStyles();

    const el = document.createElement('div');
    el.id = '__auto_scribe_field_indicator';
    el.title = 'Auto-Scribe';
    el.style.cssText = `
      position: fixed;
      z-index: 2147483647;
      display: none;
      align-items: center;
      justify-content: center;
      width: 16px;
      height: 16px;
      border-radius: 50%;
      background: rgba(15, 23, 42, 0.88);
      border: 1px solid rgba(255, 255, 255, 0.18);
      box-shadow: 0 1px 4px rgba(0, 0, 0, 0.35);
      pointer-events: none;
      transition: opacity 0.3s ease;
      opacity: 0;
      user-select: none;
    `;
    (document.body || document.documentElement).appendChild(el);
    indicatorEl = el;
    return el;
  }

  function createSvgEl(tag, attrs) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, v);
    }
    return node;
  }

  function createCircleSvg() {
    const svg = createSvgEl('svg', { width: '11', height: '11', viewBox: '0 0 16 16', fill: 'none', style: 'display:block;' });
    svg.appendChild(createSvgEl('circle', {
      cx: '8', cy: '8', r: '5',
      stroke: '#60a5fa', 'stroke-width': '2.2', 'stroke-linecap': 'round',
      'stroke-dasharray': '24', 'stroke-dashoffset': '6',
      style: 'animation: scribe-spin 0.85s linear infinite; transform-origin: center center;'
    }));
    return svg;
  }

  function createTickSvg() {
    const svg = createSvgEl('svg', { width: '11', height: '11', viewBox: '0 0 16 16', fill: 'none', style: 'display:block;' });
    svg.appendChild(createSvgEl('path', {
      d: 'M3.5 8.5L6.5 11.5L12.5 4.5',
      stroke: '#22c55e', 'stroke-width': '2.2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round'
    }));
    return svg;
  }

  let cachedParentIframe = null;
  let cachedIframeDoc = null;

  function positionIndicator(target) {
    if (!target) {
      hideIndicator();
      return;
    }
    // If target is inside an iframe document or is an iframe document body, position relative to the iframe in top window
    let elToMeasure = target;
    if (target.ownerDocument && target.ownerDocument !== document) {
      let parentIframe = null;
      if (cachedIframeDoc === target.ownerDocument && cachedParentIframe && document.contains(cachedParentIframe)) {
        parentIframe = cachedParentIframe;
      } else {
        parentIframe = Array.from(document.querySelectorAll('iframe')).find(f => {
          try {
            return f.contentDocument === target.ownerDocument;
          } catch (e) { return false; }
        }) || null;
        cachedIframeDoc = parentIframe ? target.ownerDocument : null;
        cachedParentIframe = parentIframe;
      }
      if (parentIframe) {
        elToMeasure = parentIframe;
      } else {
        hideIndicator();
        return;
      }
    }

    if (!document.contains(elToMeasure)) {
      hideIndicator();
      return;
    }
    const rect = elToMeasure.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0 || rect.bottom <= 0 || rect.top >= window.innerHeight) {
      hideIndicator();
      return;
    }

    const el = ensureIndicator();
    const size = 16;
    const paddingRight = 10;
    const paddingBottom = 6;

    let left = rect.right - size - paddingRight;
    let top;

    if (rect.height < 36) {
      top = rect.top + (rect.height - size) / 2;
    } else {
      top = rect.bottom - size - paddingBottom;
    }

    el.style.left = `${Math.round(left)}px`;
    el.style.top = `${Math.round(top)}px`;
  }

  function updateIndicator(state, target) {
    // Never show indicator inside sub-frames/iframes to prevent DOM reflow loops with WYSIWYG engines
    if (window !== window.top) {
      return;
    }
    if (!config.enabled || config.showIndicator === false) {
      hideIndicator();
      return;
    }

    const el = ensureIndicator();
    clearTimeout(fadeTimeout);

    positionIndicator(target || activeElement);

    if (state === 'saving') {
      el.replaceChildren(createCircleSvg());
      el.title = 'Auto-Scribe: Scribing...';
      el.style.display = 'flex';
      el.style.opacity = '1';
    } else if (state === 'saved') {
      el.replaceChildren(createTickSvg());
      el.title = 'Auto-Scribe: Saved ✓';
      el.style.display = 'flex';
      el.style.opacity = '1';

      // Softly fade out after 3.5 seconds of inactivity
      fadeTimeout = setTimeout(() => {
        if (indicatorEl) indicatorEl.style.opacity = '0';
      }, 3500);
    }
  }

  function hideIndicator() {
    clearTimeout(fadeTimeout);
    if (indicatorEl) {
      indicatorEl.style.display = 'none';
      indicatorEl.style.opacity = '0';
    }
  }

  // Smoothly track element position on scroll and resize (rAF-throttled)
  let indicatorPosRaf = null;
  const scheduleIndicatorPosition = () => {
    if (indicatorPosRaf !== null) return;
    if (!(activeElement && indicatorEl && indicatorEl.style.display === 'flex')) return;
    indicatorPosRaf = requestAnimationFrame(() => {
      indicatorPosRaf = null;
      if (activeElement && indicatorEl && indicatorEl.style.display === 'flex') {
        positionIndicator(activeElement);
      }
    });
  };
  const onWinScroll = scheduleIndicatorPosition;
  const onWinResize = scheduleIndicatorPosition;
  window.addEventListener('scroll', onWinScroll, { passive: true, capture: true });
  window.addEventListener('resize', onWinResize, { passive: true });

  function cleanup() {
    if (cleanedUp) return;
    cleanedUp = true;
    clearTimeout(debounceTimer);
    debounceTimer = null;
    clearTimeout(activeObserverDebounceTimer);
    activeObserverDebounceTimer = null;
    clearTimeout(submitCheckTimer);
    submitCheckTimer = null;
    clearTimeout(fadeTimeout);
    fadeTimeout = null;
    if (wysiwygScanRaf !== null) {
      cancelAnimationFrame(wysiwygScanRaf);
      wysiwygScanRaf = null;
    }
    if (indicatorPosRaf !== null) {
      cancelAnimationFrame(indicatorPosRaf);
      indicatorPosRaf = null;
    }
    cachedParentIframe = null;
    cachedIframeDoc = null;
    detachCaptureListeners();
    try { wysiwygObserver.disconnect(); } catch (_) {}
    wysiwygObserving = false;
    window.removeEventListener('scroll', onWinScroll, { capture: true });
    window.removeEventListener('resize', onWinResize);
    window.removeEventListener('pagehide', cleanup);
    try { chrome.storage.onChanged.removeListener(onStorageChanged); } catch (_) {}
    if (indicatorEl) {
      try { indicatorEl.remove(); } catch (_) {}
      indicatorEl = null;
    }
  }
  window.addEventListener('pagehide', cleanup);
})();
