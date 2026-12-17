// Content script for cross-origin Claude artifact iframes (*.claudeusercontent.com)
(function () {
  'use strict';

  if (window.__CHAT_CONTEXT_ARTIFACT_FRAME__) return;
  window.__CHAT_CONTEXT_ARTIFACT_FRAME__ = true;

  const MIN_CHARS = 30;
  let lastSig = '';
  let timer = null;
  let cleanedUp = false;

  const obs = new MutationObserver(schedule);

  function cleanup() {
    if (cleanedUp) return;
    cleanedUp = true;
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    try { obs.disconnect(); } catch (_) {}
    window.removeEventListener('pagehide', cleanup);
  }

  function captureArtifact() {
    timer = null;
    if (cleanedUp) return;
    if (typeof chrome === 'undefined' || !chrome.runtime || !chrome.runtime.id) {
      cleanup();
      return;
    }
    try {
      const docEl = document.documentElement;
      if (!docEl) return;
      const bodyText = (document.body?.innerText || '').trim();
      const rawHtml = docEl.outerHTML || '';
      const content = rawHtml.length >= bodyText.length ? rawHtml : bodyText;
      if (!content || content.length < MIN_CHARS) return;

      const title =
        (document.title || '').trim() ||
        (document.querySelector('h1, h2')?.textContent || '').trim() ||
        'Claude Artifact';

      let h = 0x811c9dc5;
      for (let i = 0; i < content.length; i++) {
        h ^= content.charCodeAt(i);
        h = Math.imul(h, 0x01000193);
      }
      const sig = `${title}::${content.length}::${(h >>> 0).toString(36)}`;
      if (sig === lastSig) return;
      lastSig = sig;

      const p = chrome.runtime.sendMessage({
        action: 'ARTIFACT_FRAME_DATA',
        artifact: {
          title,
          type: 'html',
          content,
          url: window.location.href,
          updated: Date.now()
        }
      });
      if (p && typeof p.catch === 'function') {
        p.catch((err) => {
          if (String(err?.message || err || '').includes('context invalidated')) {
            cleanup();
          }
        });
      }
    } catch (e) {
      if (String(e?.message || e || '').includes('context invalidated')) {
        cleanup();
      }
    }
  }

  function schedule() {
    if (cleanedUp) return;
    if (timer) clearTimeout(timer);
    timer = setTimeout(captureArtifact, 700);
  }

  const observeTarget = document.documentElement || document;
  if (observeTarget) {
    obs.observe(observeTarget, { childList: true, subtree: true, characterData: true });
  }
  window.addEventListener('pagehide', cleanup);
  timer = setTimeout(captureArtifact, 500);
})();
