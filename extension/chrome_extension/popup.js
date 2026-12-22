/* Chat Context Sync — Toolbar Popup Controller (v2.11.7, MV3 CSP-safe) */
(() => {
  'use strict';

  const statusPill = document.getElementById('cc-status-pill');
  const statusText = document.getElementById('cc-status-text');
  const versionBadge = document.getElementById('cc-version');
  const toastEl = document.getElementById('cc-toast');

  const btnDashboard = document.getElementById('btn-open-dashboard');
  const btnCommandCenter = document.getElementById('btn-open-command-center');
  const btnToggleDrawer = document.getElementById('btn-toggle-drawer');
  const btnSaveDom = document.getElementById('btn-save-dom');
  const optAutosync = document.getElementById('opt-autosync');

  let toastTimer = null;
  function showToast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg || '';
    clearTimeout(toastTimer);
    if (msg) {
      toastTimer = setTimeout(() => {
        if (toastEl) toastEl.textContent = '';
      }, 2400);
    }
  }

  try {
    const manifest = chrome.runtime.getManifest();
    if (manifest && manifest.version && versionBadge) {
      versionBadge.textContent = 'v' + manifest.version;
    }
  } catch (_) {}

  chrome.storage.local.get(['cc_autosync_enabled'], (res) => {
    if (chrome.runtime.lastError) return;
    if (optAutosync) optAutosync.checked = !res || res.cc_autosync_enabled !== false;
  });

  if (optAutosync) {
    optAutosync.addEventListener('change', () => {
      const enabled = !!optAutosync.checked;
      chrome.storage.local.set({ cc_autosync_enabled: enabled }, () => {
        if (chrome.runtime.lastError) {
          showToast('Failed to save setting');
        } else {
          showToast(enabled ? 'Auto-Sync enabled' : 'Auto-Sync paused');
        }
      });
    });
  }

  chrome.runtime.sendMessage({ action: 'GET_SERVER_STATUS' }, (resp) => {
    if (chrome.runtime.lastError || !resp || !resp.online) {
      if (statusPill) statusPill.className = 'status-pill offline';
      if (statusText) statusText.textContent = 'Offline';
      return;
    }
    const portMatch = String(resp.url || '').match(/:(\d+)/);
    const portLabel = portMatch ? ':' + portMatch[1] : 'Local';
    if (statusPill) statusPill.className = 'status-pill online';
    if (statusText) statusText.textContent = 'Online ' + portLabel;
  });

  if (btnDashboard) {
    btnDashboard.addEventListener('click', () => {
      chrome.runtime.sendMessage({ action: 'OPEN_DASHBOARD', path: '/' }, () => {
        void chrome.runtime.lastError;
        window.close();
      });
    });
  }

  if (btnCommandCenter) {
    btnCommandCenter.addEventListener('click', () => {
      chrome.runtime.sendMessage({ action: 'OPEN_DASHBOARD', path: '/api/command-center' }, () => {
        void chrome.runtime.lastError;
        window.close();
      });
    });
  }

  if (btnToggleDrawer) {
    btnToggleDrawer.addEventListener('click', () => {
      chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
        if (chrome.runtime.lastError) {
          showToast('Open Gemini, Claude, or ChatGPT to toggle the drawer.');
          return;
        }
        const tab = tabs && tabs[0];
        if (!tab || !tab.id) {
          showToast('Open Gemini, Claude, or ChatGPT to toggle the drawer.');
          return;
        }
        chrome.tabs.sendMessage(tab.id, { action: 'TOGGLE_DRAWER' }, () => {
          if (chrome.runtime.lastError) {
            showToast('Open a Gemini, Claude, or ChatGPT tab first.');
          } else {
            window.close();
          }
        });
      });
    });
  }

  if (btnSaveDom) {
    btnSaveDom.addEventListener('click', () => {
      showToast('Capturing DOM…');
      chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
        const tab = tabs && tabs[0];
        if (chrome.runtime.lastError || !tab || !tab.id) {
          showToast('Open an AI chat tab first.');
          return;
        }
        chrome.tabs.sendMessage(tab.id, { action: 'CAPTURE_DOM_SNAPSHOT' }, (snap) => {
          if (chrome.runtime.lastError || !snap || !snap.ok) {
            showToast('Tab not supported or reload tab first.');
            return;
          }
          chrome.runtime.sendMessage({ action: 'SAVE_DOM_SNAPSHOT', payload: snap }, (res) => {
            if (chrome.runtime.lastError || !res || !res.ok) {
              showToast('Save failed (is local server running?)');
            } else {
              const kb = Math.max(1, Math.round((res.size_bytes || 0) / 1024));
              showToast(`Saved ${res.host} (${kb} KB)`);
            }
          });
        });
      });
    });
  }

  // --- Optional Auto-Scribe Controls ---
  const optScribe = document.getElementById('opt-autoscribe');
  const scribeOpts = document.getElementById('scribe-opts');
  const optScribeMode = document.getElementById('opt-scribe-mode');
  const optScribeMin = document.getElementById('opt-scribe-min');
  const optScribeIgnored = document.getElementById('opt-scribe-ignored');

  function syncScribeUi(s) {
    if (!s) return;
    if (optScribe) optScribe.checked = !!s.enabled;
    if (scribeOpts) scribeOpts.style.display = s.enabled ? 'block' : 'none';
    if (optScribeMode) optScribeMode.value = s.captureMode || 'all';
    if (optScribeMin) optScribeMin.value = String(s.minChars || 30);
    if (optScribeIgnored) optScribeIgnored.value = Array.isArray(s.ignoredDomains) ? s.ignoredDomains.join(', ') : '';
  }

  function saveScribePatch(patch, successMsg = 'Settings saved') {
    chrome.runtime.sendMessage({ action: 'SCRIBE_SAVE_SETTINGS', settings: patch }, (res) => {
      if (chrome.runtime.lastError || !res?.ok) {
        showToast('Failed to save setting');
        return;
      }
      if (res.settings) syncScribeUi(res.settings);
      if (successMsg) showToast(successMsg);
    });
  }

  chrome.runtime.sendMessage({ action: 'SCRIBE_GET_SETTINGS' }, (res) => {
    if (!chrome.runtime.lastError && res && res.settings) syncScribeUi(res.settings);
  });

  if (optScribe) {
    optScribe.addEventListener('change', () => {
      const en = !!optScribe.checked;
      saveScribePatch({ enabled: en }, en ? 'Auto-Scribe enabled' : 'Auto-Scribe paused');
    });
  }
  if (optScribeMode) {
    optScribeMode.addEventListener('change', () => saveScribePatch({ captureMode: optScribeMode.value }));
  }
  if (optScribeMin) {
    optScribeMin.addEventListener('change', () => {
      const n = Math.max(10, Math.min(500, parseInt(optScribeMin.value, 10) || 30));
      saveScribePatch({ minChars: n });
    });
  }
  if (optScribeIgnored) {
    optScribeIgnored.addEventListener('change', () => {
      const arr = optScribeIgnored.value.split(',').map(x => x.trim().toLowerCase()).filter(Boolean);
      saveScribePatch({ ignoredDomains: arr });
    });
  }

})();
