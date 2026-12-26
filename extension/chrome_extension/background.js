// Background service worker for Chat Context Sync & Context Drawer (v2.2.0)
// Auto-discovers active local server port (scans 8767..8772, fallback 8765..8766)

const CANDIDATE_PORTS = [8767, 8768, 8769, 8770, 8771, 8772, 8765, 8766];
const BASE_URL_CACHE_TTL_MS = 45_000;
const NATIVE_HOST_NAME = 'com.jarrod.chatcontext';

const AI_TAB_URL_RE = /^https:\/\/(gemini\.google\.com|claude\.ai|chatgpt\.com|chat\.openai\.com|notebooklm\.google\.com|notebook\.google\.com|(www\.)?perplexity\.ai|grok\.com|chat\.deepseek\.com|chat\.mistral\.ai|aistudio\.google\.com|copilot\.microsoft\.com|poe\.com|chat\.qwen\.ai|kimi\.moonshot\.cn|(www\.)?kimi\.com|kimi\.ai|(www\.)?meta\.ai|huggingface\.co\/chat|duck\.ai)\//;
const TRACKING_QUERY_PARAMS = new Set(['google_abuse', 'fbclid', 'gclid', 'sxsrf', 'sca_esv', 'screen_view_count', 'pli', 'pageid']);
const MAX_ARTIFACT_CONTENT_CHARS = 512 * 1024;
const MAX_ARTIFACT_TITLE_CHARS = 300;

function _sanitizeUrl(rawUrl) {
  const s = String(rawUrl || '').trim();
  if (!s) return '';
  try {
    const u = new URL(s);
    for (const k of [...u.searchParams.keys()]) {
      const kl = k.toLowerCase();
      if (kl.startsWith('utm_') || TRACKING_QUERY_PARAMS.has(kl)) {
        u.searchParams.delete(k);
      }
    }
    return u.toString();
  } catch (_) {
    return s;
  }
}

const _storageQueues = new Map();
function enqueueStorageTask(key, taskFn) {
  const prev = _storageQueues.get(key) || Promise.resolve();
  const next = prev.catch(() => {}).then(taskFn);
  _storageQueues.set(key, next);
  next.finally(() => {
    if (_storageQueues.get(key) === next) {
      _storageQueues.delete(key);
    }
  }).catch(() => {});
  return next;
}

function getArtifactSessionKey(tabId) {
  return `artifactFrames_${tabId}`;
}

async function reportActiveTab(url, title = '') {
  if (!url || !AI_TAB_URL_RE.test(url)) return;
  const cleanUrl = _sanitizeUrl(url);
  const key = cleanUrl + '||' + (title || '');
  try {
    const stored = await chrome.storage?.session?.get(['lastActiveTabKey']);
    if (stored?.lastActiveTabKey === key) return;
    await chrome.storage?.session?.set({ lastActiveTabKey: key });
  } catch (err) {
    console.warn('[chat-context] reportActiveTab session cache failed:', err?.message || err);
  }
  apiFetch('/api/active-tab', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url: cleanUrl, title: title || '' })
  }, 3000).catch(() => {});
}

let _openTabsTimer = null;
let _lastOpenTabsPostAt = 0;
let _lastOpenTabsCheckAt = 0;
const OPEN_TABS_FORCE_SYNC_MS = 60_000;
const OPEN_TABS_EMPTY_CHECK_MS = 15_000;

function scheduleOpenTabsReport(delayMs = 500, force = false) {
  if (_openTabsTimer) clearTimeout(_openTabsTimer);
  _openTabsTimer = setTimeout(() => {
    _openTabsTimer = null;
    reportOpenChatTabs(force).catch(() => {});
  }, delayMs);
}

async function reportOpenChatTabs(force = false) {
  try {
    const allTabs = await chrome.tabs.query({});
    const groupMeta = new Map();
    if (chrome.tabGroups?.query) {
      const allGroups = await chrome.tabGroups.query({}).catch(() => []);
      for (const g of allGroups) {
        if (g && typeof g.id === 'number') {
          groupMeta.set(g.id, {
            title: String(g.title || '').slice(0, 60),
            color: String(g.color || '').toLowerCase(),
            collapsed: !!g.collapsed,
          });
        }
      }
    }
    const tabs = allTabs
      .map((t) => ({ t, u: String(t.url || t.pendingUrl || '').trim() }))
      .filter(({ t, u }) => t.id && u && /^https?:\/\//i.test(u))
      .map(({ t, u }) => {
        const gid = typeof t.groupId === 'number' ? t.groupId : -1;
        const gm = gid >= 0 ? groupMeta.get(gid) : null;
        return {
          tab_id: t.id,
          window_id: t.windowId,
          index: typeof t.index === 'number' ? t.index : 0,
          title: t.title || '',
          url: u,
          active: !!t.active,
          discarded: !!t.discarded,
          status: t.status || '',
          group_id: gid,
          group_title: gm ? gm.title : '',
          group_color: gm ? gm.color : '',
          group_collapsed: gm ? gm.collapsed : false,
          is_ai: AI_TAB_URL_RE.test(u),
          is_ai_chat: AI_TAB_URL_RE.test(u),
        };
      });
    const sig = JSON.stringify(tabs.map((t) => [t.tab_id, t.window_id, t.index, t.active, t.discarded, t.status, t.group_id, t.group_title, t.group_color, t.group_collapsed, t.title, t.url]));
    const stale = (Date.now() - _lastOpenTabsPostAt) >= OPEN_TABS_FORCE_SYNC_MS;
    if (!force && !stale) {
      const stored = await chrome.storage?.session?.get(['lastOpenTabsSig']).catch(() => ({}));
      if (stored?.lastOpenTabsSig === sig) return;
    }
    const res = await apiFetch('/api/open-tabs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tabs }),
    }, 3000);
    if (res && res.ok) {
      _lastOpenTabsPostAt = Date.now();
      await chrome.storage?.session?.set({ lastOpenTabsSig: sig }).catch(() => {});
    }
  } catch (err) {
    console.warn('[chat-context] reportOpenChatTabs failed:', err?.message || err);
  }
}

async function ensureOpenTabsSynced() {
  if (await _isServerOffline()) return;
  const now = Date.now();
  if ((now - _lastOpenTabsCheckAt) < OPEN_TABS_EMPTY_CHECK_MS) return;
  _lastOpenTabsCheckAt = now;
  try {
    const r = await apiFetch('/api/open-tabs', { skipPortProbe: true }, 3000);
    if (!r.ok) return;
    const d = await r.json().catch(() => ({}));
    if (!d || !Number(d.updated_at)) {
      await reportOpenChatTabs(true);
    }
  } catch (_) {}
}

let _cachedApiToken = undefined;
async function getApiToken() {
  if (_cachedApiToken !== undefined) return _cachedApiToken;
  try {
    const stored = await chrome.storage?.local?.get(['apiToken', 'chat_ctx_api_token', 'authToken']);
    const tok = stored?.apiToken || stored?.chat_ctx_api_token || stored?.authToken || '';
    _cachedApiToken = typeof tok === 'string' && tok.trim() ? tok.trim() : null;
  } catch (e) {
    _cachedApiToken = null;
  }
  return _cachedApiToken;
}

try {
  chrome.storage?.onChanged?.addListener((changes, areaName) => {
    if (areaName === 'local' && (changes.apiToken || changes.chat_ctx_api_token || changes.authToken)) {
      _cachedApiToken = undefined;
    }
  });
} catch (e) {}

const _activeSearchControllers = new Map();

async function fetchWithTimeout(url, opts = {}, timeoutMs = 12000) {
  const ctrl = new AbortController();
  let timedOut = false;
  const externalSignal = opts.signal;
  const onExternalAbort = () => ctrl.abort();
  if (externalSignal) {
    if (externalSignal.aborted) ctrl.abort();
    else externalSignal.addEventListener('abort', onExternalAbort, { once: true });
  }
  const timer = setTimeout(() => {
    timedOut = true;
    ctrl.abort();
  }, timeoutMs);
  try {
    return await fetch(url, { ...opts, signal: ctrl.signal });
  } catch (err) {
    if (err && err.name === 'AbortError') {
      if (!timedOut && externalSignal?.aborted) {
        const cancelErr = new Error('Search superseded');
        cancelErr.name = 'AbortError';
        cancelErr.isSuperseded = true;
        throw cancelErr;
      }
      const secs = Math.max(1, Math.round(timeoutMs / 1000));
      const timeoutErr = new Error(`Timeout after ${secs}s`);
      timeoutErr.name = 'AbortError';
      timeoutErr.isTimeout = true;
      timeoutErr.status = 408;
      throw timeoutErr;
    }
    throw err;
  } finally {
    clearTimeout(timer);
    if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort);
  }
}

function isNetworkFailure(err) {
  if (!err) return false;
  if (err.name === 'AbortError' || err.isTimeout) return false;
  if (err instanceof TypeError || err.name === 'TypeError') return true;
  const msg = String(err.message || '');
  return /failed to fetch|networkerror|err_connection_refused|connection refused|load failed/i.test(msg);
}

function formatHttpError(status, statusText, bodyText) {
  let detail = '';
  if (bodyText) {
    try {
      const parsed = JSON.parse(bodyText);
      const raw = parsed?.detail ?? parsed?.error ?? parsed?.message;
      if (typeof raw === 'string') detail = raw.trim();
      else if (raw !== undefined) detail = JSON.stringify(raw);
    } catch (e) {
      detail = String(bodyText).trim();
    }
  }
  if (detail.length > 200) detail = detail.slice(0, 200) + '…';
  if (status === 401) {
    return detail ? `HTTP 401: ${detail}` : 'HTTP 401: Auth required';
  }
  if (detail) return `HTTP ${status}: ${detail}`;
  return statusText ? `HTTP ${status}: ${statusText}` : `HTTP ${status}`;
}

async function createHttpError(res) {
  const bodyText = await res.text().catch(() => '');
  const err = new Error(formatHttpError(res.status, res.statusText, bodyText));
  err.status = res.status;
  return err;
}

function makeErrorResponse(err) {
  const isSuperseded = !!(err && err.isSuperseded);
  const isTimeout = !isSuperseded && !!(err && (err.name === 'AbortError' || err.isTimeout));
  const status = typeof err?.status === 'number' ? err.status : (isTimeout ? 408 : 0);
  let message = err?.message ? String(err.message) : 'Unknown error';
  if (isNetworkFailure(err)) {
    message = 'Server offline (connection refused)';
  }
  const resp = { ok: false, success: false, error: message, status };
  if (isSuperseded) resp.superseded = true;
  return resp;
}

try {
  chrome.tabs?.onActivated?.addListener(({ tabId }) => {
    chrome.tabs.get(tabId, (tab) => {
      if (!chrome.runtime.lastError && tab?.url) {
        reportActiveTab(tab.url, tab.title || '');
      }
    });
    scheduleOpenTabsReport(200);
  });
  chrome.tabs?.onUpdated?.addListener((tabId, changeInfo, tab) => {
    const u = changeInfo.url || tab?.url || '';
    if (changeInfo.url && AI_TAB_URL_RE.test(changeInfo.url)) {
      chrome.tabs.sendMessage(tabId, { action: 'ROUTE_CHANGED', url: changeInfo.url }).catch(() => {});
    }
    if (tab?.active && (changeInfo.url || changeInfo.title) && AI_TAB_URL_RE.test(u)) {
      reportActiveTab(u, changeInfo.title || tab?.title || '');
    }
    if (changeInfo.url || changeInfo.title || changeInfo.status === 'complete') {
      scheduleOpenTabsReport(400);
    }
  });
  chrome.tabs?.onRemoved?.addListener((tabId) => {
    const key = getArtifactSessionKey(tabId);
    enqueueStorageTask(key, async () => {
      await chrome.storage?.session?.remove([key]);
    }).catch(() => {});
    scheduleOpenTabsReport(200);
  });
  chrome.tabGroups?.onCreated?.addListener(() => scheduleOpenTabsReport(300));
  chrome.tabGroups?.onUpdated?.addListener(() => scheduleOpenTabsReport(300));
  chrome.tabGroups?.onRemoved?.addListener(() => scheduleOpenTabsReport(300));
  chrome.windows?.onCreated?.addListener(() => scheduleOpenTabsReport(300));
  chrome.windows?.onRemoved?.addListener(() => scheduleOpenTabsReport(300));
  chrome.tabs?.onCreated?.addListener(() => scheduleOpenTabsReport(300));
  chrome.tabs?.onMoved?.addListener(() => scheduleOpenTabsReport(300));
  chrome.tabs?.onAttached?.addListener(() => scheduleOpenTabsReport(300));
  chrome.tabs?.onDetached?.addListener(() => scheduleOpenTabsReport(300));
} catch (e) {}

let activeBaseUrl = 'http://127.0.0.1:8767';
let activeBaseUrlVerifiedAt = 0;
let _baseUrlInFlight = null;
let _baseUrlInFlightForce = false;

let _lastStatusProbe = null;

async function checkPort(port) {
  try {
    const res = await fetchWithTimeout('http://127.0.0.1:' + port + '/api/status', {}, 1500);
    if (res.ok) {
      const data = await res.json();
      if (data && ('rev' in data || 'state' in data)) {
        _lastStatusProbe = { url: 'http://127.0.0.1:' + port, data, ts: Date.now() };
        return true;
      }
    }
  } catch (e) {}
  return false;
}

async function getBaseUrl(forceRefresh = false) {
  const now = Date.now();
  if (!forceRefresh && activeBaseUrl && (now - activeBaseUrlVerifiedAt) < BASE_URL_CACHE_TTL_MS) {
    return activeBaseUrl;
  }
  if (_baseUrlInFlight && (!forceRefresh || _baseUrlInFlightForce)) {
    return _baseUrlInFlight;
  }

  const run = (async () => {
    if (!forceRefresh) {
      try {
        const stored = await chrome.storage?.session?.get(['activeBaseUrl', 'activeBaseUrlVerifiedAt']);
        if (stored?.activeBaseUrl) {
          activeBaseUrl = stored.activeBaseUrl;
          if (typeof stored.activeBaseUrlVerifiedAt === 'number' && (Date.now() - stored.activeBaseUrlVerifiedAt) < BASE_URL_CACHE_TTL_MS) {
            activeBaseUrlVerifiedAt = stored.activeBaseUrlVerifiedAt;
            return activeBaseUrl;
          }
        }
      } catch (e) {}
      if (activeBaseUrl) {
        try {
          const currentPort = parseInt(new URL(activeBaseUrl).port, 10);
          if (Number.isFinite(currentPort) && await checkPort(currentPort)) {
            activeBaseUrlVerifiedAt = Date.now();
            try { await chrome.storage?.session?.set({ activeBaseUrl, activeBaseUrlVerifiedAt }); } catch (_) {}
            return activeBaseUrl;
          }
        } catch (e) {}
      }
    }

    // Probe all candidate ports in parallel (max ~1.2s total instead of 8 * 1.5s = 12s serial)
    const probes = await Promise.all(CANDIDATE_PORTS.map(async (port) => ((await checkPort(port)) ? port : null)));
    const foundPort = probes.find((p) => p !== null);
    if (foundPort) {
      activeBaseUrl = 'http://127.0.0.1:' + foundPort;
      activeBaseUrlVerifiedAt = Date.now();
      try { await chrome.storage?.session?.set({ activeBaseUrl, activeBaseUrlVerifiedAt }); } catch (_) {}
      return activeBaseUrl;
    }
    activeBaseUrlVerifiedAt = 0;
    try { await chrome.storage?.session?.set({ activeBaseUrlVerifiedAt: 0 }); } catch (_) {}
    return activeBaseUrl;
  })();

  _baseUrlInFlight = run;
  _baseUrlInFlightForce = !!forceRefresh;
  try {
    return await run;
  } finally {
    if (_baseUrlInFlight === run) {
      _baseUrlInFlight = null;
      _baseUrlInFlightForce = false;
    }
  }
}

async function apiFetch(path, opts = {}, timeoutMs = 12000) {
  const { skipPortProbe = false, ...restOpts } = opts || {};
  const baseUrl = await getBaseUrl(false);
  const token = await getApiToken();
  const headers = { ...(restOpts.headers || {}) };
  if (token && !headers.Authorization && !headers.authorization) {
    headers.Authorization = `Bearer ${token}`;
  }
  const fetchOpts = { ...restOpts, headers };

  try {
    const res = await fetchWithTimeout(baseUrl + path, fetchOpts, timeoutMs);
    activeBaseUrlVerifiedAt = Date.now();
    chrome.storage?.session?.set({ activeBaseUrl, activeBaseUrlVerifiedAt })?.catch?.(() => {});
    return res;
  } catch (err) {
    // Do NOT treat AbortError (request timeout) as a dead server port.
    if (err && (err.name === 'AbortError' || err.isTimeout)) {
      throw err;
    }
    if (!skipPortProbe && isNetworkFailure(err)) {
      activeBaseUrlVerifiedAt = 0;
      chrome.storage?.session?.set({ activeBaseUrlVerifiedAt: 0 })?.catch?.(() => {});
      const newUrl = await getBaseUrl(true);
      if (newUrl && newUrl !== baseUrl) {
        const retryRes = await fetchWithTimeout(newUrl + path, fetchOpts, timeoutMs);
        activeBaseUrlVerifiedAt = Date.now();
        chrome.storage?.session?.set({ activeBaseUrl, activeBaseUrlVerifiedAt })?.catch?.(() => {});
        return retryRes;
      }
    }
    throw err;
  }
}

function wakeNativeServer() {
  return new Promise((resolve) => {
    try {
      if (!chrome.runtime?.sendNativeMessage) {
        resolve({ ok: false, error: 'nativeMessaging unavailable' });
        return;
      }
      chrome.runtime.sendNativeMessage(NATIVE_HOST_NAME, { action: 'wake' }, (resp) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          resolve(resp || { ok: true });
        }
      });
    } catch (e) {
      resolve({ ok: false, error: e.message });
    }
  });
}

function buildSearchQuery(request) {
  const k = encodeURIComponent(request.k || 25);
  const offset = request.offset ? ('&offset=' + encodeURIComponent(request.offset)) : '';
  const sort = encodeURIComponent(request.sort || 'relevance');
  const mode = encodeURIComponent(request.mode || 'hybrid');
  const group_by = encodeURIComponent(request.group_by || 'chat');
  const must_contain = encodeURIComponent(request.must_contain || '');
  const min_score = encodeURIComponent(request.min_score || 0);
  const topic_id = request.topic_id ? ('&topic_id=' + encodeURIComponent(request.topic_id)) : '';
  const source = request.source ? ('&source=' + encodeURIComponent(request.source)) : '';
  const workspace = request.workspace ? ('&workspace=' + encodeURIComponent(request.workspace)) : '';
  const rerank = request.rerank ? '&rerank=true' : '';
  const include_weak = request.include_weak ? '&include_weak=true' : '';
  const role = request.role ? ('&role=' + encodeURIComponent(request.role)) : '';
  const since = request.since ? ('&since=' + encodeURIComponent(request.since)) : '';
  return '?q=' + encodeURIComponent(request.query || '') + '&k=' + k + offset + '&sort=' + sort + '&mode=' + mode + '&group_by=' + group_by + '&must_contain=' + must_contain + '&min_score=' + min_score + topic_id + source + workspace + rerank + include_weak + role + since;
}

// --- Optional Auto-Scribe (Web & Forums) Helpers ---
const DEFAULT_SCRIBE_SETTINGS = {
  enabled: false,
  captureMode: 'all',
  minChars: 30,
  debounceMs: 300,
  showIndicator: true,
  ignoredDomains: ['mail.google.com', 'docs.google.com']
};

async function fetchScribeSettingsFromServer() {
  try {
    const res = await apiFetch('/api/scribe/settings', {}, 1200);
    if (!res.ok) return null;
    const data = await res.json();
    return (data && data.settings && typeof data.settings === 'object') ? data.settings : null;
  } catch (_) {
    return null;
  }
}

async function getScribeSettings(syncServer = false) {
  let res = null;
  try {
    res = await chrome.storage.local.get(['cc_autoscribe_settings']);
  } catch (_) {
    res = null;
  }
  const local = (!res || !res.cc_autoscribe_settings)
    ? { ...DEFAULT_SCRIBE_SETTINGS, updatedAt: 0 }
    : { ...DEFAULT_SCRIBE_SETTINGS, ...res.cc_autoscribe_settings };
  if (syncServer) {
    const srv = await fetchScribeSettingsFromServer();
    if (srv && Number(srv.updatedAt || 0) > Number(local.updatedAt || 0)) {
      return await enqueueStorageTask('cc_autoscribe_settings', async () => {
        const latestRes = await chrome.storage.local.get(['cc_autoscribe_settings']).catch(() => null);
        const latestLocal = (!latestRes || !latestRes.cc_autoscribe_settings)
          ? { ...DEFAULT_SCRIBE_SETTINGS, updatedAt: 0 }
          : { ...DEFAULT_SCRIBE_SETTINGS, ...latestRes.cc_autoscribe_settings };
        if (Number(srv.updatedAt || 0) > Number(latestLocal.updatedAt || 0)) {
          const merged = { ...DEFAULT_SCRIBE_SETTINGS, ...srv };
          await chrome.storage.local.set({ cc_autoscribe_settings: merged });
          return merged;
        }
        return latestLocal;
      });
    }
  }
  return local;
}

async function postScribeToServer(path, body) {
  try {
    const res = await apiFetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    if (!res.ok) return { ok: false, status: res.status };
    return await res.json();
  } catch (err) {
    return { ok: false, error: err?.message || 'offline' };
  }
}

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (!sender || sender.id !== chrome.runtime.id) return false;
  if (!request || typeof request !== 'object') return false;

  if (request.action === 'ARTIFACT_FRAME_DATA') {
    const tabId = sender?.tab?.id;
    if (!tabId || !request.artifact) {
      sendResponse({ ok: true, success: true });
      return false;
    }
    const rawArt = request.artifact;
    const rawContent = typeof rawArt.content === 'string' ? rawArt.content : String(rawArt.content || '');
    const truncated = !!rawArt.truncated || rawContent.length > MAX_ARTIFACT_CONTENT_CHARS;
    const artifact = {
      ...rawArt,
      title: String(rawArt.title || '').slice(0, MAX_ARTIFACT_TITLE_CHARS),
      url: _sanitizeUrl(rawArt.url || '').slice(0, 2000),
      content: truncated ? rawContent.slice(0, MAX_ARTIFACT_CONTENT_CHARS) : rawContent,
      truncated,
    };
    const key = getArtifactSessionKey(tabId);
    enqueueStorageTask(key, async () => {
      const stored = await chrome.storage?.session?.get([key]).catch(() => ({}));
      const list = Array.isArray(stored?.[key]) ? stored[key] : [];
      const idx = list.findIndex((a) => a.url === artifact.url || a.title === artifact.title);
      if (idx >= 0) list[idx] = artifact;
      else list.push(artifact);
      await chrome.storage?.session?.set({ [key]: list.slice(-12) });
    })
      .then(() => sendResponse({ ok: true, success: true }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_ARTIFACT_FRAMES') {
    const tabId = sender?.tab?.id;
    if (!tabId) {
      sendResponse({ ok: true, success: true, artifacts: [] });
      return false;
    }
    const key = getArtifactSessionKey(tabId);
    enqueueStorageTask(key, async () => {
      const stored = await chrome.storage?.session?.get([key]).catch(() => ({}));
      return Array.isArray(stored?.[key]) ? stored[key] : [];
    })
      .then((artifacts) => sendResponse({ ok: true, success: true, artifacts }))
      .catch(() => sendResponse({ ok: true, success: true, artifacts: [] }));
    return true;
  }

  if (request.action === 'ACTIVE_TAB_PING') {
    const pingUrl = request.url || sender?.tab?.url || '';
    reportActiveTab(pingUrl, request.title || sender?.tab?.title || '');
    if (pingUrl.startsWith('https://gemini.google.com/')) {
      pollPendingCanvasPatches().catch(() => {});
    }
    pollPendingDomRequests().catch(() => {});
    sendResponse({ ok: true, success: true });
    return false;
  }

  if (request.action === 'SAVE_DOM_SNAPSHOT') {
    apiFetch('/api/dom-snapshot/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request.payload || {}),
    }, 6000)
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        sendResponse(res.ok ? data : { ok: false, error: data?.detail || `HTTP ${res.status}` });
      })
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_BASE_URL') {
    getBaseUrl()
      .then((url) => sendResponse({ ok: true, success: true, url }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_SERVER_STATUS') {
    const _probeStatus = async (skipProbe) => {
      const url = skipProbe && activeBaseUrl ? activeBaseUrl : await getBaseUrl(true);
      const targetUrl = activeBaseUrl || url;
      if (_lastStatusProbe && _lastStatusProbe.url === targetUrl && (Date.now() - _lastStatusProbe.ts) < 3000) {
        return { ok: true, online: true, url: targetUrl, data: _lastStatusProbe.data };
      }
      const res = await apiFetch('/api/status', { skipPortProbe: !!skipProbe }, 1800);
      if (!res.ok) return { ok: false, online: false, url: targetUrl };
      const data = await res.json().catch(() => ({}));
      return { ok: true, online: true, url: targetUrl, data };
    };
    _probeStatus(!!activeBaseUrl)
      .then(async (r) => (r.ok ? r : await _probeStatus(false)))
      .then((r) => sendResponse(r))
      .catch(() => sendResponse({ ok: false, online: false, url: activeBaseUrl }));
    return true;
  }

  if (request.action === 'GET_OPEN_AI_TABS') {
    chrome.tabs.query({}, (allTabs) => {
      if (chrome.runtime.lastError || !Array.isArray(allTabs)) {
        sendResponse({ ok: false, tabs: [], error: chrome.runtime.lastError?.message || 'Could not read tabs.' });
        return;
      }
      const tabs = allTabs
        .filter((t) => t.id && t.url && AI_TAB_URL_RE.test(t.url))
        .map((t) => ({ id: t.id, windowId: t.windowId, title: t.title || '', url: t.url, active: !!t.active }));
      sendResponse({ ok: true, tabs });
    });
    return true;
  }

  if (request.action === 'OPEN_DASHBOARD') {
    const rawPath = typeof request.path === 'string' && request.path.startsWith('/') ? request.path : '/';
    const useNewTab = request.newTab !== false;
    const openTarget = (target) => {
      const cb = () => {
        if (chrome.runtime.lastError) {
          sendResponse({ ok: false, success: false, error: chrome.runtime.lastError.message, url: target });
        } else {
          sendResponse({ ok: true, success: true, url: target });
        }
      };
      if (!useNewTab && sender && sender.tab && sender.tab.id) {
        chrome.tabs.update(sender.tab.id, { url: target }, cb);
      } else {
        chrome.tabs.create({ url: target }, cb);
      }
    };
    getBaseUrl()
      .then((url) => openTarget((url || 'http://127.0.0.1:8767').replace(/\/+$/, '') + rawPath))
      .catch(() => openTarget('http://127.0.0.1:8767' + rawPath));
    return true;
  }

  if (request.action === 'WAKE_SERVER') {
    wakeNativeServer()
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'SYNC_CHAT') {
    apiFetch('/api/ingest/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request.payload)
    }, 25000)
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'CENSOR_CHAT') {
    apiFetch('/api/chat/censor', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request.payload || {})
    })
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'CHECK_CENSORED') {
    const url = encodeURIComponent(request.url || '');
    const chatId = encodeURIComponent(request.chat_id || '');
    apiFetch('/api/chat/is-censored?url=' + url + '&chat_id=' + chatId)
      .then(async (r) => (r.ok ? r.json() : { censored: false }))
      .then((data) => sendResponse({ ok: true, success: true, censored: !!data.censored }))
      .catch((err) => sendResponse({ ...makeErrorResponse(err), censored: false }));
    return true;
  }

  if (request.action === 'SEARCH_CHATS') {
    const path = '/api/search' + buildSearchQuery(request);
    const scopeKey = sender?.tab?.id ?? 'popup';
    if (!request.offset) {
      const prev = _activeSearchControllers.get(scopeKey);
      if (prev) {
        try { prev.abort(); } catch (e) {}
      }
      _activeSearchControllers.set(scopeKey, new AbortController());
    }
    const activeCtrl = !request.offset ? _activeSearchControllers.get(scopeKey) : null;
    const searchOpts = activeCtrl ? { signal: activeCtrl.signal } : {};
    apiFetch(path, searchOpts)
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        const headerDegraded = r.headers?.get('X-Search-Degraded') || null;
        const headerTotal = r.headers?.get('X-Total-Count');
        const data = await r.json();
        const degraded = (!Array.isArray(data) && data?.degraded) ? data.degraded : headerDegraded;
        const total_count = (!Array.isArray(data) && typeof data?.total_count === 'number')
          ? data.total_count
          : (headerTotal !== null && headerTotal !== '' && !Number.isNaN(Number(headerTotal)) ? Number(headerTotal) : undefined);
        return { data, degraded, total_count };
      })
      .then(({ data, degraded, total_count }) => sendResponse({ ok: true, success: true, data, degraded, total_count }))
      .catch((err) => sendResponse(makeErrorResponse(err)))
      .finally(() => {
        if (activeCtrl && _activeSearchControllers.get(scopeKey) === activeCtrl) {
          _activeSearchControllers.delete(scopeKey);
        }
      });
    return true;
  }

  if (request.action === 'GET_ORGANIZE_STAMP') {
    apiFetch('/api/organize/stamp')
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'SAVE_ORGANIZE_ANNOTATION') {
    apiFetch('/api/organize/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request.payload || {})
    })
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_RELATED') {
    apiFetch('/api/related_live', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request.payload || {})
    })
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_CHAT_DETAIL') {
    apiFetch('/api/chat/' + encodeURIComponent(request.chat_id || ''))
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_PACK') {
    apiFetch('/api/pack', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request.payload || {})
    })
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.text();
      })
      .then((text) => sendResponse({ ok: true, success: true, text }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'CONTINUE_CHAT') {
    const chatId = request.chat_id || '';
    const bodyPayload = {
      chat_id: chatId,
      engine: request.engine || 'paragon',
      token_budget: Number(request.token_budget) || 1500,
      include_related_sessions: request.include_related_sessions === true,
      compact: request.compact !== false,
    };
    apiFetch('/api/continue', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(bodyPayload)
    }, 20000)
      .then(async (r) => {
        if (r.status === 405) {
          const fallback = await apiFetch(
            '/api/continue?engine=' + encodeURIComponent(bodyPayload.engine)
            + '&compact=' + (bodyPayload.compact ? 'true' : 'false')
            + '&token_budget=' + encodeURIComponent(String(bodyPayload.token_budget))
            + '&chat_name=' + encodeURIComponent(chatId),
            {},
            20000
          );
          if (!fallback.ok) throw await createHttpError(fallback);
          return fallback.json();
        }
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_RECENT_CANVASES') {
    apiFetch('/api/canvases/query', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        k: request.k || 40,
        q: request.q || '',
        sort: request.sort || 'related',
        chat_url: request.chat_url || '',
        context_text: request.context_text || '',
      }),
    })
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_STATUS') {
    apiFetch('/api/status')
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_TOPICS_TREE') {
    apiFetch('/api/tree')
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'RECLUSTER_TOPICS') {
    apiFetch('/api/topics/recluster', { method: 'POST' }, 180000)
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'SAVE_CHAT_ARTIFACTS') {
    const cid = String(request.chat_id || '').trim();
    const files = Array.isArray(request.served_files) ? request.served_files : [];
    if (!cid || files.length === 0) {
      sendResponse({ ok: false, success: false });
      return false;
    }
    apiFetch(`/api/chat/${encodeURIComponent(cid)}/served-files`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ served_files: files })
    })
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, served_files: data.served_files || [] }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_CANVAS_FULL') {
    const cvId = String(request.canvas_id || '').trim();
    if (!cvId) {
      sendResponse({ ok: false, success: false, error: 'Missing canvas_id' });
      return false;
    }
    apiFetch(`/api/canvas/${encodeURIComponent(cvId)}`)
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({ ok: true, success: true, canvas: data }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_CHAT_ARTIFACTS') {
    const cid = String(request.chat_id || '').trim();
    if (!cid) {
      sendResponse({ ok: false, success: false, error: 'Missing chat_id' });
      return false;
    }
    apiFetch(`/api/chat/${encodeURIComponent(cid)}/artifacts`)
      .then(async (r) => {
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => sendResponse({
        ok: true,
        success: true,
        served_files: data.served_files || [],
        canvases: data.canvases || [],
      }))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'GET_RECORDED_IDS') {
    apiFetch('/api/chats/recorded-ids')
      .then(async (r) => {
        if (r.status === 404) {
          const treeResp = await apiFetch('/api/tree');
          if (!treeResp.ok) throw await createHttpError(treeResp);
          const data = await treeResp.json();
          const ids = [];
          const titles = [];
          for (const c of (data.all || [])) {
            if (!c || (typeof c.n_msgs === 'number' && c.n_msgs <= 0)) continue;
            if (c.id) ids.push(c.id);
            const u = c.url || '';
            const gm = u.match(/\/(?:app|share|task|tasks|prompt|gem\/[^/]+)\/([a-zA-Z0-9_-]+)/);
            if (gm) { ids.push(gm[1]); ids.push('gemini-' + gm[1]); }
            const cm = u.match(/claude\.ai\/chat\/([a-zA-Z0-9_-]+)/);
            if (cm) { ids.push(cm[1]); ids.push('claude-' + cm[1]); }
            const om = u.match(/(?:chatgpt\.com|chat\.openai\.com)\/(?:c|share)\/([a-zA-Z0-9_-]+)/);
            if (om) { ids.push(om[1]); ids.push('chatgpt-' + om[1]); }
            const nm = u.match(/(?:notebooklm|notebook)\.google\.com\/notebook\/([a-zA-Z0-9_-]+)/);
            if (nm) { ids.push(nm[1]); ids.push('notebooklm-' + nm[1]); }
            const t = (c.title || '').trim().toLowerCase().replace(/\s+/g, ' ');
            if (t && t !== 'new chat' && t !== 'untitled' && t !== 'untitled chat') titles.push(t);
          }
          return { ids: Array.from(new Set(ids)), titles: Array.from(new Set(titles)) };
        }
        if (!r.ok) throw await createHttpError(r);
        return r.json();
      })
      .then((data) => {
        sendResponse({
          ok: true,
          success: true,
          ids: Array.from(new Set(data.ids || [])),
          titles: Array.from(new Set(data.titles || [])),
        });
      })
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'SCRIBE_GET_SETTINGS') {
    getScribeSettings(true)
      .then((settings) => sendResponse({ ok: true, settings }))
      .catch(() => sendResponse({ ok: false, settings: { ...DEFAULT_SCRIBE_SETTINGS } }));
    return true;
  }

  if (request.action === 'SCRIBE_SAVE_SETTINGS') {
    enqueueStorageTask('cc_autoscribe_settings', async () => {
      const cur = await getScribeSettings(false);
      const next = { ...cur, ...(request.settings || {}), updatedAt: Date.now() };
      await chrome.storage.local.set({ cc_autoscribe_settings: next });
      return next;
    })
      .then((next) => {
        postScribeToServer('/api/scribe/settings', next).catch(() => {});
        sendResponse({ ok: true, settings: next });
      })
      .catch(() => sendResponse({ ok: false }));
    return true;
  }

  if (request.action === 'SCRIBE_GET_STATS') {
    chrome.storage.local.get(['cc_autoscribe_count'])
      .then((res) => sendResponse({ ok: true, count: (res && res.cc_autoscribe_count) || 0 }))
      .catch(() => sendResponse({ ok: false, count: 0 }));
    return true;
  }

  if (request.action === 'SCRIBE_SAVE_DRAFT' || request.action === 'SCRIBE_MARK_POSTED') {
    const payload = { ...(request.payload || {}) };
    if (request.id && !payload.id) payload.id = request.id;
    if (request.action === 'SCRIBE_MARK_POSTED') {
      payload.status = 'posted';
      payload.posted_at = payload.posted_at || new Date().toISOString();
    }
    if (!payload.text || !payload.id) {
      sendResponse({ ok: false, success: false });
      return false;
    }
    postScribeToServer('/api/scribe/ingest', payload)
      .then(async (srvRes) => {
        const safeSrv = (srvRes && typeof srvRes === 'object') ? srvRes : {};
        const ok = !!safeSrv.ok;
        if (ok) {
          await enqueueStorageTask('cc_autoscribe_seen_ids', async () => {
            const r = await chrome.storage.local.get(['cc_autoscribe_seen_ids']).catch(() => ({}));
            const seen = new Set(Array.isArray(r?.cc_autoscribe_seen_ids) ? r.cc_autoscribe_seen_ids : []);
            seen.add(payload.id);
            const arr = Array.from(seen).slice(-500);
            await chrome.storage.local.set({ cc_autoscribe_seen_ids: arr, cc_autoscribe_count: arr.length });
          }).catch(() => {});
        }
        sendResponse({ ...safeSrv, ok, success: ok, id: payload.id });
      })
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }

  if (request.action === 'SCRIBE_DELETE_DRAFT') {
    if (!request.id) {
      sendResponse({ ok: false });
      return false;
    }
    postScribeToServer('/api/scribe/delete', { id: request.id })
      .then((srvRes) => {
        const safeSrv = (srvRes && typeof srvRes === 'object') ? srvRes : {};
        sendResponse({ ...safeSrv, ok: !!safeSrv.ok });
      })
      .catch(() => sendResponse({ ok: false }));
    return true;
  }

  return false;
});

// Chat Context v2.2.5 — Passive Gemini Downloads Watcher (Layer 4 Side-Channel)
// Tracks user-initiated Gemini/googleusercontent exports without interrupting downloads.
if (typeof chrome !== 'undefined' && chrome.downloads && chrome.downloads.onChanged) {
  chrome.downloads.onChanged.addListener((delta) => {
    if (!delta || !delta.state || delta.state.current !== 'complete') return;
    chrome.downloads.search({ id: delta.id }, (items) => {
      if (chrome.runtime.lastError) return;
      const item = items && items[0];
      if (!item || !item.url) return;
      if (!/gemini\.google\.com|googleusercontent\.com/i.test(item.url)) return;
      enqueueStorageTask('cc_recent_gemini_downloads', async () => {
        const res = await chrome.storage?.local?.get(['cc_recent_gemini_downloads']);
        const list = (res && Array.isArray(res.cc_recent_gemini_downloads)) ? res.cc_recent_gemini_downloads : [];
        list.unshift({
          filename: item.filename || '',
          mime: item.mime || '',
          url: item.url.slice(0, 200),
          completedAt: new Date().toISOString(),
        });
        await chrome.storage?.local?.set({ cc_recent_gemini_downloads: list.slice(0, 30) });
      }).catch(() => {});
    });
  });
}


// Chat Context v2.4.3 — 2-Stage Streaming Search Port (instant lexical -> full hybrid)
if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.onConnect) {
  chrome.runtime.onConnect.addListener((port) => {
    if (!port || port.name !== 'SEARCH_STREAM' || !port.sender || port.sender.id !== chrome.runtime.id) return;
    let activeAbort = null;
    let disconnected = false;
    const safePost = (msg) => {
      if (disconnected) return;
      try { port.postMessage(msg); } catch (_) {}
    };
    port.onDisconnect.addListener(() => {
      disconnected = true;
      if (activeAbort) {
        try { activeAbort.abort(); } catch (_) {}
        activeAbort = null;
      }
    });
    port.onMessage.addListener(async (request) => {
      if (!request || request.action !== 'START_SEARCH_STREAM') return;
      if (activeAbort) {
        try { activeAbort.abort(); } catch (_) {}
      }
      const ctrl = new AbortController();
      activeAbort = ctrl;
      let streamTimedOut = false;
      let streamTimer = null;
      const qs = buildSearchQuery(request);

      try {
        const resp = await apiFetch('/api/search/stream' + qs, {
          method: 'GET',
          signal: ctrl.signal,
        }, 15000);
        if (!resp.ok || !resp.body) {
          // Graceful fallback to standard /api/search
          const fallback = await apiFetch('/api/search' + qs, {
            method: 'GET',
            signal: ctrl.signal,
          }, 15000);
          if (!fallback.ok) {
            const errResp = makeErrorResponse(await createHttpError(fallback));
            safePost({ type: 'error', error: errResp.error, status: errResp.status });
            return;
          }
          const data = await fallback.json();
          const payload = Array.isArray(data)
            ? { results: data, total_count: data.length, stage: 'final', done: true }
            : Object.assign({}, data, { stage: 'final', done: true });
          safePost({ type: 'stage', payload });
          return;
        }
        streamTimer = setTimeout(() => {
          streamTimedOut = true;
          try { ctrl.abort(); } catch (_) {}
        }, 20000);
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        let gotFinal = false;
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const frames = buf.split('\n\n');
          buf = frames.pop() || '';
          for (const frame of frames) {
            const line = frame.split('\n').find((l) => l.startsWith('data: '));
            if (!line) continue;
            try {
              const payload = JSON.parse(line.slice(6));
              if (payload && (payload.stage === 'error' || payload.error)) {
                gotFinal = true;
                safePost({ type: 'error', error: String(payload.error || 'Search error') });
                continue;
              }
              if (payload && (payload.done || payload.stage === 'final')) gotFinal = true;
              safePost({ type: 'stage', payload });
            } catch (_) {}
          }
        }
        if (!gotFinal && !disconnected && !ctrl.signal.aborted) {
          safePost({ type: 'error', error: 'Search stream ended unexpectedly' });
        }
      } catch (err) {
        if (err && (err.isSuperseded || (err.name === 'AbortError' && !err.isTimeout && !streamTimedOut))) return;
        const errResp = streamTimedOut
          ? { error: 'Timeout after 20s', status: 408 }
          : makeErrorResponse(err);
        safePost({ type: 'error', error: errResp.error, status: errResp.status });
      } finally {
        if (streamTimer) clearTimeout(streamTimer);
        if (activeAbort === ctrl) activeAbort = null;
      }
    });
  });
}


// ── Live Surgical Canvas Patch Relay (MCP -> Open Gemini Canvas DOM) ───────
const CANVAS_PATCH_ALARM = 'cc_poll_canvas_patches';
let _canvasPatchLastSeq = 0;
let _canvasPatchSeqLoaded = false;
let _canvasPatchPolling = false;

async function _loadCanvasPatchSeq() {
  if (_canvasPatchSeqLoaded) return _canvasPatchLastSeq;
  _canvasPatchSeqLoaded = true;
  try {
    const stored = await chrome.storage?.session?.get(['canvasPatchLastSeq']);
    if (typeof stored?.canvasPatchLastSeq === 'number' && stored.canvasPatchLastSeq > _canvasPatchLastSeq) {
      _canvasPatchLastSeq = stored.canvasPatchLastSeq;
    }
  } catch (_) {}
  return _canvasPatchLastSeq;
}

let _canvasPatchOfflineUntil = 0;
let _canvasPatchOfflineLoaded = false;
let _serverOfflineStreak = 0;
let _lastCanvasPatchPollTs = 0;

async function _isServerOffline() {
  if (!_canvasPatchOfflineLoaded) {
    _canvasPatchOfflineLoaded = true;
    try {
      const st = await chrome.storage?.session?.get(['canvasPatchOfflineUntil', 'serverOfflineStreak']);
      if (typeof st?.canvasPatchOfflineUntil === 'number') _canvasPatchOfflineUntil = st.canvasPatchOfflineUntil;
      if (typeof st?.serverOfflineStreak === 'number') _serverOfflineStreak = st.serverOfflineStreak;
    } catch (_) {}
  }
  return Date.now() < _canvasPatchOfflineUntil;
}

async function _markServerOffline() {
  _serverOfflineStreak = Math.min(_serverOfflineStreak + 1, 4);
  const backoffMs = Math.min(120000, 20000 * Math.pow(2, _serverOfflineStreak - 1));
  _canvasPatchOfflineUntil = Date.now() + backoffMs;
  try {
    await chrome.storage?.session?.set({
      canvasPatchOfflineUntil: _canvasPatchOfflineUntil,
      serverOfflineStreak: _serverOfflineStreak,
    });
  } catch (_) {}
}

async function _markServerOnline() {
  if (_canvasPatchOfflineUntil === 0 && _serverOfflineStreak === 0) return;
  _canvasPatchOfflineUntil = 0;
  _serverOfflineStreak = 0;
  try {
    await chrome.storage?.session?.set({ canvasPatchOfflineUntil: 0, serverOfflineStreak: 0 });
  } catch (_) {}
}

async function pollPendingCanvasPatches(force = false) {
  if (_canvasPatchPolling) return;
  if (await _isServerOffline()) return;
  const now = Date.now();
  const recoveringFromOffline = _canvasPatchOfflineUntil > 0 && now >= _canvasPatchOfflineUntil;
  if (!force && (now - _lastCanvasPatchPollTs) < 1500) return;
  _lastCanvasPatchPollTs = now;
  _canvasPatchPolling = true;
  try {
    const tabs = await chrome.tabs.query({ url: ['https://gemini.google.com/*'] });
    if (!tabs || tabs.length === 0) return;
    await _loadCanvasPatchSeq();
    const r = await apiFetch(`/api/canvas-patches/pending?since_seq=${_canvasPatchLastSeq}`, { skipPortProbe: !recoveringFromOffline }, 4000);
    if (!r.ok) {
      if (r.status >= 500) await _markServerOffline();
      return;
    }
    await _markServerOnline();
    const d = await r.json();
    const patches = Array.isArray(d.patches) ? d.patches : [];
    if (typeof d.latest_seq === 'number' && d.latest_seq > _canvasPatchLastSeq) {
      _canvasPatchLastSeq = d.latest_seq;
      try { await chrome.storage?.session?.set({ canvasPatchLastSeq: _canvasPatchLastSeq }); } catch (_) {}
    }
    for (const patch of patches) {
      for (const tab of tabs) {
        if (!tab.id) continue;
        try {
          await chrome.tabs.sendMessage(tab.id, {
            type: 'CHAT_CONTEXT_CANVAS_PATCH',
            payload: {
              canvas_id: patch.canvas_id,
              title: patch.title,
              content: patch.content,
              node_id: patch.node_id,
              mode: patch.mode,
            },
          });
        } catch (_) {}
      }
    }
  } catch (_) {
    // Local server offline or sleeping; exponential backoff to avoid polling storms
    await _markServerOffline();
  } finally {
    _canvasPatchPolling = false;
  }
}

function _ensureCanvasPatchAlarm() {
  try {
    if (!chrome.alarms) return;
    chrome.alarms.get(CANVAS_PATCH_ALARM, (existing) => {
      if (chrome.runtime.lastError || !existing) {
        try {
          chrome.alarms.create(CANVAS_PATCH_ALARM, { periodInMinutes: 0.5 });
        } catch (_) {
          try { chrome.alarms.create(CANVAS_PATCH_ALARM, { periodInMinutes: 1 }); } catch (__) {}
        }
      }
    });
  } catch (_) {}
}

async function _captureTabDomWithFallback(tabId, selector = '') {
  try {
    const snap = await chrome.tabs.sendMessage(tabId, {
      action: 'CAPTURE_DOM_SNAPSHOT',
      selector: selector || '',
    });
    if (snap && ((snap.ok && snap.html) || snap.error === 'invalid_selector')) return snap;
  } catch (_) {}

  // Fallback via chrome.scripting.executeScript — works even on unrefreshed tabs
  // or sites not yet in manifest content_scripts.
  if (chrome.scripting && typeof chrome.scripting.executeScript === 'function') {
    try {
      const results = await chrome.scripting.executeScript({
        target: { tabId },
        args: [String(selector || '').trim()],
        func: (sel) => {
          let selRoot = null;
          if (sel) {
            try {
              selRoot = document.querySelector(sel);
            } catch (err) {
              return {
                ok: false,
                error: 'invalid_selector',
                detail: String(err?.message || err),
                url: window.location.href,
                host: window.location.hostname,
                title: document.title || '',
                selector: sel,
              };
            }
          }
          const root = selRoot || document.querySelector('main') || document.body;
          const clone = root ? root.cloneNode(true) : null;
          if (clone) {
            clone.querySelectorAll('script, style, svg, path, img, video, canvas, noscript, #chat-context-drawer').forEach(n => n.remove());
          }
          return {
            ok: true,
            url: window.location.href,
            host: window.location.hostname,
            title: document.title || '',
            selector: sel || (document.querySelector('main') ? 'main' : 'body'),
            html: clone ? clone.outerHTML : '',
            learned_rule: window.__chatContextAutoLearner?.getRule?.() || null,
            extracted_preview: { source: 'scripting_fallback' },
          };
        },
      });
      const res = Array.isArray(results) && results[0] ? results[0].result : null;
      if (res && ((res.ok && res.html) || res.error === 'invalid_selector')) return res;
    } catch (_) {}
  }
  return null;
}

let _domReqPolling = false;
async function pollPendingDomRequests() {
  if (_domReqPolling) return;
  if (await _isServerOffline()) return;
  _domReqPolling = true;
  try {
    const r = await apiFetch('/api/dom-snapshot/pending?wait_s=20', { skipPortProbe: true }, 24000);
    if (!r.ok) {
      if (r.status >= 500) await _markServerOffline();
      return;
    }
    await _markServerOnline();
    const d = await r.json().catch(() => ({}));
    const reqs = Array.isArray(d.requests) ? d.requests : [];
    if (reqs.length === 0) return;

    const allTabs = await chrome.tabs.query({});
    for (const req of reqs) {
      const filt = String(req.host_filter || '').toLowerCase();
      let targetTab = null;
      if (filt) {
        targetTab = allTabs.find(t => t.url && t.url.toLowerCase().includes(filt) && t.active)
          || allTabs.find(t => t.url && t.url.toLowerCase().includes(filt));
      } else {
        targetTab = allTabs.find(t => t.active && t.url && /^https?:\/\//.test(t.url));
      }
      if (!targetTab || !targetTab.id) continue;
      try {
        const snap = await _captureTabDomWithFallback(targetTab.id, req.selector || '');
        if (snap && ((snap.ok && snap.html) || snap.error === 'invalid_selector')) {
          await apiFetch('/api/dom-snapshot/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ...snap, req_id: req.req_id }),
          }, 6000);
        }
      } catch (_) {}
    }
  } catch (_) {
    await _markServerOffline();
  } finally {
    _domReqPolling = false;
  }
}

const TAB_UNDO_KEY = 'tabUndoStack';
const TAB_UNDO_MAX = 50;

async function _clearTabUndo() {
  try {
    await enqueueStorageTask(TAB_UNDO_KEY, async () => {
      await chrome.storage?.local?.remove([TAB_UNDO_KEY]);
    });
  } catch (err) {
    console.warn('[chat-context] _clearTabUndo failed:', err?.message || err);
  }
}

async function _pushTabUndo(entry) {
  if (!entry || !chrome.storage?.local) return;
  try {
    await enqueueStorageTask(TAB_UNDO_KEY, async () => {
      const stored = await chrome.storage.local.get([TAB_UNDO_KEY]);
      const stack = Array.isArray(stored?.[TAB_UNDO_KEY]) ? stored[TAB_UNDO_KEY] : [];
      stack.push(entry);
      if (stack.length > TAB_UNDO_MAX) {
        stack.splice(0, stack.length - TAB_UNDO_MAX);
      }
      await chrome.storage.local.set({ [TAB_UNDO_KEY]: stack });
    });
  } catch (err) {
    console.warn('[chat-context] _pushTabUndo failed:', err?.message || err);
  }
}

async function _restoreTabUndo(entry, insertIdx = -1) {
  if (!entry || !chrome.storage?.local) return;
  try {
    await enqueueStorageTask(TAB_UNDO_KEY, async () => {
      const stored = await chrome.storage.local.get([TAB_UNDO_KEY]);
      const stack = Array.isArray(stored?.[TAB_UNDO_KEY]) ? stored[TAB_UNDO_KEY] : [];
      if (insertIdx >= 0 && insertIdx <= stack.length) {
        stack.splice(insertIdx, 0, entry);
      } else {
        stack.push(entry);
      }
      if (stack.length > TAB_UNDO_MAX) {
        stack.splice(0, stack.length - TAB_UNDO_MAX);
      }
      await chrome.storage.local.set({ [TAB_UNDO_KEY]: stack });
    });
  } catch (err) {
    console.warn('[chat-context] _restoreTabUndo failed:', err?.message || err);
  }
}

async function _reportTabCmdResult(action, ok, summary, extra = {}) {
  try {
    await apiFetch('/api/open-tabs/undo-result', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ok: !!ok,
        action: String(action || ''),
        restored_count: Number(extra.restored_count ?? extra.reopened ?? extra.moved ?? extra.opened ?? 0),
        failed_count: Number(extra.failed_count ?? extra.failed ?? 0),
        remaining_stack: Number(extra.remaining_stack ?? 0),
        message: String(summary || ''),
        error: ok ? '' : String(extra.error || summary || ''),
      }),
    }, 3000).catch(() => {});
  } catch (err) {
    console.warn('[chat-context] _reportTabCmdResult failed:', err?.message || err);
  }
}

const _ALLOWED_GROUP_COLORS = new Set(['grey', 'blue', 'red', 'yellow', 'green', 'pink', 'purple', 'cyan', 'orange']);

function _canonTabKey(rawUrl, chatId) {
  if (chatId) return `chat:${String(chatId).trim().toLowerCase()}`;
  const s = String(rawUrl || '').trim();
  if (!s) return '';
  const gm = s.match(/gemini\.google\.com\/(?:u\/\d+\/)?app\/([a-zA-Z0-9_-]{8,})/i);
  if (gm) return `chat:gemini-${gm[1].toLowerCase()}`;
  const cgm = s.match(/chat(?:gpt\.com|\.openai\.com)\/c\/([a-zA-Z0-9_-]{8,})/i);
  if (cgm) return `chat:chatgpt-${cgm[1].toLowerCase()}`;
  const clm = s.match(/claude\.ai\/chat\/([a-zA-Z0-9_-]{8,})/i);
  if (clm) return `chat:claude-${clm[1].toLowerCase()}`;
  const nbm = s.match(/notebook(?:lm)?\.google\.com\/notebook\/([a-zA-Z0-9_-]{8,})/i);
  if (nbm) return `chat:notebooklm-${nbm[1].toLowerCase()}`;
  try {
    const u = new URL(s);
    const dropParams = new Set(['google_abuse', 'fbclid', 'gclid', 'sxsrf', 'sca_esv', 'screen_view_count', 'pli', 'pageid']);
    const kept = [];
    for (const [k, v] of u.searchParams.entries()) {
      const kl = k.toLowerCase();
      if (kl.startsWith('utm_') || dropParams.has(kl)) continue;
      kept.push([k, v]);
    }
    kept.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]));
    const qs = kept.map(([k, v]) => `${k}=${v}`).join('&');
    let path = u.pathname;
    if (/(^|\.)(docs|drive)\.google\.com$/i.test(u.hostname)) {
      path = path.replace(/^(\/(?:document|spreadsheets|presentation|drive))\/u\/\d+(\/|$)/i, '$1$2');
    }
    if (path.length > 1 && path.endsWith('/')) path = path.slice(0, -1);
    const hash = (u.hash && u.hash.startsWith('#/')) ? u.hash : '';
    return `url:${u.origin.toLowerCase()}${path}${qs ? '?' + qs : ''}${hash}`;
  } catch (_) {
    return `url:${s.toLowerCase()}`;
  }
}

async function _findOrCreateGroupInWindow(targetWinId, tabIds, { groupId = null, title = '', color = '', collapsed = null } = {}) {
  const uniq = [...new Set((tabIds || []).filter((id) => id != null).map(Number))];
  if (uniq.length === 0 || !chrome.tabs.group) return null;
  let destGid = groupId != null && Number(groupId) >= 0 ? Number(groupId) : null;
  if (destGid != null && chrome.tabGroups?.get) {
    try {
      const g = await chrome.tabGroups.get(destGid);
      if (!g || (targetWinId != null && Number(g.windowId) !== Number(targetWinId))) destGid = null;
    } catch (_) {
      destGid = null;
    }
  }
  if (destGid == null && title && targetWinId != null && chrome.tabGroups?.query) {
    const existing = await chrome.tabGroups.query({ windowId: Number(targetWinId) }).catch(() => []);
    const needle = String(title).trim().toLowerCase().slice(0, 60);
    const found = existing.find((g) => String(g.title || '').trim().toLowerCase() === needle);
    if (found?.id != null) destGid = found.id;
  }
  const opts = { tabIds: uniq };
  if (destGid != null) opts.groupId = destGid;
  else if (targetWinId != null) opts.createProperties = { windowId: Number(targetWinId) };
  const gid = await chrome.tabs.group(opts);
  if (chrome.tabGroups?.update && gid != null) {
    const meta = {};
    if (title) meta.title = String(title).trim().slice(0, 60);
    if (color && _ALLOWED_GROUP_COLORS.has(String(color).toLowerCase())) meta.color = String(color).toLowerCase();
    if (typeof collapsed === 'boolean') meta.collapsed = collapsed;
    if (Object.keys(meta).length > 0) {
      await chrome.tabGroups.update(gid, meta).catch(() => {});
    }
  }
  return gid;
}

async function _moveTabsSafe(rawIds, targetWinId, index = -1, groupOpts = {}) {
  const reqIds = [...new Set((rawIds || []).filter((id) => id != null).map(Number).filter(Number.isFinite))];
  if (reqIds.length === 0) return { ok: false, movedCount: 0, alreadyHere: 0, failedCount: 0, missingCount: 0, discardedCount: 0, error: 'No valid tab IDs' };
  let destWinId = targetWinId != null ? Number(targetWinId) : null;
  if (destWinId != null) {
    try {
      const w = await chrome.windows.get(destWinId);
      if (!w || w.id == null) return { ok: false, movedCount: 0, alreadyHere: 0, failedCount: reqIds.length, missingCount: 0, discardedCount: 0, error: `Target window ${destWinId} not found` };
    } catch (err) {
      return { ok: false, movedCount: 0, alreadyHere: 0, failedCount: reqIds.length, missingCount: 0, discardedCount: 0, error: `Target window ${destWinId} unavailable (${err?.message || 'closed'})` };
    }
  }

  const live = [];
  let missingCount = 0;
  for (const tid of reqIds) {
    try {
      const t = await chrome.tabs.get(tid);
      if (t && t.id != null) live.push({ tab: t, wasSleeping: _isSleepingTab(t) });
      else missingCount++;
    } catch (_) {
      missingCount++;
    }
  }
  if (live.length === 0) {
    return { ok: false, movedCount: 0, alreadyHere: 0, failedCount: 0, missingCount, discardedCount: 0, error: 'None of the requested tabs exist anymore' };
  }
  if (destWinId == null) destWinId = live[0].tab.windowId;

  const sleepIds = new Set(live.filter((m) => m.wasSleeping).map((m) => m.tab.id));
  let discardedCount = 0;
  // Pre-discard inactive sleeping Brave tabs BEFORE moving so they don't wake/crash renderers.
  for (const m of live) {
    if (m.wasSleeping && !m.tab.discarded && !m.tab.active) {
      if (await _safeDiscardTab(m.tab.id)) discardedCount++;
    }
  }

  const toMove = live.filter((m) => Number(m.tab.windowId) !== Number(destWinId) || (typeof index === 'number' && index >= 0));
  const alreadyHere = live.length - toMove.length;
  const moveOpts = { index: typeof index === 'number' ? index : -1, windowId: destWinId };
  let movedCount = 0;
  let failedCount = 0;
  let firstErr = '';
  const okIds = live.filter((m) => Number(m.tab.windowId) === Number(destWinId)).map((m) => m.tab.id);

  if (toMove.length > 0) {
    const moveIds = toMove.map((m) => m.tab.id);
    let batchVerified = false;
    try {
      const res = await chrome.tabs.move(moveIds, moveOpts);
      const resArr = Array.isArray(res) ? res : (res ? [res] : []);
      if (resArr.length === moveIds.length && resArr.every((rt) => rt && Number(rt.windowId) === Number(destWinId))) {
        movedCount += moveIds.length;
        okIds.push(...moveIds);
        batchVerified = true;
      } else {
        firstErr = 'Batch move did not confirm all tabs in target window';
      }
    } catch (batchErr) {
      firstErr = String(batchErr?.message || batchErr || 'move failed');
    }
    if (!batchVerified) {
      for (const m of toMove) {
        try {
          const resOne = await chrome.tabs.move(m.tab.id, moveOpts);
          let actualWin = resOne?.windowId;
          if (actualWin == null) {
            const cur = await chrome.tabs.get(m.tab.id).catch(() => null);
            actualWin = cur?.windowId;
          }
          if (Number(actualWin) === Number(destWinId)) {
            movedCount++;
            okIds.push(m.tab.id);
            continue;
          }
          throw new Error(`Tab ${m.tab.id} remained in window ${actualWin ?? '?'} instead of ${destWinId}`);
        } catch (err1) {
          // If Brave rejects moving a grouped tab across windows, ungroup it first and retry once.
          if (chrome.tabs.ungroup && m.tab.groupId >= 0) {
            try {
              await chrome.tabs.ungroup([m.tab.id]);
              const resRetry = await chrome.tabs.move(m.tab.id, moveOpts);
              let retryWin = resRetry?.windowId;
              if (retryWin == null) {
                const cur2 = await chrome.tabs.get(m.tab.id).catch(() => null);
                retryWin = cur2?.windowId;
              }
              if (Number(retryWin) === Number(destWinId)) {
                movedCount++;
                okIds.push(m.tab.id);
                continue;
              }
            } catch (err2) {
              if (!firstErr) firstErr = String(err2?.message || err2);
            }
          }
          if (!firstErr) firstErr = String(err1?.message || err1);
          failedCount++;
        }
      }
    }
  }

  const uniqOk = [...new Set(okIds)];
  let groupedId = null;
  if (uniqOk.length > 0 && groupOpts) {
    if (groupOpts.ungroup && chrome.tabs.ungroup) {
      await chrome.tabs.ungroup(uniqOk).catch((e) => { if (!firstErr) firstErr = String(e?.message || e); });
    } else if (groupOpts.group_id != null || groupOpts.group_title) {
      try {
        groupedId = await _findOrCreateGroupInWindow(destWinId, uniqOk, {
          groupId: groupOpts.group_id ?? null,
          title: groupOpts.group_title || '',
          color: groupOpts.group_color || '',
          collapsed: typeof groupOpts.group_collapsed === 'boolean' ? groupOpts.group_collapsed : null,
        });
      } catch (ge) {
        if (!firstErr) firstErr = `Moved, but grouping failed: ${ge?.message || ge}`;
      }
    }
  }

  // Re-sleep any originally-sleeping inactive tabs that Brave tried to wake during move/group.
  for (const sid of sleepIds) {
    if (await _safeDiscardTab(sid)) discardedCount++;
  }

  return {
    ok: failedCount === 0 && (movedCount > 0 || alreadyHere > 0),
    movedCount,
    alreadyHere,
    failedCount,
    missingCount,
    discardedCount,
    groupId: groupedId,
    windowId: destWinId,
    okIds: uniqOk,
    error: failedCount > 0 ? firstErr : (missingCount > 0 && movedCount === 0 && alreadyHere === 0 ? 'Tab(s) no longer exist' : firstErr),
  };
}

function _isSleepingTab(t) {
  return !!(t && (t.discarded || t.status === 'unloaded'));
}

async function _safeDiscardTab(tabId) {
  if (tabId == null) return false;
  try {
    const cur = await chrome.tabs.get(Number(tabId));
    if (!cur || cur.active || cur.discarded) return !!cur?.discarded;
    const u = String(cur.url || '');
    if (!/^https?:\/\//i.test(u)) return false;
    await chrome.tabs.discard(Number(tabId));
    return true;
  } catch (_) {
    return false;
  }
}

async function _createLazyTab(windowId, url, shouldDiscard) {
  const targetUrl = String(url || '').trim();
  if (!targetUrl) return null;
  const createOpts = { url: targetUrl, active: false };
  if (windowId != null) createOpts.windowId = Number(windowId);
  let created = null;
  try {
    created = await chrome.tabs.create(createOpts);
  } catch (_) {
    if (createOpts.windowId != null) {
      delete createOpts.windowId;
      created = await chrome.tabs.create(createOpts).catch(() => null);
    }
  }
  if (shouldDiscard && created?.id != null) {
    // Yield briefly until the http(s) URL commits so discarding keeps the real URL intact.
    for (let i = 0; i < 10; i++) {
      try {
        const cur = await chrome.tabs.get(created.id);
        if (!cur || cur.discarded) break;
        if (cur.url && /^https?:\/\//i.test(cur.url)) {
          await chrome.tabs.discard(created.id).catch(() => {});
          break;
        }
      } catch (_) {
        break;
      }
      await new Promise((r) => setTimeout(r, 60));
    }
  }
  return created;
}

async function _captureTabsUndo(action, tabIds) {
  const tabs = [];
  const groups = {};
  for (const rawId of tabIds) {
    try {
      const t = await chrome.tabs.get(Number(rawId));
      if (!t || t.id == null) continue;
      const gid = typeof t.groupId === 'number' ? t.groupId : -1;
      const tabUrl = String(t.url || t.pendingUrl || '').trim();
      tabs.push({
        tab_id: t.id,
        window_id: t.windowId,
        index: t.index,
        group_id: gid,
        url: tabUrl,
        title: String(t.title || ''),
        active: !!t.active,
        sleeping: _isSleepingTab(t),
      });
      if (gid >= 0 && !(gid in groups) && chrome.tabGroups?.get) {
        try {
          const g = await chrome.tabGroups.get(gid);
          if (g) {
            groups[gid] = { title: g.title || '', color: g.color || 'grey', collapsed: !!g.collapsed };
          }
        } catch (_) {}
      }
    } catch (_) {}
  }
  if (tabs.length === 0) return null;
  return { action, ts: Date.now(), tabs, groups };
}

async function _undoLastTabAction(preferredAction = '') {
  if (!chrome.storage?.local) {
    await _reportTabCmdResult('undo', false, 'Extension storage unavailable');
    return;
  }
  let entry = null;
  let pickIdx = -1;
  let remaining = 0;
  try {
    const popped = await enqueueStorageTask(TAB_UNDO_KEY, async () => {
      const stored = await chrome.storage.local.get([TAB_UNDO_KEY]);
      const stack = Array.isArray(stored?.[TAB_UNDO_KEY]) ? stored[TAB_UNDO_KEY] : [];
      if (stack.length === 0) return { empty: true };
      let idx = stack.length - 1;
      if (preferredAction) {
        for (let i = stack.length - 1; i >= 0; i--) {
          if (stack[i]?.action === preferredAction) {
            idx = i;
            break;
          }
        }
      }
      const [item] = stack.splice(idx, 1);
      await chrome.storage.local.set({ [TAB_UNDO_KEY]: stack });
      return { entry: item, idx, remaining: stack.length };
    });
    if (popped?.empty) {
      await _reportTabCmdResult('undo', false, 'Nothing left in undo stack');
      return;
    }
    entry = popped.entry;
    pickIdx = popped.idx;
    remaining = popped.remaining;
  } catch (err) {
    console.warn('[chat-context] _undoLastTabAction pop failed:', err?.message || err);
    await _reportTabCmdResult('undo', false, 'Could not read undo stack');
    return;
  }
  if (!entry || !Array.isArray(entry.tabs) || entry.tabs.length === 0) {
    await _reportTabCmdResult('undo', false, 'Undo entry had no tabs');
    return;
  }

  if (entry.action === 'close') {
    const sorted = [...entry.tabs].sort((a, b) => (a.index ?? 0) - (b.index ?? 0));
    const winExistsCache = new Map();
    const fallbackWinByOldId = new Map();
    const reopenedByOldGroup = new Map();
    const discardNewIds = [];
    const wantLazy = sorted.length > 2;
    let reopened = 0;
    let failed = 0;

    const checkWinExists = async (wid) => {
      if (wid == null) return false;
      const k = Number(wid);
      if (winExistsCache.has(k)) return winExistsCache.get(k);
      try {
        const w = await chrome.windows.get(k);
        const ok = !!(w && w.id != null);
        winExistsCache.set(k, ok);
        return ok;
      } catch (_) {
        winExistsCache.set(k, false);
        return false;
      }
    };

    for (let i = 0; i < sorted.length; i++) {
      const t = sorted[i];
      const u = String(t.url || '').trim();
      if (!u) { failed++; continue; }
      const shouldActivate = sorted.length === 1 ? !!t.active : (!!t.active && i === sorted.length - 1);
      const shouldDiscard = !shouldActivate && (wantLazy || !!t.sleeping);
      let created = null;
      try {
        const origAlive = await checkWinExists(t.window_id);
        let destWinId = null;
        if (origAlive) {
          destWinId = Number(t.window_id);
        } else if (t.window_id != null && fallbackWinByOldId.has(Number(t.window_id))) {
          destWinId = fallbackWinByOldId.get(Number(t.window_id));
        }

        if (destWinId == null && t.window_id != null) {
          const nw = await chrome.windows.create({ url: u, focused: sorted.length <= 2 }).catch(() => null);
          if (nw?.id != null) {
            fallbackWinByOldId.set(Number(t.window_id), nw.id);
            destWinId = nw.id;
            created = Array.isArray(nw.tabs) ? nw.tabs[0] : null;
          }
        }

        if (!created) {
          const opts = { url: u, active: shouldActivate };
          if (destWinId != null) opts.windowId = destWinId;
          if (origAlive && typeof t.index === 'number' && t.index >= 0) opts.index = t.index;
          try {
            created = await chrome.tabs.create(opts);
          } catch (_) {
            // Retry without index (index can exceed tab count), then without windowId.
            delete opts.index;
            try {
              created = await chrome.tabs.create(opts);
            } catch (_) {
              delete opts.windowId;
              created = await chrome.tabs.create(opts);
            }
          }
        }

        if (created?.id != null) {
          reopened++;
          if (shouldDiscard) discardNewIds.push(created.id);
          if (t.group_id >= 0) {
            if (!reopenedByOldGroup.has(t.group_id)) reopenedByOldGroup.set(t.group_id, []);
            reopenedByOldGroup.get(t.group_id).push({ tabId: created.id, windowId: created.windowId });
          }
        } else {
          failed++;
        }
      } catch (_) {
        failed++;
      }
    }

    if (chrome.tabs.group) {
      for (const [oldGid, items] of reopenedByOldGroup.entries()) {
        const ids = items.map((x) => x.tabId).filter((id) => id != null);
        if (ids.length === 0) continue;
        try {
          const resGid = await chrome.tabs.group({ tabIds: ids, groupId: Number(oldGid) }).catch(async () => {
            const winId = items[0]?.windowId;
            return chrome.tabs.group(
              winId != null ? { tabIds: ids, createProperties: { windowId: winId } } : { tabIds: ids }
            );
          });
          const meta = entry.groups?.[oldGid];
          if (meta && chrome.tabGroups?.update && resGid != null) {
            await chrome.tabGroups.update(resGid, meta).catch(() => {});
          }
        } catch (_) {}
      }
    }

    let discarded = 0;
    for (const id of discardNewIds) {
      for (let i = 0; i < 8; i++) {
        try {
          const cur = await chrome.tabs.get(id);
          if (!cur || cur.discarded) break;
          if (cur.url && /^https?:\/\//i.test(cur.url)) {
            if (await _safeDiscardTab(id)) discarded++;
            break;
          }
        } catch (_) { break; }
        await new Promise((r) => setTimeout(r, 60));
      }
    }

    if (reopened === 0) {
      await _restoreTabUndo(entry, pickIdx);
      remaining += 1;
    }
    await _reportTabCmdResult(
      'undo',
      reopened > 0,
      reopened > 0
        ? `Undo reopened ${reopened} tab(s)${discarded ? ` (${discarded} sleeping)` : ''}${failed ? `, ${failed} failed` : ''}`
        : `Undo could not reopen ${failed || sorted.length} tab(s)`,
      { restored_count: reopened, failed_count: failed, remaining_stack: remaining }
    );
    scheduleOpenTabsReport(350, true);
  } else if (entry.action === 'move') {
    const sorted = [...entry.tabs].sort((a, b) => (a.index ?? 0) - (b.index ?? 0));
    let moved = 0;
    let failed = 0;
    for (const t of sorted) {
      try {
        const opts = { index: typeof t.index === 'number' ? t.index : -1 };
        if (t.window_id != null) opts.windowId = t.window_id;
        await chrome.tabs.move(t.tab_id, opts);
        moved++;
        if (t.sleeping) await _safeDiscardTab(t.tab_id);
      } catch (err) {
        console.warn('[chat-context] undo move failed for tab', t.tab_id, err?.message || err);
        failed++;
      }
    }
    if (moved === 0) {
      await _restoreTabUndo(entry, pickIdx);
      remaining += 1;
    }
    await _reportTabCmdResult(
      'undo',
      moved > 0,
      `Undo moved back ${moved} tab(s)${failed ? `, ${failed} failed` : ''}`,
      { restored_count: moved, failed_count: failed, remaining_stack: remaining }
    );
    scheduleOpenTabsReport(250, true);
  } else if (entry.action === 'group') {
    const toUngroup = [];
    const byOldGroup = {};
    for (const t of entry.tabs) {
      if (t.group_id >= 0) {
        if (!byOldGroup[t.group_id]) byOldGroup[t.group_id] = [];
        byOldGroup[t.group_id].push(t.tab_id);
      } else {
        toUngroup.push(t.tab_id);
      }
    }
    let groupErrors = 0;
    if (toUngroup.length > 0 && chrome.tabs.ungroup) {
      try {
        await chrome.tabs.ungroup(toUngroup);
      } catch (err) {
        groupErrors++;
        console.warn('[chat-context] undo ungroup failed:', err?.message || err);
      }
    }
    for (const [gidStr, ids] of Object.entries(byOldGroup)) {
      const oldGid = Number(gidStr);
      if (!chrome.tabs.group || ids.length === 0) continue;
      try {
        const resGid = await chrome.tabs.group({ tabIds: ids, groupId: oldGid }).catch(async () => {
          return chrome.tabs.group({ tabIds: ids });
        });
        const meta = entry.groups?.[oldGid];
        if (meta && chrome.tabGroups?.update && resGid != null) {
          await chrome.tabGroups.update(resGid, meta).catch((err) => {
            console.warn('[chat-context] undo tabGroups.update failed:', err?.message || err);
          });
        }
      } catch (err) {
        groupErrors++;
        console.warn('[chat-context] undo group failed:', err?.message || err);
      }
    }
    const ok = groupErrors === 0;
    if (!ok) {
      await _restoreTabUndo(entry, pickIdx);
      remaining += 1;
    }
    await _reportTabCmdResult(
      'undo',
      ok,
      ok
        ? `Undo restored grouping for ${entry.tabs.length} tab(s)`
        : `Undo grouping encountered ${groupErrors} error(s) (entry restored)`,
      { restored_count: ok ? entry.tabs.length : 0, failed_count: groupErrors, remaining_stack: remaining }
    );
    scheduleOpenTabsReport(250, true);
  }
}

// Self-contained lean tab extractor injected via chrome.scripting.executeScript.
// Must NOT reference any outer-scope variables or helpers.
function _ccExtractTabContent(opts) {
  const fmt = String((opts && opts.format) || 'markdown').toLowerCase();
  const sel = String((opts && opts.selector) || '').trim();
  const maxDepth = Math.max(2, Math.min(30, Number((opts && opts.max_depth) || 12)));
  const includeLinks = !(opts && opts.include_links === false);
  const rawCap = Math.max(1000, Math.min(500000, Number((opts && opts.raw_cap) || 250000)));
  const MAX_NODES = 12000;

  let visitedNodes = 0;
  let truncatedByBudget = false;

  const SKIP_TAGS = new Set([
    'SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'PATH', 'TEMPLATE', 'IFRAME',
    'OBJECT', 'EMBED', 'HEAD', 'META', 'LINK', 'DEFS', 'SYMBOL',
  ]);
  const BLOCK_TAGS = new Set([
    'P', 'DIV', 'SECTION', 'ARTICLE', 'MAIN', 'HEADER', 'FOOTER', 'NAV',
    'ASIDE', 'UL', 'OL', 'LI', 'BLOCKQUOTE', 'PRE', 'TABLE', 'TR',
    'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'HR', 'DL', 'DT', 'DD',
    'FIGURE', 'FIGCAPTION', 'FORM', 'FIELDSET', 'DETAILS', 'SUMMARY',
  ]);
  const DOM_ATTRS = new Set([
    'id', 'role', 'type', 'name', 'href', 'aria-label', 'placeholder',
    'alt', 'title', 'data-testid', 'disabled', 'checked', 'selected',
    'for', 'colspan', 'rowspan', 'class',
  ]);
  const VOID_TAGS = new Set(['BR', 'HR', 'IMG', 'INPUT', 'META', 'LINK', 'AREA', 'BASE', 'COL', 'SOURCE']);

  const isSafeUrl = (raw) => {
    const s = String(raw || '').trim();
    if (!s || /^javascript:/i.test(s) || /^data:/i.test(s) || /^vbscript:/i.test(s)) return '';
    try {
      return new URL(s, document.baseURI || window.location.href).href.slice(0, 300);
    } catch (_) {
      return '';
    }
  };

  const isSkippedElement = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const tag = String(el.tagName || '').toUpperCase();
    if (SKIP_TAGS.has(tag)) return true;
    if (el.id === 'chat-context-drawer') return true;
    if (el.hasAttribute('data-cc-gemini-mention-icon')) return true;
    if (el.hidden || el.getAttribute('aria-hidden') === 'true') return true;
    try {
      const st = window.getComputedStyle(el);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return true;
    } catch (_) {}
    return false;
  };

  const collapseInline = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const normalizeBlocks = (s) => String(s || '')
    .replace(/\r\n?/g, '\n')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n[ \t]+/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();

  const resolveRoot = () => {
    if (sel) {
      let found = null;
      try {
        found = document.querySelector(sel);
      } catch (err) {
        return {
          error: 'invalid_selector',
          detail: String((err && err.message) || err),
          selector: sel,
        };
      }
      if (!found) {
        return { error: 'selector_not_found', selector: sel };
      }
      return { root: found, usedSelector: sel };
    }
    if (fmt === 'markdown' || fmt === 'text') {
      const candidate = document.querySelector('main, article, [role="main"]');
      if (candidate && ((candidate.textContent || '').trim().length >= 80)) {
        return { root: candidate, usedSelector: candidate.tagName.toLowerCase() };
      }
    }
    return { root: document.body || document.documentElement, usedSelector: 'body' };
  };

  const getAccessibleName = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return collapseInline(aria).slice(0, 160);
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.trim().split(/\s+/).map((id) => {
        const ref = document.getElementById(id);
        return ref ? (ref.textContent || '') : '';
      }).join(' ');
      if (parts.trim()) return collapseInline(parts).slice(0, 160);
    }
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.textContent) return collapseInline(lbl.textContent).slice(0, 160);
      } catch (_) {}
    }
    for (const attr of ['alt', 'title', 'placeholder']) {
      const v = el.getAttribute(attr);
      if (v && v.trim()) return collapseInline(v).slice(0, 160);
    }
    if (el.tagName === 'INPUT' && (el.type === 'button' || el.type === 'submit' || el.type === 'reset')) {
      return collapseInline(el.value || el.type).slice(0, 120);
    }
    return collapseInline(el.textContent || '').slice(0, 160);
  };

  const getImplicitRole = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit && explicit.trim()) return explicit.trim().toLowerCase();
    const tag = el.tagName;
    if (tag === 'A' && el.hasAttribute('href')) return 'link';
    if (tag === 'BUTTON') return 'button';
    if (tag === 'TEXTAREA') return 'textbox';
    if (tag === 'SELECT') return 'combobox';
    if (tag === 'INPUT') {
      const t = String(el.getAttribute('type') || 'text').toLowerCase();
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'button' || t === 'submit' || t === 'reset') return 'button';
      if (t === 'search') return 'searchbox';
      if (t === 'range') return 'slider';
      if (t === 'hidden') return '';
      return 'textbox';
    }
    if (/^H[1-6]$/.test(tag)) return 'heading';
    if (tag === 'IMG' && (el.getAttribute('alt') || '').trim()) return 'img';
    if (tag === 'NAV') return 'navigation';
    if (tag === 'MAIN') return 'main';
    if (tag === 'HEADER') return 'banner';
    if (tag === 'FOOTER') return 'contentinfo';
    if (tag === 'ASIDE') return 'complementary';
    if (tag === 'ARTICLE') return 'article';
    if (tag === 'SECTION' && (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby'))) return 'region';
    if (tag === 'FORM') return 'form';
    if (tag === 'TABLE') return 'table';
    if (tag === 'TR') return 'row';
    if (tag === 'TH') return 'columnheader';
    if (tag === 'TD') return 'cell';
    if (tag === 'UL' || tag === 'OL') return 'list';
    if (tag === 'LI') return 'listitem';
    if (tag === 'DIALOG') return 'dialog';
    if (tag === 'CANVAS') return 'canvas';
    return '';
  };

  const escapeYamlStr = (s) => JSON.stringify(String(s || ''));
  const escapeHtmlAttr = (s) => String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');

  const resolved = resolveRoot();
  if (resolved.error) {
    return {
      ok: false,
      error: resolved.error,
      detail: resolved.detail || '',
      selector: resolved.selector || sel,
      url: window.location.href,
      title: document.title || '',
    };
  }
  const root = resolved.root;
  let content = '';

  if (fmt === 'text') {
    const out = [];
    let len = 0;
    const walkText = (node) => {
      if (len >= rawCap || visitedNodes >= MAX_NODES) { truncatedByBudget = true; return; }
      if (node.nodeType === 3) {
        const txt = collapseInline(node.nodeValue || '');
        if (txt) {
          out.push(txt);
          len += txt.length + 1;
        }
        return;
      }
      if (node.nodeType !== 1) return;
      visitedNodes++;
      if (isSkippedElement(node)) return;
      const tag = String(node.tagName || '').toUpperCase();
      if (tag === 'BR') { out.push('\n'); len += 1; return; }
      const isBlock = BLOCK_TAGS.has(tag);
      if (isBlock) { out.push('\n'); len += 1; }
      for (let i = 0; i < node.childNodes.length; i++) {
        walkText(node.childNodes[i]);
        if (len >= rawCap || visitedNodes >= MAX_NODES) break;
      }
      if (isBlock) { out.push('\n'); len += 1; }
    };
    walkText(root);
    content = normalizeBlocks(out.join(' '));
  } else if (fmt === 'markdown') {
    const parts = [];
    let totalLen = 0;
    let pendingGap = false;
    const NO_SPACE_BEFORE_RE = /^[\s,.;:!?)}\]\u2026'\u2019\u201D]/;
    const NO_SPACE_AFTER_RE = /[\s([{\/'\u2018\u201C-]$/;
    const requestGap = () => {
      if (parts.length > 0) pendingGap = true;
    };
    const push = (s) => {
      if (!s || totalLen >= rawCap) { if (s) truncatedByBudget = true; return; }
      if (pendingGap) {
        pendingGap = false;
        const lastChunk = parts.length > 0 ? parts[parts.length - 1] : '';
        if (lastChunk && !NO_SPACE_AFTER_RE.test(lastChunk) && !NO_SPACE_BEFORE_RE.test(s)) {
          parts.push(' ');
          totalLen += 1;
        }
      }
      parts.push(s);
      totalLen += s.length;
    };
    const renderTable = (tableEl) => {
      const rows = Array.from(tableEl.querySelectorAll('tr')).slice(0, 60);
      if (rows.length === 0) return;
      const outRows = [];
      for (let r = 0; r < rows.length; r++) {
        if (isSkippedElement(rows[r])) continue;
        const cells = Array.from(rows[r].querySelectorAll('th, td')).slice(0, 20)
          .map((c) => collapseInline(c.textContent || '').replace(/\|/g, '\\|'));
        if (cells.length === 0) continue;
        outRows.push(`| ${cells.join(' | ')} |`);
        if (r === 0) {
          outRows.push(`| ${cells.map(() => '---').join(' | ')} |`);
        }
      }
      if (outRows.length > 0) push(`\n\n${outRows.join('\n')}\n\n`);
    };
    const walkMd = (node, listDepth, orderedStack) => {
      if (totalLen >= rawCap || visitedNodes >= MAX_NODES) { truncatedByBudget = true; return; }
      if (node.nodeType === 3) {
        const txt = String(node.nodeValue || '').replace(/\s+/g, ' ');
        if (txt.trim()) push(txt);
        return;
      }
      if (node.nodeType !== 1) return;
      visitedNodes++;
      if (isSkippedElement(node)) return;
      const tag = String(node.tagName || '').toUpperCase();
      if (tag === 'BR') { push('\n'); return; }
      if (tag === 'HR') { push('\n\n---\n\n'); return; }
      if (tag === 'IMG') {
        const alt = collapseInline(node.getAttribute('alt') || '');
        if (alt) { requestGap(); push(`[img: ${alt}]`); requestGap(); }
        return;
      }
      if (tag === 'CANVAS') {
        requestGap();
        push(`[canvas ${node.width || 0}x${node.height || 0}]`);
        requestGap();
        return;
      }
      if (tag === 'PRE') {
        const codeEl = node.querySelector('code');
        const cls = (codeEl && codeEl.className) ? String(codeEl.className) : '';
        const langMatch = cls.match(/language-([A-Za-z0-9_+-]+)/);
        const lang = langMatch ? langMatch[1] : '';
        const codeText = (codeEl ? codeEl.textContent : node.textContent) || '';
        push(`\n\n\`\`\`${lang}\n${codeText.replace(/\n+$/, '')}\n\`\`\`\n\n`);
        return;
      }
      if (tag === 'CODE') {
        const inlineCode = collapseInline(node.textContent || '');
        if (inlineCode) { requestGap(); push(`\`${inlineCode}\``); requestGap(); }
        return;
      }
      if (tag === 'TABLE') {
        renderTable(node);
        return;
      }
      if (/^H[1-6]$/.test(tag)) {
        const lvl = Number(tag[1]);
        const hTxt = collapseInline(node.textContent || '');
        if (hTxt) push(`\n\n${'#'.repeat(lvl)} ${hTxt}\n\n`);
        return;
      }
      if (tag === 'A' && includeLinks) {
        const href = isSafeUrl(node.getAttribute('href'));
        const label = collapseInline(node.textContent || '');
        if (href && label && label !== href) {
          requestGap();
          push(`[${label}](${href})`);
          requestGap();
          return;
        }
        if (label) { requestGap(); push(label); requestGap(); return; }
      }
      if (tag === 'LABEL' || tag === 'BUTTON') {
        const ctrlTxt = collapseInline(node.textContent || '');
        if (ctrlTxt) { requestGap(); push(ctrlTxt); requestGap(); }
        return;
      }
      if (tag === 'BLOCKQUOTE') {
        const bqTxt = normalizeBlocks(node.textContent || '');
        if (bqTxt) push(`\n\n${bqTxt.split('\n').map((l) => `> ${l}`).join('\n')}\n\n`);
        return;
      }
      if (tag === 'UL' || tag === 'OL') {
        push('\n');
        const nextStack = orderedStack.concat([tag === 'OL' ? 1 : 0]);
        for (let i = 0; i < node.childNodes.length; i++) {
          walkMd(node.childNodes[i], listDepth + 1, nextStack);
          if (totalLen >= rawCap || visitedNodes >= MAX_NODES) break;
        }
        push('\n');
        return;
      }
      if (tag === 'LI') {
        const indent = '  '.repeat(Math.max(0, listDepth - 1));
        const top = orderedStack.length > 0 ? orderedStack[orderedStack.length - 1] : 0;
        let marker = '-';
        if (top > 0) {
          marker = `${top}.`;
          orderedStack[orderedStack.length - 1] = top + 1;
        }
        push(`\n${indent}${marker} `);
        for (let i = 0; i < node.childNodes.length; i++) {
          walkMd(node.childNodes[i], listDepth, orderedStack);
          if (totalLen >= rawCap || visitedNodes >= MAX_NODES) break;
        }
        return;
      }
      const isBlock = BLOCK_TAGS.has(tag);
      if (isBlock) {
        push('\n\n');
      } else {
        requestGap();
      }
      const beforeParts = parts.length;
      for (let i = 0; i < node.childNodes.length; i++) {
        walkMd(node.childNodes[i], listDepth, orderedStack);
        if (totalLen >= rawCap || visitedNodes >= MAX_NODES) break;
      }
      if (isBlock) {
        push('\n\n');
      } else if (parts.length > beforeParts) {
        requestGap();
      }
    };
    walkMd(root, 0, []);
    content = normalizeBlocks(parts.join(''));
  } else if (fmt === 'a11y') {
    const lines = [];
    let totalLen = 0;
    const emit = (line) => {
      if (totalLen >= rawCap) { truncatedByBudget = true; return; }
      lines.push(line);
      totalLen += line.length + 1;
    };
    const walkA11y = (node, depth) => {
      if (totalLen >= rawCap || visitedNodes >= MAX_NODES) { truncatedByBudget = true; return; }
      if (node.nodeType === 3) {
        const txt = collapseInline(node.nodeValue || '');
        if (txt && txt.length >= 2) {
          emit(`${'  '.repeat(Math.min(depth, maxDepth))}- text: ${escapeYamlStr(txt.slice(0, 160))}`);
        }
        return;
      }
      if (node.nodeType !== 1) return;
      visitedNodes++;
      if (isSkippedElement(node)) return;
      if (depth > maxDepth) { truncatedByBudget = true; return; }

      const role = getImplicitRole(node);
      if (role) {
        const flags = [];
        if (/^H[1-6]$/.test(node.tagName)) flags.push(`level=${node.tagName[1]}`);
        if (node.disabled || node.getAttribute('aria-disabled') === 'true') flags.push('disabled');
        if (node.tagName === 'INPUT' && (node.type === 'checkbox' || node.type === 'radio')) {
          if (node.checked) flags.push('checked');
        } else if (node.getAttribute('aria-checked') === 'true') {
          flags.push('checked');
        }
        const exp = node.getAttribute('aria-expanded');
        if (exp === 'true' || exp === 'false') flags.push(`expanded=${exp}`);
        if (node.getAttribute('aria-selected') === 'true' || node.selected === true) flags.push('selected');
        if (node.tagName === 'CANVAS') flags.push(`${node.width || 0}x${node.height || 0}`);

        const leafRole = (
          role === 'link' || role === 'button' || role === 'heading' ||
          role === 'img' || role === 'checkbox' || role === 'radio' ||
          role === 'textbox' || role === 'searchbox' || role === 'combobox' ||
          role === 'slider' || role === 'canvas' || role === 'tab'
        );
        const name = (leafRole || node.getAttribute('aria-label') || node.getAttribute('aria-labelledby'))
          ? getAccessibleName(node)
          : '';
        let line = `${'  '.repeat(depth)}- ${role}`;
        if (name) line += ` ${escapeYamlStr(name)}`;
        if (flags.length > 0) line += ` [${flags.join(', ')}]`;
        if (node.tagName === 'INPUT' || node.tagName === 'TEXTAREA' || node.tagName === 'SELECT') {
          const inpType = String(node.getAttribute('type') || '').toLowerCase();
          if (inpType === 'password') {
            line += ' value="[REDACTED]"';
          } else if (inpType !== 'hidden' && inpType !== 'button' && inpType !== 'submit' && inpType !== 'reset' && inpType !== 'checkbox' && inpType !== 'radio') {
            const val = String(node.value || '').trim().slice(0, 80);
            if (val) line += ` value=${escapeYamlStr(val)}`;
          }
        }
        if (includeLinks && role === 'link') {
          const href = isSafeUrl(node.getAttribute('href'));
          if (href) line += ` -> ${href.slice(0, 200)}`;
        }
        emit(line);
        if (leafRole) return;
        for (let i = 0; i < node.childNodes.length; i++) {
          walkA11y(node.childNodes[i], depth + 1);
          if (totalLen >= rawCap || visitedNodes >= MAX_NODES) break;
        }
      } else {
        for (let i = 0; i < node.childNodes.length; i++) {
          walkA11y(node.childNodes[i], depth);
          if (totalLen >= rawCap || visitedNodes >= MAX_NODES) break;
        }
      }
    };
    walkA11y(root, 0);
    content = lines.join('\n').trim();
  } else {
    // Compact stripped DOM extract
    let totalLen = 0;
    const renderDom = (node, depth) => {
      if (totalLen >= rawCap || visitedNodes >= MAX_NODES) { truncatedByBudget = true; return ''; }
      if (node.nodeType === 3) {
        const txt = collapseInline(node.nodeValue || '');
        if (!txt) return '';
        totalLen += txt.length;
        return txt.slice(0, 240);
      }
      if (node.nodeType !== 1) return '';
      visitedNodes++;
      if (isSkippedElement(node)) return '';
      if (depth > maxDepth) { truncatedByBudget = true; return ''; }

      const rawTag = String(node.tagName || '');
      const tag = rawTag.toLowerCase();
      if (tag === 'input' && String(node.getAttribute('type') || '').toLowerCase() === 'hidden') return '';

      const attrs = [];
      for (let i = 0; i < node.attributes.length; i++) {
        const attr = node.attributes[i];
        const aname = attr.name.toLowerCase();
        if (!DOM_ATTRS.has(aname)) continue;
        let aval = attr.value || '';
        if (aname === 'href') {
          aval = isSafeUrl(aval).slice(0, 200);
          if (!aval) continue;
        } else if (aname === 'class') {
          aval = collapseInline(aval).slice(0, 80);
          if (!aval) continue;
        } else {
          aval = collapseInline(aval).slice(0, 120);
        }
        attrs.push(aval === '' && (aname === 'disabled' || aname === 'checked' || aname === 'selected')
          ? aname
          : `${aname}="${escapeHtmlAttr(aval)}"`);
      }
      if (tag === 'input' && String(node.getAttribute('type') || '').toLowerCase() === 'password') {
        attrs.push('value="[REDACTED]"');
      } else if ((tag === 'input' || tag === 'textarea') && node.value) {
        const t = String(node.getAttribute('type') || '').toLowerCase();
        if (t !== 'checkbox' && t !== 'radio' && t !== 'button' && t !== 'submit') {
          attrs.push(`value="${escapeHtmlAttr(String(node.value).slice(0, 80))}"`);
        }
      }
      const attrStr = attrs.length > 0 ? ` ${attrs.join(' ')}` : '';
      if (VOID_TAGS.has(rawTag.toUpperCase())) {
        const s = `<${tag}${attrStr}>`;
        totalLen += s.length;
        return s;
      }
      const childParts = [];
      for (let i = 0; i < node.childNodes.length; i++) {
        const rendered = renderDom(node.childNodes[i], depth + 1);
        if (rendered) childParts.push(rendered);
        if (totalLen >= rawCap || visitedNodes >= MAX_NODES) break;
      }
      const inner = childParts.join(childParts.some((p) => p.startsWith('<')) ? '\n' : ' ').trim();
      if (!inner && attrs.length === 0 && (tag === 'div' || tag === 'span')) return '';
      const outStr = inner.includes('\n')
        ? `<${tag}${attrStr}>\n${inner}\n</${tag}>`
        : `<${tag}${attrStr}>${inner}</${tag}>`;
      totalLen += tag.length * 2 + attrStr.length + 5;
      return outStr;
    };
    content = renderDom(root, 0).trim();
  }

  return {
    ok: true,
    url: window.location.href,
    title: document.title || '',
    selector: resolved.usedSelector,
    format: fmt,
    source_truncated: truncatedByBudget || content.length >= rawCap,
    content: content.slice(0, rawCap),
  };
}

async function _handleReadTabCommand(cmd) {
  const reqId = String(cmd.req_id || '').trim();
  if (!reqId) return;
  const postResult = async (payload) => {
    try {
      await apiFetch('/api/open-tabs/read-result', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload, req_id: reqId }),
      }, 8000);
    } catch (_) {}
  };

  let targetTab = null;
  try {
    if (cmd.tab_id != null) {
      targetTab = await chrome.tabs.get(Number(cmd.tab_id)).catch(() => null);
    } else {
      const allTabs = await chrome.tabs.query({});
      const filt = String(cmd.url_filter || '').trim().toLowerCase();
      if (filt) {
        const altFilt = filt.includes('localhost:')
          ? filt.replace('localhost:', '127.0.0.1:')
          : (filt.includes('127.0.0.1:') ? filt.replace('127.0.0.1:', 'localhost:') : '');
        const matchesUrl = (t) => {
          const u = String(t.url || '').toLowerCase();
          return u && (u.includes(filt) || (altFilt && u.includes(altFilt)));
        };
        targetTab = allTabs.find((t) => t.active && matchesUrl(t)) || allTabs.find(matchesUrl) || null;
      } else {
        const activeTabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true }).catch(() => []);
        targetTab = (activeTabs && activeTabs[0]) || allTabs.find((t) => t.active && /^https?:\/\//i.test(t.url || '')) || null;
      }
    }
  } catch (err) {
    await postResult({ ok: false, error: 'tab_lookup_failed', detail: String(err?.message || err) });
    return;
  }

  if (!targetTab || targetTab.id == null) {
    await postResult({
      ok: false,
      error: 'tab_not_found',
      tab_id: cmd.tab_id ?? null,
      url: cmd.url_filter || '',
      hint: 'No matching open tab was found. Call list_open_tabs to verify tab_id or URL.',
    });
    return;
  }

  const tabUrl = String(targetTab.url || '');
  if (!/^https?:\/\//i.test(tabUrl)) {
    await postResult({
      ok: false,
      error: 'unsupported_url',
      tab_id: targetTab.id,
      window_id: targetTab.windowId,
      title: targetTab.title || '',
      url: tabUrl,
      hint: 'Chrome blocks reading internal browser pages (only http:// and https:// tabs are supported).',
    });
    return;
  }

  if (targetTab.discarded) {
    await postResult({
      ok: false,
      error: 'tab_discarded',
      tab_id: targetTab.id,
      window_id: targetTab.windowId,
      title: targetTab.title || '',
      url: tabUrl,
      hint: 'Tab is sleeping/discarded in Chrome. Call focus_tab first to wake it before reading.',
    });
    return;
  }

  if (!chrome.scripting || typeof chrome.scripting.executeScript !== 'function') {
    await postResult({ ok: false, error: 'scripting_unavailable', tab_id: targetTab.id, url: tabUrl });
    return;
  }

  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId: Number(targetTab.id) },
      args: [{
        format: String(cmd.format || 'markdown'),
        selector: String(cmd.selector || ''),
        max_depth: Number(cmd.max_depth || 12),
        include_links: cmd.include_links !== false,
        raw_cap: Number(cmd.raw_cap || 250000),
      }],
      func: _ccExtractTabContent,
    });
    const out = Array.isArray(results) && results[0] ? results[0].result : null;
    if (!out || typeof out !== 'object') {
      await postResult({
        ok: false,
        error: 'empty_script_result',
        tab_id: targetTab.id,
        window_id: targetTab.windowId,
        title: targetTab.title || '',
        url: tabUrl,
      });
      return;
    }
    await postResult({
      ...out,
      tab_id: targetTab.id,
      window_id: targetTab.windowId,
      title: out.title || targetTab.title || '',
      url: out.url || tabUrl,
    });
  } catch (err) {
    const errDetail = String(err?.message || err);
    let hint = '';
    if (/cannot access|permission|host/i.test(errDetail) && chrome.permissions) {
      let originPattern = '';
      try {
        const u = new URL(tabUrl);
        originPattern = `${u.protocol}//${u.hostname}/*`;
      } catch (_) {}
      let hasAll = null;
      let hasOrigin = null;
      let originCount = null;
      try {
        hasAll = await chrome.permissions.contains({ origins: ['<all_urls>'] });
      } catch (_) {}
      if (originPattern) {
        try {
          hasOrigin = await chrome.permissions.contains({ origins: [originPattern] });
        } catch (_) {}
      }
      try {
        const allPerms = await chrome.permissions.getAll();
        if (Array.isArray(allPerms?.origins)) originCount = allPerms.origins.length;
      } catch (_) {}
      hint = `Chrome blocked host access for ${originPattern || tabUrl} (has_all_urls=${hasAll}, has_origin=${hasOrigin}, granted_origins=${originCount}). Click "Allow All Sites" in the Chat Context Sync popup, or set chrome://extensions -> Chat Context Sync -> Details -> Site access -> On all sites.`;
    }
    const failPayload = {
      ok: false,
      error: 'script_failed',
      detail: errDetail,
      tab_id: targetTab.id,
      window_id: targetTab.windowId,
      title: targetTab.title || '',
      url: tabUrl,
    };
    if (hint) failPayload.hint = hint;
    await postResult(failPayload);
  }
}

let _tabCmdPolling = false;
let _reloadingExtension = false;
async function pollPendingTabCommands() {
  if (_tabCmdPolling || _reloadingExtension) return;
  if (await _isServerOffline()) return;
  _tabCmdPolling = true;
  let shouldRepollNow = false;
  const pollStartedAt = Date.now();
  try {
    const r = await apiFetch('/api/open-tabs/pending?wait_s=20', { skipPortProbe: true }, 24000);
    if (!r.ok) {
      if (r.status >= 500) await _markServerOffline();
      return;
    }
    await _markServerOnline();
    const d = await r.json().catch(() => ({}));
    const cmds = Array.isArray(d.commands) ? d.commands : [];
    for (const cmd of cmds) {
      if (cmd.action === 'focus' && cmd.tab_id != null) {
        try {
          if (cmd.window_id != null) {
            await chrome.windows.update(cmd.window_id, { focused: true });
          }
          await chrome.tabs.update(cmd.tab_id, { active: true });
        } catch (_) {}
      } else if (cmd.action === 'close') {
        try {
          const ids = Array.isArray(cmd.tab_ids) ? cmd.tab_ids.filter((id) => id != null) : (cmd.tab_id != null ? [cmd.tab_id] : []);
          if (ids.length > 0) {
            const snap = await _captureTabsUndo('close', ids);
            await chrome.tabs.remove(ids);
            if (snap) await _pushTabUndo(snap);
            scheduleOpenTabsReport(250, true);
          }
        } catch (_) {}
      } else if (cmd.action === 'discard') {
        try {
          const ids = Array.isArray(cmd.tab_ids) ? cmd.tab_ids.filter((id) => id != null).map(Number) : (cmd.tab_id != null ? [Number(cmd.tab_id)] : []);
          let slept = 0;
          for (const id of ids) {
            if (await _safeDiscardTab(id)) slept++;
          }
          await _reportTabCmdResult('discard', slept > 0, slept > 0 ? `Put ${slept} tab(s) to sleep` : 'Could not sleep tab (active tab or unsupported URL)', { restored_count: slept, failed_count: ids.length - slept });
          scheduleOpenTabsReport(250, true);
        } catch (err) {
          await _reportTabCmdResult('discard', false, `Sleep error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'open' && cmd.url) {
        try {
          if (cmd.discard && cmd.active === false) {
            await _createLazyTab(cmd.window_id, cmd.url, true);
          } else {
            const createOpts = { url: String(cmd.url), active: cmd.active !== false };
            if (cmd.window_id != null) createOpts.windowId = Number(cmd.window_id);
            try {
              await chrome.tabs.create(createOpts);
            } catch (_) {
              if (createOpts.windowId != null) {
                delete createOpts.windowId;
                await chrome.tabs.create(createOpts);
              }
            }
          }
          scheduleOpenTabsReport(400, true);
        } catch (_) {}
      } else if (cmd.action === 'move') {
        try {
          const ids = Array.isArray(cmd.tab_ids) ? cmd.tab_ids.filter((id) => id != null) : (cmd.tab_id != null ? [cmd.tab_id] : []);
          if (ids.length === 0) {
            await _reportTabCmdResult('move', false, 'Move failed: no tab IDs provided', { failed_count: 1 });
          } else {
            const snap = await _captureTabsUndo('move', ids);
            const res = await _moveTabsSafe(ids, cmd.window_id, typeof cmd.index === 'number' ? cmd.index : -1, {
              ungroup: !!cmd.ungroup,
              group_id: cmd.group_id,
              group_title: cmd.group_title,
              group_color: cmd.group_color,
              group_collapsed: cmd.group_collapsed,
            });
            if (snap && res.movedCount > 0) await _pushTabUndo(snap);
            const parts = [];
            if (res.movedCount > 0) parts.push(`Moved ${res.movedCount} tab(s)`);
            else if (res.alreadyHere > 0) parts.push(`${res.alreadyHere} tab(s) already in target window`);
            if (res.groupId != null && cmd.group_title) parts.push(`→ group "${cmd.group_title}"`);
            if (res.discardedCount > 0) parts.push(`(${res.discardedCount} kept sleeping)`);
            if (res.failedCount > 0) parts.push(`(${res.failedCount} failed: ${res.error || 'unknown error'})`);
            if (res.missingCount > 0) parts.push(`(${res.missingCount} already closed)`);
            const ok = res.movedCount > 0 || (res.alreadyHere > 0 && res.failedCount === 0);
            await _reportTabCmdResult(
              'move',
              ok,
              parts.length > 0 ? parts.join(' ') : `Move failed: ${res.error || 'unknown error'}`,
              { restored_count: res.movedCount || res.alreadyHere, failed_count: res.failedCount + res.missingCount, error: ok ? '' : res.error }
            );
            scheduleOpenTabsReport(250, true);
          }
        } catch (err) {
          await _reportTabCmdResult('move', false, `Move error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'group') {
        try {
          const ids = Array.isArray(cmd.tab_ids) ? cmd.tab_ids.filter((id) => id != null) : (cmd.tab_id != null ? [cmd.tab_id] : []);
          if (ids.length === 0 || !chrome.tabs.group) {
            await _reportTabCmdResult('group', false, 'Group failed: no tab IDs or tabGroups API unavailable', { failed_count: ids.length || 1 });
          } else {
            let targetWinId = cmd.window_id != null ? Number(cmd.window_id) : null;
            if (targetWinId == null && cmd.group_id != null && Number(cmd.group_id) >= 0 && chrome.tabGroups?.get) {
              const exG = await chrome.tabGroups.get(Number(cmd.group_id)).catch(() => null);
              if (exG?.windowId != null) targetWinId = exG.windowId;
            }
            const snap = await _captureTabsUndo('group', ids);
            const mv = await _moveTabsSafe(ids, targetWinId, -1, {
              group_id: cmd.group_id,
              group_title: cmd.title || '',
              group_color: cmd.color || '',
              group_collapsed: typeof cmd.collapsed === 'boolean' ? cmd.collapsed : null,
            });
            if (snap && mv.okIds?.length > 0) await _pushTabUndo(snap);
            const ok = mv.okIds?.length > 0 && mv.groupId != null;
            const msg = ok
              ? `Grouped ${mv.okIds.length} tab(s)${cmd.title ? ` into "${cmd.title}"` : ''}${mv.movedCount ? ` (moved ${mv.movedCount})` : ''}${mv.discardedCount ? ` (${mv.discardedCount} kept sleeping)` : ''}`
              : `Group failed: ${mv.error || 'could not group tabs'}`;
            await _reportTabCmdResult('group', ok, msg, { restored_count: mv.okIds?.length || 0, failed_count: mv.failedCount + mv.missingCount, error: ok ? '' : mv.error });
            scheduleOpenTabsReport(250, true);
          }
        } catch (err) {
          await _reportTabCmdResult('group', false, `Group error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'ungroup') {
        try {
          const ids = Array.isArray(cmd.tab_ids) ? cmd.tab_ids.filter((id) => id != null).map(Number) : (cmd.tab_id != null ? [Number(cmd.tab_id)] : []);
          if (ids.length > 0 && chrome.tabs.ungroup) {
            const snap = await _captureTabsUndo('group', ids);
            await chrome.tabs.ungroup(ids);
            if (snap) await _pushTabUndo(snap);
            await _reportTabCmdResult('ungroup', true, `Ungrouped ${ids.length} tab(s)`, { restored_count: ids.length });
            scheduleOpenTabsReport(250, true);
          }
        } catch (err) {
          await _reportTabCmdResult('ungroup', false, `Ungroup error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'toggle_group') {
        try {
          let gid = cmd.group_id != null ? Number(cmd.group_id) : null;
          if (gid == null && cmd.window_id != null && cmd.title && chrome.tabGroups?.query) {
            const grps = await chrome.tabGroups.query({ windowId: Number(cmd.window_id) }).catch(() => []);
            const needle = String(cmd.title).trim().toLowerCase().slice(0, 60);
            const found = grps.find((g) => String(g.title || '').trim().toLowerCase() === needle);
            if (found?.id != null) gid = found.id;
          }
          if (gid != null && chrome.tabGroups?.update) {
            await chrome.tabGroups.update(gid, { collapsed: !!cmd.collapsed });
            await _reportTabCmdResult('toggle_group', true, `${cmd.collapsed ? 'Collapsed' : 'Expanded'} Chrome tab group${cmd.title ? ` "${cmd.title}"` : ''}`, { restored_count: 1 });
            scheduleOpenTabsReport(250, true);
          } else {
            await _reportTabCmdResult('toggle_group', false, `Chrome group "${cmd.title || gid}" not found`, { failed_count: 1 });
          }
        } catch (err) {
          await _reportTabCmdResult('toggle_group', false, `Toggle group error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'compact_subgroup') {
        try {
          const ids = Array.isArray(cmd.tab_ids) ? cmd.tab_ids.filter((id) => id != null).map(Number) : [];
          const aliveIds = [];
          for (const tid of ids) {
            try {
              const t = await chrome.tabs.get(tid);
              if (t?.id != null) aliveIds.push(t.id);
            } catch (_) {}
          }
          if (aliveIds.length > 0) {
            const snap = await _captureTabsUndo('close', aliveIds);
            await chrome.tabs.remove(aliveIds);
            if (snap) await _pushTabUndo(snap);
            await _reportTabCmdResult('compact_subgroup', true, `Compacted "${cmd.title || cmd.sub_group_id}": closed ${aliveIds.length} tab(s) (saved & undoable)`, { restored_count: aliveIds.length });
          } else {
            await _reportTabCmdResult('compact_subgroup', true, `Compacted "${cmd.title || cmd.sub_group_id}" (0 live tabs open)`, { restored_count: 0 });
          }
          scheduleOpenTabsReport(300, true);
        } catch (err) {
          await _reportTabCmdResult('compact_subgroup', false, `Compact error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'reopen_subgroup' && cmd.ghost_id) {
        try {
          const safeColor = _ALLOWED_GROUP_COLORS.has(String(cmd.color || '').toLowerCase()) ? String(cmd.color).toLowerCase() : 'cyan';
          const rawTabs = Array.isArray(cmd.tabs) ? cmd.tabs.filter((t) => t && t.url && /^https?:\/\//i.test(t.url)) : [];
          if (rawTabs.length === 0) {
            await _reportTabCmdResult('reopen_subgroup', false, `Sub-group "${cmd.sub_title || cmd.sub_group_id}" has no URLs to reopen`, { failed_count: 1 });
          } else {
            const allLive = await chrome.tabs.query({});
            const liveById = new Map();
            const liveByKey = new Map();
            const liveByUrl = new Map();
            for (const lt of allLive) {
              if (lt.id == null) continue;
              const ltUrl = String(lt.url || lt.pendingUrl || '').trim();
              liveById.set(lt.id, lt);
              const ck = _canonTabKey(ltUrl, '');
              if (ck) {
                if (!liveByKey.has(ck)) liveByKey.set(ck, []);
                liveByKey.get(ck).push(lt);
              }
              if (ltUrl) {
                if (!liveByUrl.has(ltUrl)) liveByUrl.set(ltUrl, []);
                liveByUrl.get(ltUrl).push(lt);
              }
            }
            let targetWinId = null;
            if (cmd.target_window_id != null && !cmd.force_new_window) {
              try {
                const ew = await chrome.windows.get(Number(cmd.target_window_id));
                if (ew?.id != null) targetWinId = ew.id;
              } catch (_) {}
            }
            const claimedIds = new Set();
            const seenClosedKeys = new Set();
            const matchedLive = [];
            const closedToOpen = [];
            const tabIdMap = {};
            for (const entry of rawTabs) {
              const ek = _canonTabKey(entry.url, entry.chat_id) || entry.dup_key || '';
              let hit = null;
              if (entry.tab_id != null && liveById.has(Number(entry.tab_id)) && !claimedIds.has(Number(entry.tab_id))) {
                const cand = liveById.get(Number(entry.tab_id));
                const candUrl = String(cand.url || cand.pendingUrl || '').trim();
                const ck = _canonTabKey(candUrl, '');
                if (!ek || ck === ek || candUrl === entry.url) hit = cand;
              }
              if (!hit && ek && liveByKey.has(ek)) hit = liveByKey.get(ek).find((c) => !claimedIds.has(c.id)) || null;
              if (!hit && entry.dup_key && liveByKey.has(entry.dup_key)) hit = liveByKey.get(entry.dup_key).find((c) => !claimedIds.has(c.id)) || null;
              if (!hit && entry.url && liveByUrl.has(entry.url)) hit = liveByUrl.get(entry.url).find((c) => !claimedIds.has(c.id)) || null;
              if (hit) {
                claimedIds.add(hit.id);
                matchedLive.push({ tab: hit, entry, key: ek, wasSleeping: _isSleepingTab(hit) });
                if (ek) tabIdMap[ek] = hit.id;
                if (entry.dup_key) tabIdMap[entry.dup_key] = hit.id;
                tabIdMap[entry.url] = hit.id;
              } else if (!seenClosedKeys.has(ek || entry.url)) {
                seenClosedKeys.add(ek || entry.url);
                closedToOpen.push({ entry, key: ek });
              }
            }
            const snap = matchedLive.length > 0 ? await _captureTabsUndo('move', matchedLive.map((m) => m.tab.id)) : null;
            const sleepIds = new Set(matchedLive.filter((m) => m.wasSleeping).map((m) => m.tab.id));
            let discardedCount = 0;
            let movedCount = 0;
            let openedCount = 0;
            let adoptedTabId = null;
            const finalTabIds = [];
            for (const m of matchedLive) {
              if (m.wasSleeping && !m.tab.discarded && !m.tab.active) {
                if (await _safeDiscardTab(m.tab.id)) discardedCount++;
              }
            }
            if (targetWinId == null) {
              if (matchedLive.length > 0) {
                const seed = matchedLive.find((m) => !m.wasSleeping) || matchedLive[0];
                const win = await chrome.windows.create({ tabId: seed.tab.id, focused: true });
                targetWinId = win?.id ?? seed.tab.windowId;
                adoptedTabId = seed.tab.id;
                finalTabIds.push(seed.tab.id);
                if (seed.tab.windowId !== targetWinId) movedCount++;
              } else if (closedToOpen.length > 0) {
                const firstClosed = closedToOpen.shift();
                const win = await chrome.windows.create({ url: String(firstClosed.entry.url), focused: true });
                targetWinId = win?.id ?? null;
                const created = Array.isArray(win?.tabs) ? win.tabs[0] : null;
                if (created?.id != null) {
                  finalTabIds.push(created.id);
                  if (firstClosed.key) tabIdMap[firstClosed.key] = created.id;
                  if (firstClosed.entry.dup_key) tabIdMap[firstClosed.entry.dup_key] = created.id;
                  tabIdMap[firstClosed.entry.url] = created.id;
                }
                openedCount++;
              }
            } else {
              await chrome.windows.update(targetWinId, { focused: true }).catch(() => {});
            }
            if (targetWinId != null) {
              const toMove = matchedLive.filter((m) => m.tab.id !== adoptedTabId && Number(m.tab.windowId) !== Number(targetWinId));
              const confirmedOkIds = new Set(matchedLive.filter((m) => m.tab.id === adoptedTabId || Number(m.tab.windowId) === Number(targetWinId)).map((m) => m.tab.id));
              let reopenMoveErr = '';
              if (toMove.length > 0) {
                const mv = await _moveTabsSafe(toMove.map((m) => m.tab.id), targetWinId, -1);
                movedCount += mv.movedCount;
                discardedCount += mv.discardedCount;
                if (mv.error) reopenMoveErr = mv.error;
                for (const id of (mv.okIds || [])) confirmedOkIds.add(id);
              }
              for (const m of matchedLive) {
                if (confirmedOkIds.has(m.tab.id)) finalTabIds.push(m.tab.id);
              }
              const lazyClosed = matchedLive.length > 0 || closedToOpen.length > 2;
              for (const c of closedToOpen) {
                const created = await _createLazyTab(targetWinId, c.entry.url, lazyClosed);
                if (created?.id != null) {
                  finalTabIds.push(created.id);
                  if (lazyClosed) discardedCount++;
                  if (c.key) tabIdMap[c.key] = created.id;
                  if (c.entry.dup_key) tabIdMap[c.entry.dup_key] = created.id;
                  tabIdMap[c.entry.url] = created.id;
                }
                openedCount++;
              }
              await _findOrCreateGroupInWindow(targetWinId, finalTabIds, {
                title: String(cmd.sub_title || cmd.sub_group_id || 'Aspect').slice(0, 60),
                color: safeColor,
                collapsed: false,
              }).catch(() => {});
              for (const sid of sleepIds) {
                if (sid !== adoptedTabId) {
                  if (await _safeDiscardTab(sid)) discardedCount++;
                }
              }
              if (snap && movedCount > 0) await _pushTabUndo(snap);
              await apiFetch(`/api/open-tabs/ghosts/${encodeURIComponent(cmd.ghost_id)}/bound`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  window_id: targetWinId,
                  only_if_window_unset: !!cmd.force_new_window,
                  moved_count: movedCount,
                  opened_count: openedCount,
                  discarded_count: discardedCount,
                  tab_id_map: tabIdMap,
                }),
              }, 4000).catch(() => {});
              await _reportTabCmdResult(
                'reopen_subgroup',
                !reopenMoveErr || (movedCount + openedCount) > 0,
                `Reopened "${cmd.sub_title}": moved ${movedCount}, opened ${openedCount}${discardedCount ? ` (${discardedCount} kept sleeping)` : ''}${reopenMoveErr ? ` [warn: ${reopenMoveErr}]` : ''}`,
                { restored_count: movedCount + openedCount, error: reopenMoveErr }
              );
              scheduleOpenTabsReport(350, true);
            }
          }
        } catch (err) {
          await _reportTabCmdResult('reopen_subgroup', false, `Reopen aspect error: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'undo') {
        try {
          await _undoLastTabAction(String(cmd.undo_action || '').trim().toLowerCase());
        } catch (err) {
          console.warn('[chat-context] undo command failed:', err?.message || err);
        }
      } else if (cmd.action === 'close_window' && cmd.window_id != null) {
        try {
          const winTabs = await chrome.tabs.query({ windowId: Number(cmd.window_id) }).catch(() => []);
          const ids = winTabs.map((t) => t.id).filter((id) => id != null);
          const snap = ids.length > 0 ? await _captureTabsUndo('close', ids) : null;
          await chrome.windows.remove(Number(cmd.window_id));
          if (snap) await _pushTabUndo(snap);
          await _reportTabCmdResult('close_window', true, `Closed window ${cmd.window_id} (${ids.length} tab(s), undoable)`);
          scheduleOpenTabsReport(300, true);
        } catch (err) {
          await _reportTabCmdResult('close_window', false, `Close window ${cmd.window_id} failed: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'apply_ghost_window' && cmd.ghost_id) {
        try {
          const safeColor = _ALLOWED_GROUP_COLORS.has(String(cmd.color || '').toLowerCase()) ? String(cmd.color).toLowerCase() : 'blue';
          const canonKey = _canonTabKey;
          const subGroups = Array.isArray(cmd.sub_groups) ? cmd.sub_groups : [];
          const sgMap = new Map(subGroups.filter((s) => s && s.id).map((s) => [String(s.id), s]));
          const compactedSgs = new Set(subGroups.filter((s) => s && s.id && s.compacted).map((s) => String(s.id)));

          const rawTabs = Array.isArray(cmd.tabs)
            ? cmd.tabs.filter((t) => t && t.url && /^https?:\/\//i.test(t.url) && !compactedSgs.has(String(t.sub_group || '')))
            : [];
          if (rawTabs.length > 0) {
            const allLive = await chrome.tabs.query({});
            const liveById = new Map();
            const liveByKey = new Map();
            const liveByUrl = new Map();
            for (const lt of allLive) {
              if (lt.id == null) continue;
              const ltUrl = String(lt.url || lt.pendingUrl || '').trim();
              liveById.set(lt.id, lt);
              const ck = canonKey(ltUrl, '');
              if (ck) {
                if (!liveByKey.has(ck)) liveByKey.set(ck, []);
                liveByKey.get(ck).push(lt);
              }
              if (ltUrl) {
                if (!liveByUrl.has(ltUrl)) liveByUrl.set(ltUrl, []);
                liveByUrl.get(ltUrl).push(lt);
              }
            }

            let targetWinId = null;
            if (cmd.target_window_id != null && !cmd.force_new_window) {
              try {
                const existingWin = await chrome.windows.get(Number(cmd.target_window_id));
                if (existingWin?.id != null) targetWinId = existingWin.id;
              } catch (_) {}
            }

            const claimedIds = new Set();
            const seenClosedKeys = new Set();
            const matchedLive = [];
            const closedToOpen = [];
            const tabIdMap = {};

            for (const entry of rawTabs) {
              const ek = canonKey(entry.url, entry.chat_id) || entry.dup_key || '';
              let hit = null;
              if (entry.tab_id != null && liveById.has(Number(entry.tab_id)) && !claimedIds.has(Number(entry.tab_id))) {
                const cand = liveById.get(Number(entry.tab_id));
                const candUrl = String(cand.url || cand.pendingUrl || '').trim();
                const ck = canonKey(candUrl, '');
                if (!ek || ck === ek || candUrl === entry.url) hit = cand;
              }
              if (!hit && ek && liveByKey.has(ek)) {
                hit = liveByKey.get(ek).find((c) => !claimedIds.has(c.id)) || null;
              }
              if (!hit && entry.dup_key && liveByKey.has(entry.dup_key)) {
                hit = liveByKey.get(entry.dup_key).find((c) => !claimedIds.has(c.id)) || null;
              }
              if (!hit && entry.url && liveByUrl.has(entry.url)) {
                hit = liveByUrl.get(entry.url).find((c) => !claimedIds.has(c.id)) || null;
              }
              if (hit) {
                claimedIds.add(hit.id);
                matchedLive.push({ tab: hit, entry, key: ek, wasSleeping: _isSleepingTab(hit) });
                if (ek) tabIdMap[ek] = hit.id;
                if (entry.dup_key) tabIdMap[entry.dup_key] = hit.id;
                tabIdMap[entry.url] = hit.id;
              } else if (!seenClosedKeys.has(ek || entry.url)) {
                seenClosedKeys.add(ek || entry.url);
                closedToOpen.push({ entry, key: ek });
              }
            }

            if (matchedLive.length > 0 || closedToOpen.length > 0) {
              const snap = matchedLive.length > 0
                ? await _captureTabsUndo('move', matchedLive.map((m) => m.tab.id))
                : null;

              const sleepTabIds = new Set(matchedLive.filter((m) => m.wasSleeping).map((m) => m.tab.id));
              let discardedCount = 0;

              // Pre-discard lazy unloaded Brave tabs BEFORE moving so Chromium moves them
              // as lightweight discarded tabs instead of reloading 15+ renderers simultaneously.
              for (const m of matchedLive) {
                if (m.wasSleeping && !m.tab.discarded && !m.tab.active) {
                  if (await _safeDiscardTab(m.tab.id)) discardedCount++;
                }
              }

              let adoptedTabId = null;
              const finalTabIds = [];
              let movedCount = 0;
              let openedCount = 0;

              if (targetWinId == null) {
                if (matchedLive.length > 0) {
                  // Prefer seeding the new window with an already-awake tab to avoid waking a sleeping one.
                  const awakeSeed = matchedLive.find((m) => !m.wasSleeping) || matchedLive[0];
                  const firstLive = awakeSeed.tab;
                  const win = await chrome.windows.create({ tabId: firstLive.id, focused: true });
                  targetWinId = win?.id ?? firstLive.windowId;
                  adoptedTabId = firstLive.id;
                  finalTabIds.push(firstLive.id);
                  if (firstLive.windowId !== targetWinId) movedCount++;
                } else if (closedToOpen.length > 0) {
                  const firstClosed = closedToOpen.shift();
                  const win = await chrome.windows.create({ url: String(firstClosed.entry.url), focused: true });
                  targetWinId = win?.id ?? null;
                  const created = Array.isArray(win?.tabs) ? win.tabs[0] : null;
                  if (created?.id != null) {
                    finalTabIds.push(created.id);
                    if (firstClosed.key) tabIdMap[firstClosed.key] = created.id;
                    if (firstClosed.entry.dup_key) tabIdMap[firstClosed.entry.dup_key] = created.id;
                    tabIdMap[firstClosed.entry.url] = created.id;
                  }
                  openedCount++;
                }
              } else {
                await chrome.windows.update(targetWinId, { focused: true }).catch(() => {});
              }

              if (targetWinId != null) {
                const finalTabIdsBySg = new Map();
                const addFinal = (sgKey, tid) => {
                  if (tid == null) return;
                  const k = String(sgKey || '');
                  if (!finalTabIdsBySg.has(k)) finalTabIdsBySg.set(k, []);
                  finalTabIdsBySg.get(k).push(tid);
                };
                if (adoptedTabId != null) {
                  const seedMatch = matchedLive.find((m) => m.tab.id === adoptedTabId);
                  addFinal(seedMatch?.entry?.sub_group || '', adoptedTabId);
                }
                const toMove = matchedLive.filter((m) => m.tab.id !== adoptedTabId && Number(m.tab.windowId) !== Number(targetWinId));
                const confirmedApplyIds = new Set(matchedLive.filter((m) => m.tab.id === adoptedTabId || Number(m.tab.windowId) === Number(targetWinId)).map((m) => m.tab.id));
                let applyMoveErr = '';
                if (toMove.length > 0) {
                  const mv = await _moveTabsSafe(toMove.map((m) => m.tab.id), targetWinId, -1);
                  movedCount += mv.movedCount;
                  discardedCount += mv.discardedCount;
                  if (mv.error) applyMoveErr = mv.error;
                  for (const id of (mv.okIds || [])) confirmedApplyIds.add(id);
                }
                for (const m of matchedLive) {
                  if (confirmedApplyIds.has(m.tab.id)) {
                    finalTabIds.push(m.tab.id);
                    addFinal(m.entry?.sub_group || '', m.tab.id);
                  }
                }

                // Reopen closed tabs lazily (discarded after URL attaches) so Brave doesn't OOM-crash.
                const lazyClosed = (matchedLive.length > 0) || closedToOpen.length > 2;
                for (const c of closedToOpen) {
                  const created = await _createLazyTab(targetWinId, c.entry.url, lazyClosed);
                  if (created?.id != null) {
                    finalTabIds.push(created.id);
                    addFinal(c.entry?.sub_group || '', created.id);
                    if (lazyClosed) discardedCount++;
                    if (c.key) tabIdMap[c.key] = created.id;
                    if (c.entry.dup_key) tabIdMap[c.entry.dup_key] = created.id;
                    tabIdMap[c.entry.url] = created.id;
                  }
                  openedCount++;
                }

                // Group General tabs under ghost title/color and each non-compacted sub-group independently.
                if (chrome.tabs.group) {
                  for (const [sgId, sgTabIds] of finalTabIdsBySg.entries()) {
                    const uniqIds = [...new Set(sgTabIds.filter((id) => id != null))];
                    if (uniqIds.length === 0) continue;
                    const sgMeta = sgId ? sgMap.get(sgId) : null;
                    try {
                      await _findOrCreateGroupInWindow(targetWinId, uniqIds, {
                        title: sgMeta ? sgMeta.title : String(cmd.title || '').slice(0, 60),
                        color: sgMeta ? sgMeta.color : safeColor,
                        collapsed: sgMeta ? !!sgMeta.collapsed : null,
                      });
                    } catch (_) {}
                  }
                }

                // Re-sleep any originally-sleeping inactive tab that Brave tried to wake during move/group.
                for (const tid of sleepTabIds) {
                  if (tid !== adoptedTabId) {
                    if (await _safeDiscardTab(tid)) discardedCount++;
                  }
                }

                if (snap && movedCount > 0) await _pushTabUndo(snap);

                await apiFetch(`/api/open-tabs/ghosts/${encodeURIComponent(cmd.ghost_id)}/bound`, {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    window_id: targetWinId,
                    moved_count: movedCount,
                    opened_count: openedCount,
                    discarded_count: discardedCount,
                    tab_id_map: tabIdMap,
                  }),
                }, 4000).catch(() => {});
                await _reportTabCmdResult(
                  'apply_ghost_window',
                  !applyMoveErr || (movedCount + openedCount) > 0,
                  `Ghost "${cmd.title}": moved ${movedCount}, opened ${openedCount}${discardedCount ? ` (${discardedCount} kept sleeping)` : ''}${compactedSgs.size ? ` (${compactedSgs.size} compacted skipped)` : ''}${applyMoveErr ? ` [warn: ${applyMoveErr}]` : ''}`,
                  { moved: movedCount, opened: openedCount, discarded: discardedCount, error: applyMoveErr }
                );
                scheduleOpenTabsReport(350, true);
              }
            }
          }
        } catch (err) {
          await _reportTabCmdResult('apply_ghost_window', false, `Apply ghost failed: ${err?.message || err}`, { failed_count: 1, error: String(err?.message || err) });
        }
      } else if (cmd.action === 'restore_window') {
        try {
          const tabsList = Array.isArray(cmd.tabs) ? cmd.tabs.filter((t) => t && t.url && /^https?:\/\//i.test(t.url)) : [];
          if (tabsList.length > 0) {
            const first = tabsList[0];
            const win = await chrome.windows.create({ url: String(first.url), focused: cmd.focused !== false });
            const createdTabs = [];
            if (Array.isArray(win?.tabs) && win.tabs[0]) createdTabs.push(win.tabs[0]);
            const shouldLazy = tabsList.length > 2;
            let discardedCount = 0;
            for (let i = 1; i < tabsList.length; i++) {
              const created = await _createLazyTab(win?.id, tabsList[i].url, shouldLazy);
              if (created) {
                createdTabs.push(created);
                if (shouldLazy) discardedCount++;
              } else {
                createdTabs.push(null);
              }
            }
            if (chrome.tabs.group && createdTabs.length > 0) {
              const byGroup = {};
              for (let i = 0; i < tabsList.length && i < createdTabs.length; i++) {
                const gTitle = String(tabsList[i].group_title || '').trim();
                const gColor = String(tabsList[i].group_color || '').trim();
                const gKey = gTitle || (gColor ? `__color_${gColor}` : '');
                if (!gKey) continue;
                const tid = createdTabs[i]?.id;
                if (tid == null) continue;
                if (!byGroup[gKey]) {
                  byGroup[gKey] = {
                    title: gTitle,
                    color: gColor || 'grey',
                    collapsed: !!tabsList[i].group_collapsed,
                    tabIds: [],
                  };
                }
                byGroup[gKey].tabIds.push(tid);
              }
              for (const g of Object.values(byGroup)) {
                if (g.tabIds.length === 0) continue;
                try {
                  const gid = await chrome.tabs.group({
                    tabIds: g.tabIds,
                    createProperties: win?.id != null ? { windowId: win.id } : undefined,
                  });
                  if (chrome.tabGroups?.update) {
                    const meta = { collapsed: g.collapsed };
                    if (g.title) meta.title = g.title.slice(0, 60);
                    if (g.color) meta.color = g.color;
                    await chrome.tabGroups.update(gid, meta).catch(() => {});
                  }
                } catch (_) {}
              }
            }
            await _reportTabCmdResult(
              'restore_window',
              true,
              `Restored ${createdTabs.filter(Boolean).length}/${tabsList.length} tab(s)${discardedCount ? ` (${discardedCount} kept sleeping)` : ''}`,
              { opened: createdTabs.filter(Boolean).length, discarded: discardedCount }
            );
            scheduleOpenTabsReport(500, true);
          }
        } catch (_) {}
      } else if (cmd.action === 'handover' && cmd.tab_id != null) {
        try {
          if (cmd.window_id != null) {
            await chrome.windows.update(cmd.window_id, { focused: true });
          }
          await chrome.tabs.update(cmd.tab_id, { active: true });
          const rawDraft = String(cmd.text || '');
          const draftText = rawDraft.length > 32000
            ? rawDraft.slice(0, 32000) + `\n\n[... handover truncated from ${rawDraft.length} chars]`
            : rawDraft;
          if (draftText && chrome.scripting?.executeScript) {
            await new Promise((res) => setTimeout(res, 220));
            // Strictly insert-only: never clicks Send or submits
            await chrome.scripting.executeScript({
              target: { tabId: Number(cmd.tab_id) },
              args: [draftText],
              func: (text) => {
                const selectors = [
                  'div.ql-editor[contenteditable="true"]',
                  'rich-textarea [contenteditable="true"]',
                  'div#prompt-textarea[contenteditable="true"]',
                  'textarea#prompt-textarea',
                  'div.ProseMirror[contenteditable="true"]',
                  '[contenteditable="true"][role="textbox"]',
                  'textarea',
                ];
                let el = null;
                for (const sel of selectors) {
                  const found = document.querySelector(sel);
                  if (found && found.offsetParent !== null) {
                    el = found;
                    break;
                  }
                }
                if (el) {
                  el.focus();
                  if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
                    const start = el.selectionStart ?? el.value.length;
                    const end = el.selectionEnd ?? el.value.length;
                    el.setRangeText(text, start, end, 'end');
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                  } else {
                    const selObj = window.getSelection();
                    if (selObj) {
                      const range = document.createRange();
                      range.selectNodeContents(el);
                      range.collapse(false);
                      selObj.removeAllRanges();
                      selObj.addRange(range);
                    }
                    const inserted = document.execCommand('insertText', false, text);
                    if (!inserted) {
                      el.textContent = (el.textContent || '') + text;
                      el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
                    }
                  }
                }
                try { navigator.clipboard?.writeText?.(text).catch(() => {}); } catch (_) {}
              },
            }).catch(() => {});
          }
        } catch (_) {}
      } else if (cmd.action === 'read_tab' && cmd.req_id) {
        await _handleReadTabCommand(cmd);
      } else if (cmd.action === 'reload_extension') {
        try {
          if (chrome.runtime?.reload) {
            _reloadingExtension = true;
            chrome.runtime.reload();
          }
        } catch (_) {
          _reloadingExtension = false;
        }
      } else if (cmd.action === 'refresh') {
        await reportOpenChatTabs(true);
      }
    }
    if (!_reloadingExtension && (cmds.length > 0 || (Date.now() - pollStartedAt) >= 1000)) {
      shouldRepollNow = true;
    }
  } catch (_) {
    await _markServerOffline();
  } finally {
    _tabCmdPolling = false;
    if (shouldRepollNow && !_reloadingExtension) {
      setTimeout(() => {
        pollPendingTabCommands().catch(() => {});
      }, 1500);
    }
  }
}

try {
  chrome.alarms?.onAlarm?.addListener((alarm) => {
    if (alarm?.name === CANVAS_PATCH_ALARM) {
      pollPendingCanvasPatches().catch(() => {});
      pollPendingDomRequests().catch(() => {});
      pollPendingTabCommands().catch(() => {});
    }
  });
  chrome.runtime?.onInstalled?.addListener(() => _ensureCanvasPatchAlarm());
  chrome.runtime?.onStartup?.addListener(() => {
    _clearTabUndo();
    _ensureCanvasPatchAlarm();
  });
  chrome.tabs?.onActivated?.addListener(() => {
    pollPendingCanvasPatches().catch(() => {});
    pollPendingDomRequests().catch(() => {});
    pollPendingTabCommands().catch(() => {});
  });
  _ensureCanvasPatchAlarm();
} catch (_) {}

// Awake poll interval (4s) with 1.5s canvas-patch cooldown; MV3 alarm + tab activation resume after SW idle suspension
setInterval(() => {
  pollPendingCanvasPatches().catch(() => {});
  pollPendingDomRequests().catch(() => {});
  pollPendingTabCommands().catch(() => {});
  ensureOpenTabsSynced().catch(() => {});
}, 4000);


// ── Media Harvesting Relay (content.js -> background fetch -> local /api/media/upload) ──
function _arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  const parts = [];
  for (let i = 0; i < bytes.length; i += chunkSize) {
    parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize)));
  }
  return btoa(parts.join(''));
}

function _isPrivateIpv4(ip) {
  const parts = ip.split('.').map(Number);
  if (parts.length !== 4 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return false;
  const [a, b] = parts;
  return (
    a === 0 ||
    a === 10 ||
    a === 127 ||
    (a === 100 && b >= 64 && b <= 127) ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168)
  );
}

function _isBlockedMediaUrl(rawUrl) {
  let u;
  try {
    u = new URL(rawUrl);
  } catch (_) {
    return true;
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return true;
  const host = (u.hostname || '').toLowerCase().replace(/^\[|\]$/g, '');
  if (!host) return true;
  if (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local') || host.endsWith('.internal')) return true;
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) && _isPrivateIpv4(host)) return true;
  // Block loopback, link-local, ULA, unspecified, and IPv4-mapped private IPv6 literals
  if (
    host === '::' ||
    host === '::1' ||
    host.startsWith('fc') ||
    host.startsWith('fd') ||
    host.startsWith('fe8') ||
    host.startsWith('fe9') ||
    host.startsWith('fea') ||
    host.startsWith('feb') ||
    host.startsWith('::ffff:0:') ||
    /^0{1,4}(?::0{1,4}){5}:ffff:/i.test(host) ||
    /^0{1,4}(?::0{1,4}){6}:0{0,3}[01]$/i.test(host)
  ) {
    return true;
  }
  const v4MappedDot = host.match(/^(?:0{1,4}(?::0{1,4}){4}:|::)ffff:(\d{1,3}(?:\.\d{1,3}){3})$/i);
  if (v4MappedDot && _isPrivateIpv4(v4MappedDot[1])) return true;
  const v4MappedHex = host.match(/^(?:0{1,4}(?::0{1,4}){4}:|::)ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})$/i);
  if (v4MappedHex) {
    const hi = parseInt(v4MappedHex[1], 16);
    const lo = parseInt(v4MappedHex[2], 16);
    const ipv4 = `${(hi >> 8) & 0xff}.${hi & 0xff}.${(lo >> 8) & 0xff}.${lo & 0xff}`;
    if (_isPrivateIpv4(ipv4)) return true;
  }
  return false;
}

const TRUSTED_MEDIA_CRED_RE = /(?:^|\.)(?:googleusercontent\.com|gstatic\.com|google\.com|oaiusercontent\.com|openai\.com|chatgpt\.com|claude\.ai|claudeusercontent\.com|anthropic\.com|perplexity\.ai|x\.ai|grok\.com|deepseek\.com|mistral\.ai|poe\.com|poecdn\.net|qwen\.ai|moonshot\.cn|kimi\.com|kimi\.ai|meta\.ai|fbcdn\.net|huggingface\.co|duckduckgo\.com|duck\.ai|bing\.com|microsoft\.com)$/i;

function _isTrustedMediaOrigin(rawUrl) {
  try {
    const u = new URL(rawUrl);
    return u.protocol === 'https:' && TRUSTED_MEDIA_CRED_RE.test(u.hostname.toLowerCase());
  } catch (_) {
    return false;
  }
}

async function _readResponseBytesCapped(resp, maxBytes) {
  if (resp.body && typeof resp.body.getReader === 'function') {
    const reader = resp.body.getReader();
    const chunks = [];
    let total = 0;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!value || value.byteLength === 0) continue;
        total += value.byteLength;
        if (total > maxBytes) {
          try { await reader.cancel(); } catch (_) {}
          return { exceeded: true, buffer: null };
        }
        chunks.push(value);
      }
    } finally {
      try { reader.releaseLock(); } catch (_) {}
    }
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.byteLength;
    }
    return { exceeded: false, buffer: merged.buffer };
  }
  const buf = await resp.arrayBuffer();
  if (buf.byteLength > maxBytes) return { exceeded: true, buffer: null };
  return { exceeded: false, buffer: buf };
}

async function _fetchAndUploadMedia(payload) {
  const src = String(payload?.source_url || '');
  if (!/^https?:\/\//i.test(src) || _isBlockedMediaUrl(src)) {
    return { ok: false, error: 'Unsupported or blocked source_url for background fetch' };
  }
  const maxMb = Math.max(1, Math.min(100, Number(payload?.max_image_mb) || 15));
  const maxBytes = maxMb * 1024 * 1024;
  const allowCreds = _isTrustedMediaOrigin(src);
  let resp = null;
  try {
    resp = await fetchWithTimeout(src, { credentials: allowCreds ? 'include' : 'omit' }, 20000);
    if (resp && resp.url && _isBlockedMediaUrl(resp.url)) {
      return { ok: false, error: 'Blocked redirect target URL for background fetch' };
    }
    if (!resp.ok && allowCreds) {
      resp = await fetchWithTimeout(src, { credentials: 'omit' }, 20000);
      if (resp && resp.url && _isBlockedMediaUrl(resp.url)) {
        return { ok: false, error: 'Blocked redirect target URL for background fetch' };
      }
    }
  } catch (_) {
    if (allowCreds) {
      resp = await fetchWithTimeout(src, { credentials: 'omit' }, 20000);
      if (resp && resp.url && _isBlockedMediaUrl(resp.url)) {
        return { ok: false, error: 'Blocked redirect target URL for background fetch' };
      }
    }
  }
  if (!resp || !resp.ok) {
    return { ok: false, error: `Image fetch failed (HTTP ${resp ? resp.status : 0})` };
  }
  const cl = Number(resp.headers.get('content-length') || 0);
  if (Number.isFinite(cl) && cl > maxBytes) {
    return { ok: true, skipped: true, reason: `Image exceeds max_image_mb (${maxMb} MB)` };
  }
  const mime = (resp.headers.get('content-type') || payload?.mime_type || 'image/png').split(';')[0].trim();
  const { exceeded, buffer: buf } = await _readResponseBytesCapped(resp, maxBytes);
  if (exceeded) {
    return { ok: true, skipped: true, reason: `Image exceeds max_image_mb (${maxMb} MB)` };
  }
  if (!buf || buf.byteLength === 0) {
    return { ok: false, error: 'Fetched image was empty' };
  }
  const b64 = _arrayBufferToBase64(buf);
  const upResp = await apiFetch('/api/media/upload', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      chat_id: payload?.chat_id || '',
      role: payload?.role || 'unknown',
      source_url: src.slice(0, 1000),
      mime_type: mime,
      alt_text: String(payload?.alt_text || '').slice(0, 300),
      data_b64: `data:${mime};base64,${b64}`,
    }),
  }, 30000);
  if (!upResp.ok) {
    const txt = await upResp.text().catch(() => '');
    return { ok: false, status: upResp.status, error: formatHttpError(upResp.status, upResp.statusText, txt) };
  }
  return upResp.json();
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!sender || sender.id !== chrome.runtime.id) return false;
  if (!msg || (msg.action !== 'UPLOAD_MEDIA' && msg.action !== 'GET_STORAGE_SETTINGS' && msg.action !== 'FETCH_AND_UPLOAD_MEDIA')) return false;
  if (msg.action === 'GET_STORAGE_SETTINGS') {
    apiFetch('/api/storage/settings', {}, 8000)
      .then(async (r) => {
        if (!r.ok) {
          const txt = await r.text().catch(() => '');
          return sendResponse({ ok: false, status: r.status, error: formatHttpError(r.status, r.statusText, txt) });
        }
        const data = await r.json();
        sendResponse({ ok: true, settings: data.settings || data });
      })
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }
  if (msg.action === 'FETCH_AND_UPLOAD_MEDIA') {
    _fetchAndUploadMedia(msg.payload || {})
      .then((data) => sendResponse(data))
      .catch((err) => sendResponse(makeErrorResponse(err)));
    return true;
  }
  apiFetch('/api/media/upload', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(msg.payload || {}),
  }, 30000)
    .then(async (r) => {
      if (!r.ok) {
        const txt = await r.text().catch(() => '');
        return sendResponse({ ok: false, status: r.status, error: formatHttpError(r.status, r.statusText, txt) });
      }
      const data = await r.json();
      sendResponse(data);
    })
    .catch((err) => sendResponse(makeErrorResponse(err)));
  return true;
});
