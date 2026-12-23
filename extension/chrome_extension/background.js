// Background service worker for Chat Context Sync & Context Drawer (v2.2.0)
// Auto-discovers active local server port (scans 8767..8772, fallback 8765..8766)

const CANDIDATE_PORTS = [8767, 8768, 8769, 8770, 8771, 8772, 8765, 8766];
const BASE_URL_CACHE_TTL_MS = 45_000;
const NATIVE_HOST_NAME = 'com.jarrod.chatcontext';

const AI_TAB_URL_RE = /^https:\/\/(gemini\.google\.com|claude\.ai|chatgpt\.com|chat\.openai\.com|notebooklm\.google\.com|notebook\.google\.com|(www\.)?perplexity\.ai|grok\.com|chat\.deepseek\.com|chat\.mistral\.ai|aistudio\.google\.com|copilot\.microsoft\.com|poe\.com|chat\.qwen\.ai|kimi\.moonshot\.cn|(www\.)?kimi\.com|kimi\.ai|(www\.)?meta\.ai|huggingface\.co\/chat|duck\.ai)\//;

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
  const key = url + '||' + (title || '');
  try {
    const stored = await chrome.storage?.session?.get(['lastActiveTabKey']);
    if (stored?.lastActiveTabKey === key) return;
    await chrome.storage?.session?.set({ lastActiveTabKey: key });
  } catch (_) {}
  apiFetch('/api/active-tab', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url, title: title || '' })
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
    const tabs = allTabs
      .filter((t) => t.id && t.url && AI_TAB_URL_RE.test(t.url))
      .map((t) => ({
        tab_id: t.id,
        window_id: t.windowId,
        title: t.title || '',
        url: t.url,
        active: !!t.active,
        group_id: typeof t.groupId === 'number' ? t.groupId : -1,
      }));
    const sig = JSON.stringify(tabs.map((t) => [t.tab_id, t.window_id, t.active, t.title, t.url]));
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
  } catch (_) {}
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
  if (!request || typeof request !== 'object') return false;

  if (request.action === 'ARTIFACT_FRAME_DATA') {
    const tabId = sender?.tab?.id;
    if (!tabId || !request.artifact) {
      sendResponse({ ok: true, success: true });
      return false;
    }
    const key = getArtifactSessionKey(tabId);
    enqueueStorageTask(key, async () => {
      const stored = await chrome.storage?.session?.get([key]).catch(() => ({}));
      const list = Array.isArray(stored?.[key]) ? stored[key] : [];
      const idx = list.findIndex((a) => a.url === request.artifact.url || a.title === request.artifact.title);
      if (idx >= 0) list[idx] = request.artifact;
      else list.push(request.artifact);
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
    getBaseUrl(true)
      .then(async (url) => {
        const targetUrl = activeBaseUrl || url;
        if (_lastStatusProbe && _lastStatusProbe.url === targetUrl && (Date.now() - _lastStatusProbe.ts) < 3000) {
          sendResponse({ ok: true, online: true, url: targetUrl, data: _lastStatusProbe.data });
          return;
        }
        const res = await apiFetch('/api/status', {}, 1800);
        if (!res.ok) return sendResponse({ ok: false, online: false, url: targetUrl });
        const data = await res.json().catch(() => ({}));
        sendResponse({ ok: true, online: true, url: targetUrl, data });
      })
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
    apiFetch('/api/continue', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_id: chatId, engine: 'v57' })
    }, 20000)
      .then(async (r) => {
        if (r.status === 405) {
          const fallback = await apiFetch('/api/continue?engine=v57&chat_name=' + encodeURIComponent(chatId), {}, 20000);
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
    if (!port || port.name !== 'SEARCH_STREAM') return;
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

let _tabCmdPolling = false;
async function pollPendingTabCommands() {
  if (_tabCmdPolling) return;
  if (await _isServerOffline()) return;
  _tabCmdPolling = true;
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
      } else if (cmd.action === 'refresh') {
        await reportOpenChatTabs(true);
      }
    }
  } catch (_) {
    await _markServerOffline();
  } finally {
    _tabCmdPolling = false;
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
  chrome.runtime?.onStartup?.addListener(() => _ensureCanvasPatchAlarm());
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

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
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
