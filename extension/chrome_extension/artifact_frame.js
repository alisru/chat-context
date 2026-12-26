// Content script for cross-origin Claude artifact iframes (*.claudeusercontent.com)
(function () {
  'use strict';

  if (window.__CHAT_CONTEXT_ARTIFACT_FRAME__) return;
  window.__CHAT_CONTEXT_ARTIFACT_FRAME__ = true;

  const MIN_CHARS = 30;
  const MAX_ARTIFACT_CHARS = 512 * 1024;
  const MAX_TITLE_CHARS = 300;
  const TRACKING_PARAMS = new Set(['google_abuse', 'fbclid', 'gclid', 'sxsrf', 'sca_esv', 'screen_view_count', 'pli', 'pageid']);

  function sanitizeArtifactUrl(rawUrl) {
    try {
      const u = new URL(String(rawUrl || ''));
      for (const k of [...u.searchParams.keys()]) {
        const kl = k.toLowerCase();
        if (kl.startsWith('utm_') || TRACKING_PARAMS.has(kl)) {
          u.searchParams.delete(k);
        }
      }
      return u.toString().slice(0, 2000);
    } catch (_) {
      return String(rawUrl || '').slice(0, 2000);
    }
  }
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
      const rawContent = rawHtml.length >= bodyText.length ? rawHtml : bodyText;
      if (!rawContent || rawContent.length < MIN_CHARS) return;
      const truncated = rawContent.length > MAX_ARTIFACT_CHARS;
      const content = truncated ? rawContent.slice(0, MAX_ARTIFACT_CHARS) : rawContent;

      const title = (
        (document.title || '').trim() ||
        (document.querySelector('h1, h2')?.textContent || '').trim() ||
        'Claude Artifact'
      ).slice(0, MAX_TITLE_CHARS);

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
          truncated,
          url: sanitizeArtifactUrl(window.location.href),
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
