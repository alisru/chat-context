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
  const siteAccessCard = document.getElementById('cc-site-access-card');
  const btnAllowAllSites = document.getElementById('btn-allow-all-sites');
  const optAutosync = document.getElementById('opt-autosync');

  function refreshSiteAccessBanner() {
    if (!siteAccessCard || !chrome.permissions?.contains) return;
    chrome.permissions.contains({ origins: ['<all_urls>'] }, (granted) => {
      if (chrome.runtime.lastError) return;
      siteAccessCard.style.display = granted ? 'none' : 'block';
    });
  }
  refreshSiteAccessBanner();

  if (btnAllowAllSites && chrome.permissions?.request) {
    btnAllowAllSites.addEventListener('click', () => {
      chrome.permissions.request({ origins: ['<all_urls>'] }, (granted) => {
        if (chrome.runtime.lastError || !granted) {
          showToast('Enable in chrome://extensions -> Details -> Site access');
          return;
        }
        refreshSiteAccessBanner();
        showToast('All-sites access enabled');
      });
    });
  }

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
      const raw = parseInt(optScribeMin.value, 10);
      const n = Math.max(10, Math.min(500, Number.isNaN(raw) ? 30 : raw));
      saveScribePatch({ minChars: n });
    });
  }
  if (optScribeIgnored) {
    optScribeIgnored.addEventListener('change', () => {
      const arr = optScribeIgnored.value.split(',').map(x => x.trim().toLowerCase()).filter(Boolean);
      saveScribePatch({ ignoredDomains: arr });
    });
  }

  // --- Open AI Chat Tabs (list & click to switch) ---
  const openTabsListEl = document.getElementById('cc-open-tabs-list');
  const openTabsCountEl = document.getElementById('cc-open-tabs-count');

  function renderOpenTabsPopup() {
    if (!openTabsListEl || !chrome.runtime?.sendMessage) return;
    chrome.runtime.sendMessage({ action: 'GET_OPEN_AI_TABS' }, (resp) => {
      if (chrome.runtime.lastError || !resp || !resp.ok || !Array.isArray(resp.tabs)) {
        openTabsListEl.textContent = 'Could not read tabs.';
        return;
      }
      const tabs = resp.tabs;
      if (openTabsCountEl) openTabsCountEl.textContent = String(tabs.length);
      openTabsListEl.innerHTML = '';
      if (tabs.length === 0) {
        const empty = document.createElement('div');
        empty.style.cssText = 'font-size:11px;color:var(--muted);padding:4px 2px;';
        empty.textContent = 'No AI chat tabs open.';
        openTabsListEl.appendChild(empty);
        return;
      }
      tabs.forEach((t) => {
        const row = document.createElement('button');
        row.type = 'button';
        row.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:6px;width:100%;padding:6px 8px;border-radius:7px;border:1px solid ' + (t.active ? 'rgba(56,189,248,0.55)' : 'var(--border)') + ';background:var(--panel);color:var(--text);font:500 11.5px/1.25 system-ui,sans-serif;cursor:pointer;text-align:left;';
        let host = '';
        try { host = new URL(t.url).hostname.replace(/^www\./, '').split('.')[0]; } catch (_) {}
        const label = document.createElement('span');
        label.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0;';
        label.textContent = t.title || t.url;
        const badge = document.createElement('span');
        badge.style.cssText = 'font:600 9.5px/1 ui-monospace,monospace;color:' + (t.active ? 'var(--ok)' : 'var(--accent)') + ';flex-shrink:0;text-transform:uppercase;';
        badge.textContent = t.active ? 'active' : (host || 'tab');
        row.appendChild(label);
        row.appendChild(badge);
        row.title = t.url;
        row.addEventListener('click', () => {
          chrome.windows.update(t.windowId, { focused: true }, () => {
            void chrome.runtime.lastError;
            chrome.tabs.update(t.id, { active: true }, () => {
              void chrome.runtime.lastError;
              window.close();
            });
          });
        });
        openTabsListEl.appendChild(row);
      });
    });
  }

  renderOpenTabsPopup();

})();
