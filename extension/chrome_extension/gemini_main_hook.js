// Chat Context v2.2.5 — Gemini MAIN-World Artifact & Canvas Capture Hook
// Runs at document_start in world: "MAIN" on https://gemini.google.com/*
// Cherry-picked 4-part stack:
//   1. Un-truncated Monaco model reader (window.monaco.editor.getModels())
//   2. Passive fetch/XHR sniffer (StreamGenerate, batchexecute, clients6)
//   3. Learn-Once batchexecute RPC template recorder + throttled same-origin replay
//   4. Opt-in zero-disk Blob/Anchor/Clipboard trap (armed only during Backfill sweep)

(() => {
  if (window.__CHAT_CONTEXT_GEMINI_MAIN_HOOK__) return;
  window.__CHAT_CONTEXT_GEMINI_MAIN_HOOK__ = true;

  const CHANNEL = 'CHAT_CONTEXT_GEMINI_MAIN_V1';
  const NET_TARGET = /\/_\/BardChatUi\/data\/batchexecute|StreamGenerate|geminiweb-pa\.clients6\.google\.com/i;
  const CANVAS_ID_RE = /c_[0-9a-f]{8,}_[0-9a-f]{4,}_[A-Za-z0-9_.\-]+/;
  const RESP_ID_RE = /r_[0-9a-f]{8,}/;

  const learnedTemplates = {}; // key: `${build}:${kind}` -> { url, rpcId, bodyTpl }
  const replayedIds = new Set();
  const MAX_REPLAYED_IDS = 500;
  const blobRegistry = new Map(); // blobUrl -> Blob
  let activeBlobTrap = null; // { resolve, filenameHint, timer } | null

  function postToIsolated(type, payload) {
    try {
      window.postMessage({ __cc_channel: CHANNEL, dir: 'main->iso', type, payload }, window.location.origin);
    } catch (_) {}
  }

  function getWizMeta() {
    const w = window.WIZ_global_data || {};
    return {
      at: typeof w.SNlM0e === 'string' ? w.SNlM0e : '',
      fsid: typeof w.FdrFJe === 'string' ? w.FdrFJe : '',
      bl: typeof w.cfb2h === 'string' ? w.cfb2h : 'unknown',
      eptZe: typeof w.eptZe === 'string' ? w.eptZe : '/_/BardChatUi/',
    };
  }

  function consumeActiveBlobTrap() {
    const trap = activeBlobTrap;
    if (!trap) return null;
    activeBlobTrap = null;
    if (trap.timer) {
      clearTimeout(trap.timer);
      trap.timer = null;
    }
    return trap;
  }

  // -------------------------------------------------------------------------
  // 1. Un-truncated Monaco Editor Buffer Reader (fixes ~760-char DOM truncation)
  // -------------------------------------------------------------------------
  function readAllMonacoModels() {
    const out = [];
    try {
      const models = window.monaco?.editor?.getModels?.() || [];
      for (const m of models) {
        if (!m || typeof m.getValue !== 'function') continue;
        const text = m.getValue();
        if (!text || text.length < 10) continue;
        const uri = m.uri ? m.uri.toString() : '';
        const lang = typeof m.getLanguageId === 'function' ? m.getLanguageId() : '';
        out.push({ uri, lang, text });
      }
    } catch (_) {}
    return out;
  }

  // -------------------------------------------------------------------------
  // 2. Structural Payload Extractor for batchexecute / StreamGenerate envelopes
  // -------------------------------------------------------------------------
  function walkPayloadForArtifacts(node, found, ctxId, depth) {
    if (depth > 14 || node == null) return;
    if (typeof node === 'string') {
      if (node.length >= 60 && ctxId) {
        // Heuristic: skip bare URLs, JSON envelopes, or base64 tokens
        if (!/^https?:\/\//.test(node) && !/^[A-Za-z0-9+/=_-]{60,}$/.test(node)) {
          const prev = found.get(ctxId);
          if (!prev || node.length > prev.content.length) {
            found.set(ctxId, {
              artifactId: ctxId,
              content: node,
              type: /\.(py|js|ts|tsx|jsx|json|csv|html|css|sql|sh|go|rs|cpp|java)$/i.test(ctxId) ? 'code' : 'markdown',
            });
          }
        }
      }
      return;
    }
    if (Array.isArray(node)) {
      let localId = ctxId;
      for (let i = 0; i < node.length; i++) {
        const v = node[i];
        if (typeof v === 'string') {
          const m = v.match(CANVAS_ID_RE);
          if (m) {
            localId = m[0];
            break;
          }
        }
      }
      for (let i = 0; i < node.length; i++) {
        walkPayloadForArtifacts(node[i], found, localId, depth + 1);
      }
    } else if (typeof node === 'object') {
      const vals = Object.values(node);
      for (let i = 0; i < vals.length; i++) {
        walkPayloadForArtifacts(vals[i], found, ctxId, depth + 1);
      }
    }
  }

  function parseGoogleEnvelope(rawText, hintId) {
    if (!rawText || typeof rawText !== 'string') return;
    const cleaned = rawText.replace(/^\)\]\}'\s*/, '');
    const found = new Map();
    const lines = cleaned.split('\n');
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line.startsWith('[')) continue;
      let parsed;
      try {
        parsed = JSON.parse(line);
      } catch (_) {
        continue;
      }
      if (!Array.isArray(parsed)) continue;
      for (const frame of parsed) {
        if (!Array.isArray(frame)) continue;
        if (frame[0] === 'wrb.fr' && typeof frame[2] === 'string') {
          try {
            const inner = JSON.parse(frame[2]);
            walkPayloadForArtifacts(inner, found, hintId || '', 0);
          } catch (_) {}
        }
      }
    }
    if (found.size > 0) {
      postToIsolated('CC_NET_ARTIFACTS', {
        artifacts: Array.from(found.values()),
      });
    }
  }

  // -------------------------------------------------------------------------
  // 3. Learn-Once RPC Template Capture + Throttled Same-Origin Replay
  // -------------------------------------------------------------------------
  function maybeLearnTemplate(url, bodyStr) {
    if (!url || !bodyStr || !url.includes('batchexecute') || !bodyStr.includes('f.req=')) return null;
    try {
      const parsedUrl = new URL(url, window.location.origin);
      const rpcId = parsedUrl.searchParams.get('rpcids') || '';
      if (!rpcId) return null;
      const params = new URLSearchParams(bodyStr);
      const freq = params.get('f.req') || '';
      if (!freq) return null;

      let kind = null;
      let matchedId = null;
      const cm = freq.match(CANVAS_ID_RE);
      if (cm) {
        kind = 'canvas';
        matchedId = cm[0];
      } else {
        const rm = freq.match(RESP_ID_RE);
        if (rm && /file|artifact|export|download|senna/i.test(freq)) {
          kind = 'file';
          matchedId = rm[0];
        }
      }
      if (!kind || !matchedId) return null;

      const wiz = getWizMeta();
      const key = `${wiz.bl}:${kind}`;
      const tpl = {
        build: wiz.bl,
        kind,
        rpcId,
        freqTpl: freq.split(matchedId).join('{{ID}}'),
      };
      if (!learnedTemplates[key] || learnedTemplates[key].rpcId !== rpcId) {
        learnedTemplates[key] = tpl;
        postToIsolated('CC_TPL_LEARNED', tpl);
      }
      return matchedId;
    } catch (_) {
      return null;
    }
  }

  async function replayUnopenedIds(items) {
    if (!Array.isArray(items) || items.length === 0) return;
    const wiz = getWizMeta();
    if (!wiz.at) return;

    for (const item of items) {
      const id = item && item.id;
      const kind = item && item.kind;
      if (!id || !kind || replayedIds.has(id)) continue;
      const tpl = learnedTemplates[`${wiz.bl}:${kind}`];
      if (!tpl) continue;

      replayedIds.add(id);
      if (replayedIds.size > MAX_REPLAYED_IDS) {
        const oldest = replayedIds.values().next().value;
        replayedIds.delete(oldest);
      }
      try {
        const q = new URLSearchParams({
          rpcids: tpl.rpcId,
          'f.sid': wiz.fsid,
          bl: wiz.bl,
          rt: 'c',
        });
        const body = new URLSearchParams({
          'f.req': tpl.freqTpl.split('{{ID}}').join(id),
          at: wiz.at,
        });
        const base = wiz.eptZe.endsWith('/') ? wiz.eptZe : wiz.eptZe + '/';
        const res = await origFetch(`${base}data/batchexecute?${q.toString()}`, {
          method: 'POST',
          credentials: 'include',
          headers: { 'content-type': 'application/x-www-form-urlencoded;charset=UTF-8' },
          body: body.toString(),
        });
        if (res.ok) {
          const text = await res.text();
          parseGoogleEnvelope(text, id);
        } else if (res.status === 429) {
          replayedIds.delete(id);
          break; // Back off immediately on rate-limit
        } else if (res.status >= 500) {
          replayedIds.delete(id);
        }
      } catch (_) {
        replayedIds.delete(id);
      }
      await new Promise((r) => setTimeout(r, 420));
    }
  }

  function extractBodyString(body) {
    if (typeof body === 'string') return body;
    if (body instanceof URLSearchParams) return body.toString();
    return '';
  }

  // Passive fetch hook
  const origFetch = window.fetch.bind(window);
  window.fetch = async function (...args) {
    const req = args[0];
    const init = args[1] || {};
    const url = typeof req === 'string' ? req : (req instanceof URL ? req.href : (req && req.url) || '');
    let hintId = null;
    if (NET_TARGET.test(url)) {
      let bodyStr = extractBodyString(init.body);
      if (!bodyStr && typeof Request !== 'undefined' && req instanceof Request && req.body) {
        try {
          bodyStr = await req.clone().text();
        } catch (_) {}
      }
      if (bodyStr) hintId = maybeLearnTemplate(url, bodyStr);
    }
    const res = await origFetch(...args);
    if (NET_TARGET.test(url) && res && typeof res.clone === 'function') {
      try {
        const cl = Number(res.headers?.get?.('content-length') || 0);
        if (!cl || cl <= 2000000) {
          res.clone().text().then((t) => {
            if (t && t.length <= 2000000) parseGoogleEnvelope(t, hintId);
          }).catch(() => {});
        }
      } catch (_) {}
    }
    return res;
  };

  // Passive XHR hook
  const origXhrOpen = XMLHttpRequest.prototype.open;
  const origXhrSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    this.__ccUrl = String(url || '');
    return origXhrOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function (body) {
    const url = this.__ccUrl || '';
    if (NET_TARGET.test(url)) {
      const bodyStr = extractBodyString(body);
      const hintId = bodyStr ? maybeLearnTemplate(url, bodyStr) : null;
      this.addEventListener('load', () => {
        try {
          if (this.responseType === '' || this.responseType === 'text') {
            parseGoogleEnvelope(this.responseText, hintId);
          }
        } catch (_) {}
      }, { once: true });
    }
    return origXhrSend.call(this, body);
  };

  // -------------------------------------------------------------------------
  // 4. Opt-In Zero-Disk Blob / Anchor / Clipboard Trap (only when armed)
  // -------------------------------------------------------------------------
  const origCreateObjectURL = URL.createObjectURL.bind(URL);
  const origRevokeObjectURL = URL.revokeObjectURL.bind(URL);
  URL.createObjectURL = function (obj) {
    const url = origCreateObjectURL(obj);
    if (activeBlobTrap && obj instanceof Blob) {
      blobRegistry.set(url, obj);
      if (blobRegistry.size > 40) {
        const firstKey = blobRegistry.keys().next().value;
        blobRegistry.delete(firstKey);
      }
    }
    return url;
  };
  URL.revokeObjectURL = function (url) {
    if (typeof url === 'string') {
      blobRegistry.delete(url);
    }
    return origRevokeObjectURL(url);
  };

  const origAnchorClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    if (activeBlobTrap && (this.download || (this.href && this.href.startsWith('blob:')))) {
      const trap = consumeActiveBlobTrap();
      if (trap) {
        const filename = this.download || trap.filenameHint || 'artifact.txt';
        const href = this.href || '';
        const blob = blobRegistry.get(href);
        const reader = blob
          ? blob.text()
          : origFetch(href, { credentials: 'include' }).then((r) => r.text());
        reader
          .then((text) => trap.resolve({ filename, text }))
          .catch(() => trap.resolve(null));
        return; // Suppress disk download while trap is armed
      }
    }
    return origAnchorClick.call(this);
  };

  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    const origWriteText = navigator.clipboard.writeText.bind(navigator.clipboard);
    navigator.clipboard.writeText = function (text) {
      if (activeBlobTrap) {
        const trap = consumeActiveBlobTrap();
        if (trap) {
          trap.resolve({ filename: trap.filenameHint || 'canvas.md', text: String(text || '') });
          return Promise.resolve();
        }
      }
      return origWriteText(text);
    };
  }

  // -------------------------------------------------------------------------
  // Bridge Listener (ISOLATED content.js -> MAIN hook)
  // -------------------------------------------------------------------------
  window.addEventListener('message', (ev) => {
    if (ev.source !== window || ev.origin !== window.location.origin || !ev.data || ev.data.__cc_channel !== CHANNEL || ev.data.dir !== 'iso->main') return;
    const { type, payload, reqId } = ev.data;

    if (type === 'CC_GET_MONACO') {
      postToIsolated('CC_MONACO_MODELS', { reqId, models: readAllMonacoModels() });
    } else if (type === 'CC_SET_MONACO') {
      let ok = false;
      let reason = 'monaco_unavailable';
      try {
        const models = window.monaco?.editor?.getModels?.() || [];
        if (models.length > 0 && typeof payload?.content === 'string') {
          const targetUri = typeof payload.targetUri === 'string' ? payload.targetUri : '';
          let targetModel = targetUri
            ? models.find((m) => (m?.uri ? m.uri.toString() : '') === targetUri)
            : null;
          if (!targetModel) targetModel = models[models.length - 1];
          if (targetModel && typeof targetModel.pushEditOperations === 'function' && typeof targetModel.getFullModelRange === 'function') {
            targetModel.pushEditOperations(
              [],
              [{ range: targetModel.getFullModelRange(), text: payload.content }],
              () => null
            );
            ok = true;
            reason = 'ok';
          } else {
            reason = 'monaco_model_missing_edit_api';
          }
        } else if (models.length === 0) {
          reason = 'no_monaco_models';
        } else {
          reason = 'invalid_content';
        }
      } catch (err) {
        reason = String(err?.message || err);
      }
      postToIsolated('CC_SET_MONACO_RESULT', { reqId, ok, reason });
    } else if (type === 'CC_HYDRATE_TPLS' && Array.isArray(payload)) {
      for (const tpl of payload) {
        if (tpl && tpl.build && tpl.kind && tpl.rpcId && tpl.freqTpl) {
          learnedTemplates[`${tpl.build}:${tpl.kind}`] = tpl;
        }
      }
    } else if (type === 'CC_REPLAY_IDS') {
      replayUnopenedIds(payload?.items || []);
    } else if (type === 'CC_ARM_BLOB_TRAP') {
      const timeoutMs = Number(payload?.timeoutMs || 3500);
      // Resolve and clean up any previously armed trap before arming a new one
      const prevTrap = consumeActiveBlobTrap();
      if (prevTrap) prevTrap.resolve(null);
      new Promise((resolve) => {
        const trap = { resolve, filenameHint: payload?.filenameHint || '', timer: null };
        activeBlobTrap = trap;
        trap.timer = setTimeout(() => {
          if (activeBlobTrap === trap) {
            activeBlobTrap = null;
            trap.timer = null;
            resolve(null);
          }
        }, timeoutMs);
      }).then((result) => {
        postToIsolated('CC_BLOB_TRAP_RESULT', { reqId, result });
      });
    }
  });

  // Notify isolated script that MAIN hook is ready + send current build label
  postToIsolated('CC_MAIN_READY', getWizMeta());
})();
