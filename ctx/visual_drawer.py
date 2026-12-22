"""
Chat Context v2.0.0 — Offline Visual Command Center.
Zero-CDN dark-mode single-file HTML5/CSS/JS 2-tab dashboard for:
  1. Continue & Unresolved (Active-Tab / Recent Chat Continuation with Expanded Details,
     Open Loops Triage Queue, and Orphan Canvases)
  2. Diagnostics & Stats (System Health & Doctor with Auto-Fix, Archive Stats & Seismograph,
     and Multi-AI Comparisons)
"""

from __future__ import annotations

import html
import json

_DEFAULT_TITLE = "Chat Context v2.0 Command Center"

_COMMAND_CENTER_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__PAGE_TITLE__</title>
<style>
  :root {
    --bg-canvas: #0E0F12;
    --bg-surface: #15171C;
    --bg-elevated: #1C1F26;
    --bg-hover: #222630;
    --border-subtle: rgba(255, 255, 255, 0.08);
    --border-strong: rgba(255, 255, 255, 0.15);
    --text-primary: #E6E8EE;
    --text-secondary: #949BA8;
    --text-muted: #636A78;
    --accent: #6E7BF2;
    --accent-hover: #7F8BF7;
    --accent-soft: rgba(110, 123, 242, 0.14);
    --arm-kg: #C084FC;
    --arm-canvas: #FBBF24;
    --ok: #34D399;
    --warn: #F59E0B;
    --err: #F87171;
    --cyan: #22D3EE;
    --radius-sm: 6px;
    --radius-md: 9px;
    --radius-lg: 12px;
    --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.35);
    --shadow-md: 0 8px 24px rgba(0, 0, 0, 0.45);
    --font-sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --font-mono: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Monaco, Consolas, monospace;
  }

  *, *::before, *::after {
    box-sizing: border-box;
  }

  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg-canvas);
    color: var(--text-primary);
    font-family: var(--font-sans);
    font-size: 13.5px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
    min-height: 100vh;
  }

  a {
    color: var(--accent);
    text-decoration: none;
  }
  a:hover {
    text-decoration: underline;
  }

  button, input, select, textarea {
    font: inherit;
    color: inherit;
  }

  /* ---- Sticky 52px Top Bar ---- */
  .cc-topbar {
    position: sticky;
    top: 0;
    z-index: 50;
    height: 52px;
    background: rgba(14, 15, 18, 0.92);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border-subtle);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 0 18px;
  }

  .cc-brand {
    display: flex;
    align-items: center;
    gap: 9px;
    flex-shrink: 0;
  }

  .cc-brand-badge {
    width: 26px;
    height: 26px;
    border-radius: 7px;
    background: linear-gradient(135deg, var(--accent), #4E5BD5);
    display: grid;
    place-items: center;
    box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.14) inset;
    color: #fff;
    font-weight: 700;
    font-size: 12px;
    letter-spacing: -0.02em;
  }

  .cc-brand-title {
    font-weight: 600;
    font-size: 13.5px;
    letter-spacing: -0.01em;
    color: var(--text-primary);
  }

  .cc-brand-sub {
    font-size: 11px;
    color: var(--text-muted);
    padding: 1px 6px;
    border-radius: 999px;
    border: 1px solid var(--border-subtle);
    background: var(--bg-surface);
  }

  .cc-tabs {
    display: flex;
    align-items: center;
    gap: 4px;
    background: var(--bg-surface);
    padding: 3px;
    border-radius: var(--radius-md);
    border: 1px solid var(--border-subtle);
    overflow-x: auto;
    scrollbar-width: none;
  }
  .cc-tabs::-webkit-scrollbar { display: none; }

  .cc-tab-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 12px;
    border-radius: 6px;
    border: 1px solid transparent;
    background: transparent;
    color: var(--text-secondary);
    font-size: 12.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
    transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
  }
  .cc-tab-btn:hover {
    color: var(--text-primary);
    background: rgba(255, 255, 255, 0.04);
  }
  .cc-tab-btn.active {
    background: var(--bg-elevated);
    color: var(--text-primary);
    border-color: var(--border-strong);
    box-shadow: var(--shadow-sm);
  }
  .cc-tab-btn .kbd {
    opacity: 0.65;
  }
  .cc-tab-btn.active .kbd {
    color: var(--accent);
    border-color: rgba(110, 123, 242, 0.35);
    opacity: 1;
  }

  .cc-topbar-right {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
  }

  .cc-nav-link {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 5px 9px;
    border-radius: var(--radius-sm);
    font-size: 12px;
    font-weight: 500;
    color: var(--text-secondary);
    border: 1px solid var(--border-subtle);
    background: var(--bg-surface);
    cursor: pointer;
    transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
    text-decoration: none;
  }
  .cc-nav-link:hover {
    background: var(--bg-elevated);
    color: var(--text-primary);
    border-color: var(--border-strong);
    text-decoration: none;
  }

  .cc-status-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 9px;
    border-radius: 999px;
    font-size: 11.5px;
    color: var(--text-secondary);
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
  }

  .status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--text-muted);
    transition: background 0.2s ease, box-shadow 0.2s ease;
  }
  .status-dot.ok {
    background: var(--ok);
    box-shadow: 0 0 8px rgba(52, 211, 153, 0.6);
  }
  .status-dot.warn {
    background: var(--warn);
    box-shadow: 0 0 8px rgba(245, 158, 11, 0.55);
  }
  .status-dot.err {
    background: var(--err);
    box-shadow: 0 0 8px rgba(248, 113, 113, 0.6);
  }

  /* ---- Main Container ---- */
  .cc-main {
    max-width: 1380px;
    margin: 0 auto;
    padding: 20px 20px 48px;
  }

  .tab-panel {
    display: none;
  }
  .tab-panel.active {
    display: block;
    animation: fadeIn 0.14s ease-out;
  }
  @keyframes fadeIn {
    from { opacity: 0; transform: translateY(3px); }
    to { opacity: 1; transform: translateY(0); }
  }

  /* ---- Layout & Utility Classes ---- */
  .stack { display: flex; flex-direction: column; gap: 14px; }
  .stack-sm { display: flex; flex-direction: column; gap: 8px; }
  .row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .row-nowrap { display: flex; align-items: center; gap: 8px; flex-wrap: nowrap; }
  .row-between { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .grow { flex: 1 1 auto; min-width: 0; }

  .split-pane {
    display: grid;
    grid-template-columns: 280px minmax(0, 1fr);
    gap: 16px;
    align-items: start;
  }
  .split-2, .grid-2 {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 14px;
    align-items: start;
  }
  .stat-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 10px;
  }

  @media (max-width: 1120px) {
    .cc-brand-sub, .cc-nav-link .nav-label { display: none; }
  }
  @media (max-width: 980px) {
    .split-pane, .split-2, .grid-2 {
      grid-template-columns: 1fr;
    }
  }

  /* ---- Cards ---- */
  .card {
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-lg);
    padding: 15px 16px;
    box-shadow: var(--shadow-sm);
  }
  .card-elevated {
    background: var(--bg-elevated);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 12px 14px;
  }
  .card-interactive {
    background: var(--bg-elevated);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 12px 14px;
    transition: border-color 0.14s ease, background 0.14s ease;
    position: relative;
  }
  .card-interactive:hover {
    border-color: var(--border-strong);
    background: var(--bg-hover);
  }

  .card-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 12px;
  }
  .card-title {
    margin: 0;
    font-size: 13.5px;
    font-weight: 600;
    letter-spacing: -0.01em;
    color: var(--text-primary);
    display: inline-flex;
    align-items: center;
    gap: 7px;
  }
  .card-helper {
    margin: -6px 0 12px 0;
    font-size: 12px;
    line-height: 1.45;
    color: var(--text-secondary);
  }

  .section-heading {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text-muted);
    margin: 0 0 8px 0;
  }

  .workspace-divider {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 8px 0 2px;
  }
  .workspace-divider::after {
    content: "";
    flex: 1 1 auto;
    height: 1px;
    background: var(--border-subtle);
  }
  .workspace-divider-label {
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--text-muted);
  }

  .stat-tile, .kpi {
    background: var(--bg-elevated);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 10px 12px;
  }
  .stat-label, .kpi-label {
    font-size: 10.5px;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }
  .stat-value, .kpi-val {
    font-size: 19px;
    font-weight: 700;
    color: var(--text-primary);
    margin-top: 2px;
    letter-spacing: -0.02em;
  }
  .kpi-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(115px, 1fr));
    gap: 8px;
    margin-bottom: 12px;
  }

  /* ---- Badges, Pills, Chips ---- */
  .badge, .pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 500;
    line-height: 1.4;
    border: 1px solid var(--border-subtle);
    background: rgba(255, 255, 255, 0.04);
    color: var(--text-secondary);
    white-space: nowrap;
  }
  .badge-accent {
    background: var(--accent-soft);
    border-color: rgba(110, 123, 242, 0.32);
    color: #B4BCFF;
  }
  .badge-ok, .pill-ok {
    background: rgba(52, 211, 153, 0.12);
    border-color: rgba(52, 211, 153, 0.32);
    color: var(--ok);
  }
  .badge-warn, .pill-warn {
    background: rgba(245, 158, 11, 0.12);
    border-color: rgba(245, 158, 11, 0.32);
    color: var(--warn);
  }
  .badge-err, .pill-err {
    background: rgba(248, 113, 113, 0.12);
    border-color: rgba(248, 113, 113, 0.34);
    color: var(--err);
  }
  .badge-kg {
    background: rgba(192, 132, 252, 0.13);
    border-color: rgba(192, 132, 252, 0.32);
    color: var(--arm-kg);
  }
  .badge-canvas {
    background: rgba(251, 191, 36, 0.13);
    border-color: rgba(251, 191, 36, 0.32);
    color: var(--arm-canvas);
  }
  .pill-info {
    background: rgba(96, 165, 250, 0.13);
    border-color: rgba(96, 165, 250, 0.35);
    color: #93C5FD;
  }
  .pill-cyan {
    background: rgba(34, 211, 238, 0.12);
    border-color: rgba(34, 211, 238, 0.32);
    color: #67E8F9;
  }

  .pill-source {
    display: inline-flex;
    align-items: center;
    padding: 2px 7px;
    border-radius: 5px;
    font-size: 11px;
    font-weight: 500;
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid var(--border-subtle);
    color: var(--text-secondary);
    text-transform: capitalize;
    white-space: nowrap;
  }
  .pill-source[data-src="claude"] { color: #F2B58D; border-color: rgba(242, 181, 141, 0.28); background: rgba(242, 181, 141, 0.09); }
  .pill-source[data-src="gemini"] { color: #93C5FD; border-color: rgba(147, 197, 253, 0.28); background: rgba(147, 197, 253, 0.09); }
  .pill-source[data-src="chatgpt"] { color: #6EE7B7; border-color: rgba(110, 231, 183, 0.28); background: rgba(110, 231, 183, 0.09); }
  .pill-source[data-src="cursor"] { color: #C4B5FD; border-color: rgba(196, 181, 253, 0.28); background: rgba(196, 181, 253, 0.09); }

  .chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 500;
    border: 1px solid var(--border-subtle);
    background: var(--bg-surface);
    color: var(--text-secondary);
    cursor: pointer;
    transition: all 0.13s ease;
    white-space: nowrap;
  }
  .chip:hover {
    color: var(--text-primary);
    border-color: var(--border-strong);
    background: var(--bg-elevated);
  }
  .chip.active {
    background: var(--accent-soft);
    border-color: rgba(110, 123, 242, 0.45);
    color: #C7CEFF;
  }
  .chip-count {
    font-size: 10.5px;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }
  .chip.active .chip-count {
    color: #A5B0FF;
  }

  .reason-chip {
    display: inline-flex;
    align-items: center;
    padding: 1px 7px;
    border-radius: 4px;
    font-size: 11px;
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid var(--border-subtle);
    color: var(--text-secondary);
  }

  /* ---- Buttons ---- */
  .btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 6px 12px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 500;
    border: 1px solid var(--border-strong);
    background: var(--bg-elevated);
    color: var(--text-primary);
    cursor: pointer;
    white-space: nowrap;
    text-decoration: none;
    transition: background 0.13s ease, border-color 0.13s ease, color 0.13s ease, opacity 0.13s ease;
  }
  .btn:hover {
    background: var(--bg-hover);
    border-color: rgba(255, 255, 255, 0.22);
    text-decoration: none;
  }
  .btn:disabled {
    opacity: 0.48;
    cursor: not-allowed;
  }
  .btn-primary {
    background: var(--accent);
    border-color: rgba(255, 255, 255, 0.15);
    color: #fff;
  }
  .btn-primary:hover {
    background: var(--accent-hover);
    border-color: rgba(255, 255, 255, 0.24);
  }
  .btn-accent {
    background: rgba(110, 123, 242, 0.16);
    border-color: rgba(110, 123, 242, 0.42);
    color: #C7CEFF;
  }
  .btn-accent:hover {
    background: rgba(110, 123, 242, 0.28);
    border-color: rgba(110, 123, 242, 0.65);
    color: #fff;
  }
  .btn-ghost {
    background: transparent;
    border-color: var(--border-subtle);
    color: var(--text-secondary);
  }
  .btn-ghost:hover {
    background: rgba(255, 255, 255, 0.05);
    color: var(--text-primary);
    border-color: var(--border-strong);
  }
  .btn-sm {
    padding: 4px 8px;
    font-size: 11.5px;
    border-radius: 5px;
  }
  .btn-xs {
    padding: 4px 9px;
    font-size: 11.5px;
    border-radius: 6px;
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }

  .hover-actions {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
    opacity: 0.85;
    transition: opacity 0.14s ease;
  }
  .card-interactive:hover .hover-actions,
  .card-interactive:focus-within .hover-actions,
  .list-row:hover .hover-actions,
  .list-row:focus-within .hover-actions {
    opacity: 1;
  }

  /* ---- Inputs & Search Bars ---- */
  .search-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
    padding: 6px 8px 6px 12px;
    transition: border-color 0.14s ease, box-shadow 0.14s ease;
  }
  .search-bar:focus-within {
    border-color: rgba(110, 123, 242, 0.6);
    box-shadow: 0 0 0 3px rgba(110, 123, 242, 0.14);
  }

  .controls {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 14px;
    padding: 10px 12px;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-md);
  }
  .controls .input {
    flex: 1 1 260px;
    min-width: 180px;
    background: var(--bg-canvas);
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 6px;
    padding: 7px 10px;
  }

  .input {
    width: 100%;
    background: transparent;
    border: none;
    outline: none;
    color: var(--text-primary);
    font-size: 13.5px;
  }
  .input::placeholder {
    color: var(--text-muted);
  }

  .input-box {
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-sm);
    padding: 6px 10px;
    color: var(--text-primary);
    outline: none;
    font-size: 13px;
  }
  .input-box:focus {
    border-color: rgba(110, 123, 242, 0.6);
  }

  .kbd {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 18px;
    height: 18px;
    padding: 0 4px;
    border-radius: 4px;
    font-family: var(--font-mono);
    font-size: 10px;
    color: var(--text-muted);
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid var(--border-subtle);
  }

  /* ---- Error Banner & Toasts ---- */
  .error-banner {
    display: none;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 13px;
    border-radius: var(--radius-md);
    background: rgba(248, 113, 113, 0.1);
    border: 1px solid rgba(248, 113, 113, 0.35);
    color: #FCA5A5;
    font-size: 12.5px;
    margin-bottom: 14px;
  }
  .error-banner.visible {
    display: flex;
  }
  .error-banner-close {
    background: transparent;
    border: none;
    color: #FCA5A5;
    cursor: pointer;
    font-size: 14px;
    line-height: 1;
    padding: 2px 4px;
    opacity: 0.8;
  }
  .error-banner-close:hover { opacity: 1; }

  #toast-container {
    position: fixed;
    right: 18px;
    bottom: 18px;
    z-index: 100;
    display: flex;
    flex-direction: column;
    gap: 8px;
    pointer-events: none;
  }
  .toast {
    pointer-events: auto;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 9px 14px;
    border-radius: var(--radius-md);
    background: var(--bg-elevated);
    border: 1px solid var(--border-strong);
    color: var(--text-primary);
    font-size: 12.5px;
    box-shadow: var(--shadow-md);
    animation: toastIn 0.16s ease-out;
  }
  .toast-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--ok);
  }
  .toast.toast-err .toast-dot { background: var(--err); }
  @keyframes toastIn {
    from { opacity: 0; transform: translateY(8px); }
    to { opacity: 1; transform: translateY(0); }
  }

  /* ---- Typography & Helpers ---- */
  .mono { font-family: var(--font-mono); }
  .text-muted, .dim { color: var(--text-muted); }
  .dim { font-size: 11.5px; }
  .text-secondary { color: var(--text-secondary); }
  .text-err { color: #FCA5A5; }
  .text-sm { font-size: 12px; }
  .text-xs { font-size: 11px; }
  .truncate {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .clamp-2 {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .clamp-3 {
    display: -webkit-box;
    -webkit-line-clamp: 3;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }

  /* ---- Lists & Quick Picker ---- */
  .list {
    display: flex;
    flex-direction: column;
    gap: 10px;
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .list-item {
    padding: 10px 12px;
    border-radius: var(--radius-sm);
    background: rgba(255, 255, 255, 0.025);
    border: 1px solid var(--border-subtle);
  }
  .item-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 6px;
  }
  .item-title {
    font-weight: 600;
    font-size: 13px;
    color: var(--text-primary);
    word-break: break-word;
  }
  .item-body {
    font-size: 12.5px;
    color: var(--text-secondary);
    line-height: 1.5;
    margin-top: 4px;
    word-break: break-word;
  }
  .list-row {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
    padding: 9px 11px;
    border-radius: var(--radius-sm);
    background: rgba(255, 255, 255, 0.02);
    border: 1px solid var(--border-subtle);
    transition: border-color 0.13s ease, background 0.13s ease;
  }
  .list-row:hover {
    background: rgba(255, 255, 255, 0.04);
    border-color: var(--border-strong);
  }

  .quick-picker-item {
    width: 100%;
    text-align: left;
    display: flex;
    flex-direction: column;
    gap: 3px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    border: 1px solid transparent;
    background: transparent;
    cursor: pointer;
    transition: background 0.12s ease, border-color 0.12s ease;
  }
  .quick-picker-item:hover {
    background: var(--bg-elevated);
    border-color: var(--border-subtle);
  }
  .quick-picker-item.active {
    background: var(--accent-soft);
    border-color: rgba(110, 123, 242, 0.35);
  }
  .quick-picker-title {
    font-size: 12.5px;
    font-weight: 500;
    color: var(--text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .details-box {
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }
  .details-box summary {
    list-style: none;
    cursor: pointer;
    padding: 12px 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-weight: 600;
    font-size: 13px;
    color: var(--text-primary);
    user-select: none;
  }
  .details-box summary::-webkit-details-marker { display: none; }
  .details-box summary:hover {
    background: rgba(255, 255, 255, 0.025);
  }
  .details-body {
    border-top: 1px solid var(--border-subtle);
    padding: 14px 16px;
    background: var(--bg-canvas);
  }
  .brief-pre, .prose-box {
    margin: 0;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: var(--font-mono);
    font-size: 12px;
    line-height: 1.55;
    color: var(--text-secondary);
    max-height: 440px;
    overflow-y: auto;
  }
  .prose-box {
    background: var(--bg-canvas);
    border: 1px solid var(--border-subtle);
    border-radius: 7px;
    padding: 12px;
    font-family: var(--font-sans);
  }
  .prose-box.mono {
    font-family: var(--font-mono);
  }

  /* ---- Diagnostics & Stats (Tab 2) ---- */
  .critic-callout {
    padding: 13px 15px;
    border-radius: var(--radius-sm);
    background: linear-gradient(135deg, rgba(244, 63, 94, 0.12), rgba(245, 158, 11, 0.09));
    border: 1px solid rgba(244, 63, 94, 0.45);
    margin-bottom: 12px;
  }
  .critic-callout-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-weight: 700;
    color: #FECDD3;
    margin-bottom: 6px;
    font-size: 13.5px;
  }
  .critic-callout-body {
    color: var(--text-primary);
    font-size: 13px;
    white-space: pre-wrap;
    word-break: break-word;
  }

  .council-group {
    padding: 12px;
    border-radius: var(--radius-sm);
    background: #0E1420;
    border: 1px solid rgba(36, 48, 71, 0.9);
  }
  .council-chat-list {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-top: 9px;
  }
  .council-chat-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 7px 9px;
    border-radius: 6px;
    background: rgba(21, 30, 46, 0.72);
    border: 1px solid rgba(36, 48, 71, 0.75);
    flex-wrap: wrap;
  }
  .council-chat-meta {
    display: flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
    flex: 1 1 180px;
  }
  .council-chat-meta .dim {
    white-space: nowrap;
    flex-shrink: 0;
  }
  .council-chat-actions {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
  }
  .council-diff-box {
    margin-top: 10px;
    padding: 10px 12px;
    border-radius: 7px;
    background: rgba(14, 15, 18, 0.72);
    border: 1px solid rgba(110, 123, 242, 0.32);
    font-size: 12px;
  }

  .seis-spark-box {
    background: #0E1420;
    border: 1px solid #243047;
    border-radius: var(--radius-sm);
    padding: 10px 12px 6px;
    margin-bottom: 12px;
  }
  .seis-spark-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
    font-size: 11.5px;
    color: var(--text-muted);
  }
  .seis-svg {
    width: 100%;
    height: 76px;
    display: block;
    overflow: visible;
  }
  .spike-topics-wrap {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin-top: 4px;
  }

  .doc-meta-line {
    font-family: var(--font-mono);
    font-size: 11.5px;
    color: var(--text-muted);
    margin-bottom: 10px;
    word-break: break-all;
  }
  .probe-matrix {
    display: flex;
    flex-direction: column;
    gap: 7px;
  }
  .probe-row {
    padding: 9px 11px;
    border-radius: var(--radius-sm);
    background: #0E1420;
    border: 1px solid rgba(36, 48, 71, 0.9);
  }
  .probe-row-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .probe-name-wrap {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    color: var(--text-primary);
  }
  .probe-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    display: inline-block;
    flex-shrink: 0;
  }
  .probe-dot.ok { background: #10B981; box-shadow: 0 0 6px rgba(16, 185, 129, 0.55); }
  .probe-dot.warn { background: #F59E0B; box-shadow: 0 0 6px rgba(245, 158, 11, 0.55); }
  .probe-dot.err { background: #F43F5E; box-shadow: 0 0 6px rgba(244, 63, 94, 0.55); }
  .probe-issues {
    margin: 6px 0 0 17px;
    padding: 0;
    list-style: disc;
    font-size: 12px;
    color: var(--text-secondary);
  }
  .doc-raw-details {
    margin-top: 12px;
  }
  .doc-raw-details summary {
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
    color: var(--text-secondary);
    user-select: none;
    padding: 4px 0;
  }
  .doc-raw-details summary:hover {
    color: var(--text-primary);
  }
  .doc-raw-details pre {
    margin: 8px 0 0;
    max-height: 260px;
    overflow: auto;
  }

  /* ---- Slide-Over Preview Drawer ---- */
  .cc-drawer-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.55);
    z-index: 120;
    display: none;
    justify-content: flex-end;
  }
  .cc-drawer-backdrop.open { display: flex; }
  .cc-drawer {
    width: min(560px, 95vw);
    height: 100%;
    background: var(--bg-surface);
    border-left: 1px solid var(--border-strong);
    display: flex;
    flex-direction: column;
    box-shadow: -12px 0 32px rgba(0, 0, 0, 0.55);
  }
  .cc-drawer-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 14px 16px;
    border-bottom: 1px solid var(--border-subtle);
  }
  .cc-drawer-body {
    flex: 1 1 auto;
    overflow-y: auto;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .cc-drawer-msg {
    padding: 10px 12px;
    border-radius: 8px;
    background: var(--bg-elevated);
    border: 1px solid var(--border-subtle);
    font-size: 12.5px;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .cc-drawer-msg.is-user { border-left: 3px solid var(--accent); }
  .cc-drawer-msg.is-asst { border-left: 3px solid var(--ok); }

  /* ---- Empty & Loading States ---- */
  .empty-state {
    padding: 24px 16px;
    text-align: center;
    color: var(--text-muted);
    font-size: 12.5px;
    border: 1px dashed var(--border-subtle);
    border-radius: var(--radius-md);
  }
  .spinner {
    display: inline-block;
    width: 14px;
    height: 14px;
    border: 2px solid rgba(255, 255, 255, 0.16);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.65s linear infinite;
  }
  @keyframes spin {
    to { transform: rotate(360deg); }
  }
</style>
</head>
<body>

<header class="cc-topbar">
  <div class="cc-brand">
    <div class="cc-brand-badge" aria-hidden="true">CC</div>
    <span class="cc-brand-title">Command Center</span>
    <span class="cc-brand-sub">Chat Context</span>
  </div>

  <nav class="cc-tabs" role="tablist" aria-label="Command Center Workflows">
    <button class="cc-tab-btn active" role="tab" aria-selected="true" data-tab="continue" onclick="CC.switchTab('continue')">
      <span>1. Continue &amp; Unresolved</span>
      <kbd class="kbd">1</kbd>
    </button>
    <button class="cc-tab-btn" role="tab" aria-selected="false" data-tab="diagnostics" onclick="CC.switchTab('diagnostics')">
      <span>2. Diagnostics &amp; Stats</span>
      <kbd class="kbd">2</kbd>
    </button>
  </nav>

  <div class="cc-topbar-right">
    <button type="button" class="cc-nav-link" onclick="CC.openGuide()" title="Command Center Guide">
      <span aria-hidden="true">?</span>
      <span class="nav-label">Guide</span>
    </button>
    <a class="cc-nav-link" href="/" target="_top" title="Open Explorer">
      <span class="nav-label">Explorer</span>
      <span aria-hidden="true">&#8599;</span>
    </a>
    <a class="cc-nav-link" id="nav-seismograph-link" href="/api/seismograph/html" title="Open Full Seismograph">
      <span class="nav-label">Seismograph</span>
      <span aria-hidden="true">&#8599;</span>
    </a>
    <div class="cc-status-pill" id="api-status-pill" title="Backend API connectivity">
      <span class="status-dot" id="api-status-dot"></span>
      <span id="api-status-text">Checking</span>
    </div>
  </div>
</header>

<main class="cc-main">

  <!-- ==================== TAB 1: CONTINUE & UNRESOLVED ==================== -->
  <section id="tab-continue" class="tab-panel active" role="tabpanel" aria-label="Continue and Unresolved">
    <div id="continue-error" class="error-banner" role="alert">
      <span class="error-banner-text"></span>
      <button class="error-banner-close" type="button" aria-label="Dismiss error" onclick="CC.showError('continue-error', '')">&times;</button>
    </div>

    <div class="stack">
      <!-- Top Workspace: Quick Picker + Active/Recent Continuation & Expanded Details -->
      <div class="split-pane">
        <aside class="card" aria-label="Quick Chat Picker">
          <div class="card-header" style="margin-bottom: 8px;">
            <h2 class="card-title">Open Browser Tabs</h2>
            <div class="row-nowrap" style="gap: 4px;">
              <span id="open-tabs-count" class="badge badge-accent">0</span>
              <button class="btn btn-ghost btn-sm" type="button" onclick="window.CC_T1.refreshOpenTabs()" title="Refresh open browser tabs">&#8635;</button>
            </div>
          </div>
          <div id="open-tabs-list" class="stack-sm" style="margin-bottom: 14px;">
            <div class="empty-state">Scanning open tabs&hellip;</div>
          </div>

          <div class="card-header" style="margin-bottom: 10px;">
            <h2 class="card-title">Quick Picker</h2>
            <div class="row-nowrap" style="gap: 4px;">
              <button class="btn btn-accent btn-sm" type="button" id="btn-load-active-tab" onclick="window.CC_T1.loadActiveTab()" title="Load currently focused AI browser tab">Active Tab</button>
              <button class="btn btn-ghost btn-sm" type="button" onclick="window.CC_T1.refreshPicker()" title="Reload recent chats">&#8635;</button>
            </div>
          </div>
          <p class="card-helper">Browse recent chats across Gemini, Claude, ChatGPT, and local agents, or pull your active browser tab.</p>
          <div id="continue-picker-list" class="stack-sm">
            <div class="empty-state">Loading recent chats&hellip;</div>
          </div>
        </aside>

        <div class="stack">
          <form id="continue-form" class="search-bar" onsubmit="event.preventDefault(); window.CC_T1.load(document.getElementById('continue-input').value);">
            <input
              id="continue-input"
              class="input"
              type="text"
              data-tab-input="continue"
              placeholder="Enter chat title, partial name, chat_id, or URL&hellip; (press / to focus)"
              autocomplete="off"
            />
            <kbd class="kbd">/</kbd>
            <button id="continue-submit" class="btn btn-primary btn-sm" type="submit">Load Brief</button>
          </form>

          <div id="continue-loading" class="card" style="display: none;">
            <div class="row">
              <span class="spinner"></span>
              <span class="text-secondary">Assembling continuation brief&hellip;</span>
            </div>
          </div>

          <div id="continue-empty" class="card">
            <div class="empty-state">
              Select a chat from the Quick Picker on the left, click <strong>Active Tab</strong>, or enter any chat title, ID, or URL above to generate a structured continuation brief.
            </div>
          </div>

          <div id="continue-result" class="stack" style="display: none;">
            <div id="continue-header-card" class="card"></div>

            <div class="card">
              <div class="card-header">
                <h3 class="card-title">Original Goal</h3>
              </div>
              <p class="card-helper">The initial prompt or problem that started this chat, so you can re-anchor without scrolling up.</p>
              <div id="continue-goal" class="text-secondary"></div>
            </div>

            <!-- Expanded Details: Locked Decisions & Open Loops -->
            <div class="grid-2">
              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Locked Decisions</h3>
                  <span id="continue-decisions-count" class="badge">0</span>
                </div>
                <p class="card-helper">Confirmed choices and design rules from this thread so you do not re-litigate settled decisions.</p>
                <div id="continue-decisions" class="stack-sm"></div>
              </div>

              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Open Loops</h3>
                  <span id="continue-loops-count" class="badge badge-warn">0</span>
                </div>
                <p class="card-helper">Unanswered questions and pending tasks detected in this chat that still need follow-up.</p>
                <div id="continue-loops" class="stack-sm"></div>
              </div>
            </div>

            <!-- Expanded Details: Linked Canvases & Cross-Session Reflection -->
            <div class="grid-2">
              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Linked Canvases</h3>
                  <span id="continue-canvases-count" class="badge badge-canvas">0</span>
                </div>
                <p class="card-helper">Documents, specs, or artifacts attached to this chat. Click Preview to read without leaving the page.</p>
                <div id="continue-canvases" class="stack-sm"></div>
              </div>

              <div class="card">
                <div class="card-header">
                  <h3 class="card-title">Cross-Session Reflection</h3>
                  <span id="continue-reflection-count" class="badge badge-kg">0</span>
                </div>
                <p class="card-helper">Related past chats and pinned memories that share key entities or context with this thread.</p>
                <div id="continue-reflection" class="stack"></div>
              </div>
            </div>

            <!-- Collapsible Full Baton Brief -->
            <details class="details-box" id="continue-brief-details">
              <summary>
                <span class="row">
                  <span>Full Continuation Brief</span>
                  <span id="continue-brief-tokens" class="badge badge-accent"></span>
                </span>
                <span class="text-xs text-muted">Click to expand / collapse</span>
              </summary>
              <div class="details-body">
                <div class="row-between" style="margin-bottom: 10px;">
                  <span class="text-xs text-muted">Ready to paste into any AI chat session</span>
                  <button class="btn btn-sm" type="button" onclick="window.CC_T1.copyBrief()">Copy Baton Prompt</button>
                </div>
                <pre id="continue-brief-pre" class="brief-pre"></pre>
              </div>
            </details>
          </div>
        </div>
      </div>

      <!-- Bottom Workspace: Unresolved Queue (Open Loops Triage & Orphan Canvases) -->
      <div class="workspace-divider">
        <span class="workspace-divider-label">Unresolved Queue &amp; Orphan Canvases</span>
      </div>

      <div id="radar-error" class="error-banner" role="alert">
        <span class="error-banner-text"></span>
        <button class="error-banner-close" type="button" aria-label="Dismiss error" onclick="CC.showError('radar-error', '')">&times;</button>
      </div>

      <div class="card" style="padding: 12px 14px;">
        <div class="row-between">
          <div id="radar-source-chips" class="row" aria-label="Filter by platform">
            <button class="chip active" type="button" data-source="all">All</button>
          </div>
          <div class="row-nowrap">
            <input
              id="radar-filter-input"
              class="input-box"
              type="text"
              placeholder="Filter open loops &amp; canvases&hellip;"
              oninput="window.CC_UNRESOLVED.render()"
              style="width: 230px;"
            />
            <button id="radar-refresh-btn" class="btn btn-sm" type="button" onclick="window.CC_UNRESOLVED.load()">&#8635; Refresh</button>
          </div>
        </div>
      </div>

      <div class="stat-grid" id="radar-stats">
        <div class="stat-tile">
          <div class="stat-label">Open Loops</div>
          <div class="stat-value" id="stat-open-loops">&mdash;</div>
        </div>
        <div class="stat-tile">
          <div class="stat-label">Orphan Canvases</div>
          <div class="stat-value" id="stat-orphan-canvases">&mdash;</div>
        </div>
      </div>

      <div class="split-2">
        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Open Loops Triage Queue</h2>
            <span id="radar-loops-badge" class="badge badge-warn">0</span>
          </div>
          <p class="card-helper">Recent threads where a question or task was left unfinished. Mark Done or Snooze to triage your queue.</p>
          <div id="radar-open-loops" class="stack-sm">
            <div class="empty-state">Loading open loops&hellip;</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Orphan Canvases</h2>
            <span id="radar-orphans-badge" class="badge badge-canvas">0</span>
          </div>
          <p class="card-helper">Saved documents or artifacts whose parent chat or workspace link is missing or disconnected.</p>
          <div id="radar-orphan-canvases" class="stack-sm">
            <div class="empty-state">Loading orphan canvases&hellip;</div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- ==================== TAB 2: DIAGNOSTICS & STATS ==================== -->
  <section id="tab-diagnostics" class="tab-panel" role="tabpanel" aria-label="Diagnostics and Stats">
    <div class="controls">
      <input
        type="text"
        id="council-input"
        class="input"
        data-tab-input="diagnostics"
        placeholder="Optional proposal, architecture change, or topic for Past-Self Critic &amp; Multi-AI Comparisons&hellip; (/)"
        autocomplete="off"
      />
      <button type="button" class="btn btn-primary" id="btn-diagnostics-refresh">Run Diagnostics &amp; Refresh</button>
    </div>

    <div id="diagnostics-error" class="error-banner" role="alert">
      <span class="error-banner-text"></span>
      <button class="error-banner-close" type="button" aria-label="Dismiss error" onclick="CC.showError('diagnostics-error', '')">&times;</button>
    </div>

    <div class="stack">
      <!-- Row 1: System Health & Doctor + Archive Stats & Seismograph -->
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <h2 class="card-title">System Health &amp; Doctor</h2>
            <div class="row" style="gap: 6px;">
              <span class="pill" id="doctor-badge">Pending</span>
              <button type="button" class="btn btn-xs btn-accent" id="btn-doctor-autofix">Run Auto-Fix</button>
            </div>
          </div>
          <p class="card-helper">Checks your local database, FTS5 index, embeddings, and extension health. Click <strong>Run Auto-Fix</strong> to repair common issues automatically.</p>
          <div id="doctor-body">
            <div class="empty-state">Waiting for <code>/api/doctor</code>&hellip;</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Archive Stats &amp; Seismograph</h2>
            <div class="row" style="gap: 6px;">
              <span class="pill pill-cyan" id="seismograph-badge">0 spikes</span>
              <a id="link-full-seismograph" class="btn btn-xs btn-accent" href="/api/seismograph/html" target="_blank" rel="noopener noreferrer">Open Full Seismograph &rarr;</a>
            </div>
          </div>
          <p class="card-helper">Your archive totals, output ratio, daily messaging volume, and curiosity burst days. Open the full Seismograph for the interactive chart.</p>
          <div id="seismograph-body">
            <div class="empty-state">Waiting for <code>/api/seismograph</code>&hellip;</div>
          </div>
        </div>
      </div>

      <!-- Row 2: Multi-AI Comparisons -->
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Multi-AI Comparisons</h2>
          <span class="pill pill-info" id="council-badge">Pending</span>
        </div>
        <p class="card-helper">Times you asked multiple AIs about the same topic &mdash; compare their answers side by side, or enter an idea above to check if your past self already tested it.</p>
        <div id="council-body">
          <div class="empty-state">Click <strong>Run Diagnostics &amp; Refresh</strong> to query <code>/api/council</code>.</div>
        </div>
      </div>
    </div>
  </section>

</main>

<!-- Slide-Over Preview Drawer -->
<div id="cc-drawer-backdrop" class="cc-drawer-backdrop" role="dialog" aria-modal="true" aria-label="Preview Reader">
  <div class="cc-drawer">
    <div class="cc-drawer-head">
      <div class="stack-sm grow" style="gap: 2px; min-width: 0;">
        <div id="cc-drawer-title" class="item-title truncate">Preview</div>
        <div id="cc-drawer-meta" class="text-xs text-muted"></div>
      </div>
      <div class="row-nowrap">
        <button id="cc-drawer-continue" type="button" class="btn btn-xs btn-primary" style="display: none;">Continue Chat</button>
        <button id="cc-drawer-close" type="button" class="btn btn-xs" aria-label="Close preview">&times;</button>
      </div>
    </div>
    <div id="cc-drawer-body" class="cc-drawer-body"></div>
  </div>
</div>

<div id="toast-container" aria-live="polite" aria-atomic="true"></div>

<script>
(function () {
  "use strict";

  const API_BASE = __API_BASE_JSON__;
  const TAB_ORDER = ["continue", "diagnostics"];
  const tabListeners = {};

  function apiUrl(path) {
    if (!path) return API_BASE || "";
    if (/^https?:\/\//i.test(path)) return path;
    return (API_BASE || "") + path;
  }

  function esc(s) {
    if (s === null || s === undefined) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeUrl(url) {
    if (!url || typeof url !== "string") return "";
    const trimmed = url.trim();
    if (/^(https?:\/\/|\/)/i.test(trimmed)) return trimmed;
    return "";
  }

  function getCtxToken() {
    try {
      const u = new URLSearchParams(window.location.search);
      const q = u.get("token");
      if (q) { sessionStorage.setItem("ctx_api_token", q); return q; }
      return sessionStorage.getItem("ctx_api_token") || "";
    } catch (_) { return ""; }
  }

  function ctxAuthHeaders(extra) {
    const h = Object.assign({}, extra || {});
    const tok = getCtxToken();
    if (tok) h["Authorization"] = "Bearer " + tok;
    return h;
  }

  async function fetchWithTimeout(url, fetchOpts, opts) {
    const timeoutMs = (opts && typeof opts.timeoutMs === "number") ? opts.timeoutMs : 30000;
    const extSignal = opts && opts.signal;
    const ctrl = new AbortController();
    let timedOut = false;
    let timer = null;
    const onExtAbort = () => ctrl.abort(extSignal && extSignal.reason);
    if (extSignal) {
      if (extSignal.aborted) ctrl.abort(extSignal.reason);
      else extSignal.addEventListener("abort", onExtAbort, { once: true });
    }
    if (timeoutMs > 0) {
      timer = setTimeout(() => { timedOut = true; ctrl.abort(); }, timeoutMs);
    }
    try {
      return await fetch(url, Object.assign({}, fetchOpts, { signal: ctrl.signal }));
    } catch (err) {
      if (timedOut) {
        throw new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s`);
      }
      throw err;
    } finally {
      if (timer) clearTimeout(timer);
      if (extSignal) extSignal.removeEventListener("abort", onExtAbort);
    }
  }

  async function parseApiResponse(res) {
    let payload = null;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      try { payload = await res.json(); } catch (_) { payload = null; }
    } else {
      const txt = await res.text().catch(() => "");
      if (!res.ok) throw new Error(`HTTP ${res.status}: ${txt.slice(0, 180) || res.statusText}`);
      return txt;
    }
    if (!res.ok) {
      const detail = (payload && (payload.detail || payload.error || payload.message)) || res.statusText || "Request failed";
      throw new Error(`HTTP ${res.status}: ${detail}`);
    }
    return payload;
  }

  async function apiGet(path, opts) {
    const res = await fetchWithTimeout(apiUrl(path), {
      method: "GET",
      credentials: "same-origin",
      headers: ctxAuthHeaders({ "Accept": "application/json" })
    }, opts);
    return parseApiResponse(res);
  }

  async function apiPost(path, body, opts) {
    const res = await fetchWithTimeout(apiUrl(path), {
      method: "POST",
      credentials: "same-origin",
      headers: ctxAuthHeaders({ "Content-Type": "application/json", "Accept": "application/json" }),
      body: JSON.stringify(body || {})
    }, opts);
    return parseApiResponse(res);
  }

  async function apiDelete(path, opts) {
    const res = await fetchWithTimeout(apiUrl(path), {
      method: "DELETE",
      credentials: "same-origin",
      headers: ctxAuthHeaders({ "Accept": "application/json" })
    }, opts);
    return parseApiResponse(res);
  }

  function showToast(msg, isError, durationMs) {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " toast-err" : "");
    el.innerHTML = `<span class="toast-dot"></span><span>${esc(msg)}</span>`;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.18s ease";
      setTimeout(() => el.remove(), 200);
    }, typeof durationMs === "number" ? durationMs : 2600);
  }

  async function copyText(text, label) {
    const val = text == null ? "" : String(text);
    if (!val) {
      showToast("Nothing to copy", true);
      return false;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(val);
      } else {
        const ta = document.createElement("textarea");
        ta.value = val;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      showToast(`Copied ${label || "to clipboard"}`);
      return true;
    } catch (err) {
      showToast(`Copy failed: ${err.message || err}`, true);
      return false;
    }
  }

  function showError(elId, msg) {
    const el = document.getElementById(elId);
    if (!el) return;
    const textEl = el.querySelector(".error-banner-text") || el;
    if (msg) {
      textEl.textContent = String(msg);
      el.classList.add("visible");
    } else {
      textEl.textContent = "";
      el.classList.remove("visible");
    }
  }

  function clearAllErrors() {
    document.querySelectorAll(".error-banner.visible").forEach((el) => {
      const textEl = el.querySelector(".error-banner-text");
      if (textEl) textEl.textContent = "";
      el.classList.remove("visible");
    });
  }

  function formatDate(val) {
    if (!val) return "";
    const s = String(val);
    const d = new Date(s);
    if (!isNaN(d.getTime())) {
      return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    }
    return s.slice(0, 16);
  }

  function sourcePill(src) {
    const clean = (src || "unknown").toString().trim();
    const key = clean.toLowerCase();
    return `<span class="pill-source" data-src="${esc(key)}">${esc(clean)}</span>`;
  }

  function switchTab(name) {
    let target = name;
    if (target === "radar") target = "continue";
    if (target === "council" || target === "critic") target = "diagnostics";
    if (!TAB_ORDER.includes(target)) return;

    window.CC.activeTab = target;
    document.querySelectorAll(".cc-tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === target;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${target}`);
    });

    try {
      if (location.hash !== `#${target}`) {
        history.replaceState(null, "", `#${target}`);
      }
    } catch (_) {}

    if (Array.isArray(tabListeners[target])) {
      tabListeners[target].forEach((fn) => {
        try { fn(target); } catch (e) { console.error(e); }
      });
    }
    window.dispatchEvent(new CustomEvent("cc:tab", { detail: { name: target } }));
  }

  function onTab(name, fn) {
    if (!tabListeners[name]) tabListeners[name] = [];
    tabListeners[name].push(fn);
  }

  function openContinue(chatRef) {
    switchTab("continue");
    const inp = document.getElementById("continue-input");
    if (inp && chatRef) inp.value = String(chatRef);
    if (chatRef && window.CC_T1) {
      window.CC_T1.load(String(chatRef));
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function checkApiHealth() {
    const dot = document.getElementById("api-status-dot");
    const txt = document.getElementById("api-status-text");
    if (!dot || !txt) return;
    try {
      await apiGet("/api/status");
      dot.className = "status-dot ok";
      txt.textContent = "API Live";
    } catch (_) {
      try {
        await apiGet("/api/radar?limit=1");
        dot.className = "status-dot ok";
        txt.textContent = "API Live";
      } catch (err) {
        dot.className = "status-dot err";
        txt.textContent = "Offline";
      }
    }
  }

  /* ---- Slide-Over Preview Drawer ---- */
  function openDrawer(title, meta, bodyHtml, chatId) {
    const bd = document.getElementById("cc-drawer-backdrop");
    const tEl = document.getElementById("cc-drawer-title");
    const mEl = document.getElementById("cc-drawer-meta");
    const bEl = document.getElementById("cc-drawer-body");
    const cBtn = document.getElementById("cc-drawer-continue");
    if (!bd || !bEl) return;
    if (tEl) tEl.textContent = title || "Preview";
    if (mEl) mEl.textContent = meta || "";
    bEl.innerHTML = bodyHtml || "";
    if (cBtn) {
      if (chatId) {
        cBtn.style.display = "inline-flex";
        cBtn.onclick = function () { bd.classList.remove("open"); openContinue(chatId); };
      } else {
        cBtn.style.display = "none";
      }
    }
    bd.classList.add("open");
  }

  async function openPreviewChat(chatId) {
    openDrawer("Loading chat...", "", '<div class="row"><span class="spinner"></span><span>Fetching chat...</span></div>', chatId);
    try {
      const data = await apiGet("/api/continue?chat_name=" + encodeURIComponent(chatId));
      const ch = data.chat || {};
      const samp = Array.isArray(data.sampled_turns)
        ? data.sampled_turns
        : (data.sampling && Array.isArray(data.sampling.turns) ? data.sampling.turns : []);
      const htmlBody = (data.original_goal ? ('<div class="card-elevated"><div class="section-heading">Goal</div><div class="text-sm">' + esc(data.original_goal) + "</div></div>") : "") +
        (samp.length
          ? samp.slice(0, 8).map(function (m) {
              const isUser = String(m.role || "").toLowerCase() === "user";
              return '<div class="cc-drawer-msg ' + (isUser ? "is-user" : "is-asst") + '"><div class="text-xs text-muted" style="margin-bottom:4px;">' + esc(m.role) + "</div>" + esc(m.text || "") + "</div>";
            }).join("")
          : '<div class="prose-box">' + esc(data.continuation_brief || "") + "</div>");
      openDrawer(ch.title || chatId, (ch.source || "") + " \u00b7 " + (ch.n_msgs || 0) + " msgs", htmlBody, ch.chat_id || ch.id || chatId);
    } catch (err) {
      openDrawer("Preview Error", "", '<div class="empty-state">' + esc(err.message || err) + "</div>", "");
    }
  }

  function openPreviewText(_unused, canvasObj) {
    if (!canvasObj) return;
    openDrawer(canvasObj.title || "Canvas", canvasObj.type || "canvas", '<div class="prose-box">' + esc(canvasObj.excerpt || "") + "</div>", "");
  }

  function openGuide() {
    const htmlBody = `
      <div style="display:flex;flex-direction:column;gap:14px;font-size:13px;line-height:1.5;color:var(--text-secondary);">
        <div><strong style="color:var(--text-primary);">1. Continue &amp; Unresolved</strong><br/>Resume your active AI browser tab or any recent conversation without re-explaining context. Review <em>Original Goal</em>, <em>Locked Decisions</em>, <em>Open Loops</em>, <em>Linked Canvases</em>, and <em>Cross-Session Reflection</em>, then copy the baton prompt. Below the workspace, triage your <em>Open Loops</em> queue (<strong>Done</strong> / <strong>Snooze</strong> with Undo) and inspect <em>Orphan Canvases</em>.</div>
        <div><strong style="color:var(--text-primary);">2. Diagnostics &amp; Stats</strong><br/>Monitor local archive health in <em>System Health &amp; Doctor</em> (with <strong>Run Auto-Fix</strong>), review your volume and output metrics in <em>Archive Stats &amp; Seismograph</em> (or open the full interactive chart), and compare parallel cross-platform threads in <em>Multi-AI Comparisons</em>.</div>
        <div><strong style="color:var(--text-primary);">Keyboard Shortcuts</strong><br/>Press <code>1</code> or <code>2</code> to switch tabs, <code>/</code> to focus the active search bar, and <code>Esc</code> to dismiss banners or close previews.</div>
      </div>
    `;
    openDrawer("Command Center Guide", "2-Tab Workspace Overview", htmlBody, "");
  }

  /* ---- Global Keyboard Shortcuts ---- */
  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : "";
    const inEditable = tag === "input" || tag === "textarea" || tag === "select" || (e.target && e.target.isContentEditable);

    if (e.key === "Escape") {
      clearAllErrors();
      const bd = document.getElementById("cc-drawer-backdrop");
      if (bd && bd.classList.contains("open")) bd.classList.remove("open");
      if (inEditable && e.target.blur) e.target.blur();
      return;
    }

    if (inEditable || e.metaKey || e.ctrlKey || e.altKey) return;

    if (e.key === "1" || e.key === "2") {
      e.preventDefault();
      switchTab(TAB_ORDER[Number(e.key) - 1]);
      return;
    }

    if (e.key === "/") {
      const activePanel = document.querySelector(".tab-panel.active");
      if (!activePanel) return;
      const inp = activePanel.querySelector("[data-tab-input], input[type='text'], input[type='search']");
      if (inp) {
        e.preventDefault();
        inp.focus();
        if (inp.select) inp.select();
      }
    }
  });

  window.CC = {
    apiBase: API_BASE,
    activeTab: "continue",
    openGuide,
    openDrawer,
    openPreviewChat,
    openPreviewText,
    apiGet,
    apiPost,
    apiDelete,
    esc,
    safeUrl,
    copyText,
    showToast,
    showError,
    clearAllErrors,
    formatDate,
    sourcePill,
    switchTab,
    onTab,
    openContinue,
    checkApiHealth
  };

  /* ==================== TAB 1: CONTINUE & EXPANDED DETAILS ==================== */
  const T1 = {
    currentBrief: "",
    currentChatId: "",
    pickerItems: [],
    _lastLoops: [],
    _lastCanvases: [],
    _lastTitle: "",

    renderPicker(items) {
      this.pickerItems = items || [];
      const container = document.getElementById("continue-picker-list");
      if (!container) return;
      if (!this.pickerItems.length) {
        container.innerHTML = `<div class="empty-state">No recent chats found. Enter a chat name above.</div>`;
        return;
      }
      container.innerHTML = this.pickerItems.map((item) => {
        const ref = item.chat_id || item.title || "";
        const isActive = this.currentChatId && item.chat_id && this.currentChatId === item.chat_id;
        return `
          <button
            type="button"
            class="quick-picker-item${isActive ? " active" : ""}"
            data-chat-ref="${esc(ref)}"
            onclick="window.CC_T1.selectPicker(this.dataset.chatRef)"
            title="${esc(item.title || ref)}"
          >
            <span class="quick-picker-title">${esc(item.title || ref)}</span>
            <span class="row" style="gap: 6px;">
              ${item.source ? sourcePill(item.source) : ""}
              ${item.n_msgs != null ? `<span class="text-xs text-muted">${esc(item.n_msgs)} msgs</span>` : ""}
              ${item.tag ? `<span class="text-xs text-muted">&middot; ${esc(item.tag)}</span>` : ""}
            </span>
          </button>
        `;
      }).join("");
    },

    selectPicker(ref) {
      const inp = document.getElementById("continue-input");
      if (inp) inp.value = ref;
      this.load(ref);
    },

    async loadActiveTab() {
      const btn = document.getElementById("btn-load-active-tab");
      if (btn) btn.disabled = true;
      showError("continue-error", "");
      try {
        const res = await apiGet("/api/active-tab");
        const tab = res && res.active_tab;
        const ref = tab && (tab.chat_id || tab.url || tab.title);
        if (ref) {
          this.selectPicker(ref);
        } else {
          showToast("No active browser tab tracked yet", true);
        }
      } catch (err) {
        showError("continue-error", `Could not fetch active tab: ${err.message || err}`);
      } finally {
        if (btn) btn.disabled = false;
      }
    },

    async refreshOpenTabs() {
      const listEl = document.getElementById("open-tabs-list");
      const countEl = document.getElementById("open-tabs-count");
      try {
        const res = await apiGet("/api/open-tabs");
        const tabs = Array.isArray(res && res.tabs) ? res.tabs : [];
        if (countEl) countEl.textContent = String(tabs.length);
        if (!listEl) return;
        if (!tabs.length) {
          listEl.innerHTML = `<div class="empty-state">No open AI tabs reported yet.</div>`;
          return;
        }
        listEl.innerHTML = tabs.map((t) => {
          const tabId = t.tab_id != null ? String(t.tab_id) : "";
          const winId = t.window_id != null ? String(t.window_id) : "";
          const ref = t.chat_id || t.url || t.title || "";
          const title = t.title || t.url || `Tab ${tabId}`;
          const activeBadge = t.active ? `<span class="badge badge-ok">Active</span>` : "";
          return `
            <div class="list-row" style="gap: 6px; padding: 6px 8px;">
              <div class="stack-sm grow" style="gap: 2px; min-width: 0;">
                <span class="truncate text-sm" style="font-weight: 500; color: var(--text-primary);" title="${esc(title)}">${esc(title)}</span>
                <div class="row" style="gap: 4px;">
                  ${t.source ? sourcePill(t.source) : ""}
                  ${activeBadge}
                </div>
              </div>
              <div class="row-nowrap" style="gap: 4px;">
                <button class="btn btn-primary btn-xs" type="button" data-tab-id="${esc(tabId)}" data-win-id="${esc(winId)}" onclick="window.CC_T1.switchToTab(this.dataset.tabId, this.dataset.winId)" title="Switch Chrome to this tab">Switch</button>
                ${ref ? `<button class="btn btn-ghost btn-xs" type="button" data-ref="${esc(ref)}" onclick="window.CC_T1.selectPicker(this.dataset.ref)" title="Load continuation brief">Load</button>` : ""}
              </div>
            </div>
          `;
        }).join("");
      } catch (err) {
        if (listEl) listEl.innerHTML = `<div class="empty-state">Could not load open tabs.</div>`;
      }
    },

    async switchToTab(tabId, winId) {
      const payload = {};
      if (tabId !== "" && tabId != null) payload.tab_id = Number(tabId);
      if (winId !== "" && winId != null) payload.window_id = Number(winId);
      try {
        const resp = await fetch("/api/open-tabs/focus", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.ok === false) {
          showToast(data.error || "Could not switch tab", true);
          return;
        }
        showToast("Switched tab in Chrome");
        setTimeout(() => this.refreshOpenTabs(), 450);
      } catch (err) {
        showToast(`Switch failed: ${err.message || err}`, true);
      }
    },

    async refreshPicker() {
      this.refreshOpenTabs();
      const res = await apiGet("/api/radar?limit=20").catch(() => ({}));
      const loops = Array.isArray(res && res.open_loops) ? res.open_loops : [];
      const seen = new Set();
      const merged = [];
      loops.forEach((it) => {
        if (!it) return;
        const key = it.chat_id || it.title;
        if (!key || seen.has(key)) return;
        seen.add(key);
        merged.push({
          chat_id: it.chat_id || "",
          title: it.title || it.chat_id || "Untitled Chat",
          source: it.source || "",
          n_msgs: it.n_msgs,
          tag: "Open Loop"
        });
      });
      this.renderPicker(merged.slice(0, 14));
    },

    copyBrief() {
      if (!this.currentBrief) {
        showToast("No continuation brief loaded yet", true);
        return;
      }
      copyText(this.currentBrief, "baton prompt");
    },

    _loadAbort: null,

    copyLoopPrompt(idx) {
      const loops = this._lastLoops || [];
      const raw = loops[idx];
      const loopText = typeof raw === "string" ? raw : (raw && (raw.text || raw.question || raw.title || raw.summary) ? String(raw.text || raw.question || raw.title || raw.summary) : "");
      if (!loopText) return;
      const title = this._lastTitle ? `Continuing "${this._lastTitle}": ` : "";
      copyText(`${title}Let's resolve this open loop next:\n${loopText}`, "open loop prompt");
    },

    async load(rawQuery) {
      const q = (rawQuery || "").trim();
      if (!q) {
        showError("continue-error", "Please enter a chat name, ID, or URL to continue.");
        return;
      }

      if (this._loadAbort) {
        try { this._loadAbort.abort(); } catch (_) {}
      }
      const ctrl = new AbortController();
      this._loadAbort = ctrl;

      showError("continue-error", "");
      const loadingEl = document.getElementById("continue-loading");
      const emptyEl = document.getElementById("continue-empty");
      const resEl = document.getElementById("continue-result");
      const submitBtn = document.getElementById("continue-submit");

      if (loadingEl) loadingEl.style.display = "block";
      if (emptyEl) emptyEl.style.display = "none";
      if (submitBtn) submitBtn.disabled = true;

      try {
        const data = await apiGet(`/api/continue?chat_name=${encodeURIComponent(q)}`, { signal: ctrl.signal });
        if (this._loadAbort !== ctrl) return;
        if (!data || data.found === false) {
          if (resEl) resEl.style.display = "none";
          if (emptyEl) emptyEl.style.display = "block";
          showError("continue-error", (data && data.error) || `No matching chat found for "${q}".`);
          return;
        }
        this.render(data);
        if (resEl) resEl.style.display = "flex";
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (resEl) resEl.style.display = "none";
        if (emptyEl) emptyEl.style.display = "block";
        showError("continue-error", `Failed to load continuation brief: ${err.message || err}`);
      } finally {
        if (this._loadAbort === ctrl) {
          this._loadAbort = null;
          if (loadingEl) loadingEl.style.display = "none";
          if (submitBtn) submitBtn.disabled = false;
        }
      }
    },

    render(data) {
      const chat = data.chat || {};
      const sampling = data.sampling || {};
      const decisions = Array.isArray(data.locked_decisions) ? data.locked_decisions : [];
      const loops = Array.isArray(data.open_loops) ? data.open_loops : [];
      const canvases = Array.isArray(data.linked_canvases) ? data.linked_canvases : [];
      const refl = data.cross_session_reflection || {};
      const relSessions = Array.isArray(refl.related_sessions) ? refl.related_sessions : [];
      const memNotes = Array.isArray(refl.memory_notes) ? refl.memory_notes : [];

      this.currentBrief = typeof data.continuation_brief === "string" ? data.continuation_brief : "";
      this.currentChatId = chat.chat_id || chat.id || data.chat_id || "";
      this._lastLoops = loops;
      this._lastCanvases = canvases;
      this._lastTitle = chat.title || "";
      this.renderPicker(this.pickerItems);

      const totalTurns = sampling.total_turns != null ? sampling.total_turns : (chat.n_msgs != null ? chat.n_msgs : 0);
      const tier = sampling.tier || "standard";
      const sampleBreakdown = (sampling.beginning_count != null || sampling.middle_count != null || sampling.end_count != null)
        ? `Beginning ${sampling.beginning_count || 0} \u00b7 Middle ${sampling.middle_count || 0} \u00b7 End ${sampling.end_count || 0}`
        : "";
      const estTokens = data.estimated_tokens != null ? `~${Number(data.estimated_tokens).toLocaleString()} tokens` : "";

      document.getElementById("continue-header-card").innerHTML = `
        <div class="row-between" style="align-items: flex-start;">
          <div class="stack-sm grow">
            <div class="row">
              <h1 style="margin: 0; font-size: 16px; font-weight: 600; letter-spacing: -0.015em;">${esc(chat.title || "Untitled Chat")}</h1>
              ${chat.source ? sourcePill(chat.source) : ""}
            </div>
            <div class="row text-xs text-secondary">
              <span class="badge badge-accent" title="${esc(sampleBreakdown)}">${esc(tier)} &middot; ${esc(totalTurns)} turns</span>
              ${estTokens ? `<span class="badge">${esc(estTokens)}</span>` : ""}
              ${chat.updated ? `<span class="text-muted">Updated ${esc(formatDate(chat.updated))}</span>` : ""}
              ${sampleBreakdown ? `<span class="text-muted">${esc(sampleBreakdown)}</span>` : ""}
            </div>
          </div>
          <div class="row-nowrap">
            <button class="btn btn-primary btn-sm" type="button" onclick="window.CC_T1.copyBrief()">Copy Baton Prompt</button>
            ${safeUrl(chat.url) ? `<a class="btn btn-sm" href="${esc(safeUrl(chat.url))}" target="_blank" rel="noopener noreferrer">Open Chat &#8599;</a>` : ""}
          </div>
        </div>
      `;

      document.getElementById("continue-goal").innerHTML = data.original_goal
        ? `<p style="margin: 0; color: var(--text-primary);">${esc(data.original_goal)}</p>`
        : `<span class="text-muted">No original goal extracted.</span>`;

      document.getElementById("continue-decisions-count").textContent = String(decisions.length);
      document.getElementById("continue-decisions").innerHTML = decisions.length
        ? decisions.map((d, i) => {
            const decTxt = typeof d === "string" ? d : (d && (d.text || d.decision || d.summary || d.title) ? String(d.text || d.decision || d.summary || d.title) : "");
            return `
            <div class="list-row">
              <div class="row" style="align-items: flex-start; flex-wrap: nowrap;">
                <span class="badge badge-ok" style="flex-shrink: 0;">${i + 1}</span>
                <span class="text-sm" style="color: var(--text-primary);">${esc(decTxt)}</span>
              </div>
            </div>
          `;
          }).join("")
        : `<div class="empty-state">No locked decisions detected in this session.</div>`;

      document.getElementById("continue-loops-count").textContent = String(loops.length);
      document.getElementById("continue-loops").innerHTML = loops.length
        ? loops.map((loop, i) => {
            const loopTxt = typeof loop === "string" ? loop : (loop && (loop.text || loop.question || loop.title || loop.summary) ? String(loop.text || loop.question || loop.title || loop.summary) : "");
            return `
            <div class="list-row">
              <span class="text-sm grow" style="color: var(--text-primary);">${esc(loopTxt)}</span>
              <div class="hover-actions">
                <button class="btn btn-ghost btn-sm" type="button" onclick="window.CC_T1.copyLoopPrompt(${i})" title="Copy as continuation prompt">Copy as Prompt</button>
              </div>
            </div>
          `;
          }).join("")
        : `<div class="empty-state">No open loops detected.</div>`;

      document.getElementById("continue-canvases-count").textContent = String(canvases.length);
      document.getElementById("continue-canvases").innerHTML = canvases.length
        ? canvases.map((c, idx) => {
            if (!c) return "";
            return `
            <div class="list-row">
              <div class="stack-sm grow" style="gap: 4px; min-width: 0;">
                <div class="row">
                  <span style="font-weight: 500; color: var(--text-primary);">${esc(c.title || "Untitled Canvas")}</span>
                  ${c.type ? `<span class="badge badge-canvas">${esc(c.type)}</span>` : ""}
                </div>
                ${c.excerpt ? `<div class="text-xs text-secondary clamp-2">${esc(c.excerpt)}</div>` : ""}
                ${c.updated ? `<span class="text-xs text-muted">Updated ${esc(formatDate(c.updated))}</span>` : ""}
              </div>
              ${c.excerpt ? `<button class="btn btn-ghost btn-sm" type="button" onclick="CC.openPreviewText('', window.CC_T1._lastCanvases[${idx}])">Preview</button>` : ""}
            </div>
          `;
          }).join("")
        : `<div class="empty-state">No linked canvases for this chat.</div>`;

      const totalRefl = relSessions.length + memNotes.length;
      document.getElementById("continue-reflection-count").textContent = String(totalRefl);

      const sessionsHtml = relSessions.length
        ? relSessions.map((s) => {
            if (typeof s === "string") {
              return `<div class="list-row"><span class="text-sm">${esc(s)}</span></div>`;
            }
            const ref = s.chat_id || s.id || s.title || "";
            const title = s.title || ref || "Related Session";
            const takeaways = Array.isArray(s.key_takeaways) ? s.key_takeaways : [];
            const updates = Array.isArray(s.potential_updates_or_conflicts) ? s.potential_updates_or_conflicts : [];
            const sharedList = Array.isArray(s.shared_entities) ? s.shared_entities : [];
            const shared = sharedList.length
              ? `<div class="row" style="gap: 4px; margin-top: 4px;">${sharedList.slice(0, 4).map((e) => `<span class="reason-chip">${esc(e)}</span>`).join("")}</div>`
              : (s.relation_reason ? `<div class="row" style="gap: 4px; margin-top: 4px;"><span class="reason-chip">${esc(s.relation_reason)}</span></div>` : "");
            const snippet = s.summary || s.snippet || takeaways[0] || updates[0] || s.reason || "";
            return `
              <div class="list-row">
                <div class="stack-sm grow" style="gap: 3px; min-width: 0;">
                  <div class="row">
                    <span class="truncate" style="font-weight: 500; color: var(--text-primary);">${esc(title)}</span>
                    ${s.source ? sourcePill(s.source) : ""}
                    ${s.n_msgs != null ? `<span class="text-xs text-muted">${esc(s.n_msgs)} msgs</span>` : ""}
                  </div>
                  ${snippet ? `<div class="text-xs text-secondary clamp-2">${esc(snippet)}</div>` : ""}
                  ${shared}
                </div>
                <div class="hover-actions">
                  ${ref ? `<button class="btn btn-ghost btn-sm" type="button" data-ref="${esc(ref)}" onclick="CC.openContinue(this.dataset.ref)">Continue</button>` : ""}
                  ${safeUrl(s.url) ? `<a class="btn btn-ghost btn-sm" href="${esc(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer">&#8599;</a>` : ""}
                </div>
              </div>
            `;
          }).join("")
        : `<div class="text-xs text-muted">No related sessions found.</div>`;

      const notesHtml = memNotes.length
        ? memNotes.map((n) => {
            if (typeof n === "string") {
              return `<div class="list-row"><span class="text-sm">${esc(n)}</span></div>`;
            }
            const title = n.title || "Memory Note";
            const body = n.content || n.summary || n.snippet || "";
            const status = n.status ? `<span class="badge ${n.status === "active" ? "badge-ok" : "badge-warn"}">${esc(n.status)}</span>` : "";
            const pinned = n.pinned ? `<span class="badge badge-accent">Pinned</span>` : "";
            return `
              <div class="list-row">
                <div class="stack-sm grow" style="gap: 3px; min-width: 0;">
                  <div class="row">
                    <span style="font-weight: 500; color: var(--text-primary);">${esc(title)}</span>
                    ${pinned}${status}
                  </div>
                  ${body ? `<div class="text-xs text-secondary clamp-3">${esc(body)}</div>` : ""}
                  ${n.updated ? `<div class="text-xs text-muted">${esc(formatDate(n.updated))}</div>` : ""}
                </div>
              </div>
            `;
          }).join("")
        : `<div class="text-xs text-muted">No related memory notes found.</div>`;

      document.getElementById("continue-reflection").innerHTML = `
        <div>
          <div class="section-heading">Related Sessions (${relSessions.length})</div>
          <div class="stack-sm">${sessionsHtml}</div>
        </div>
        <div>
          <div class="section-heading">Memory Notes (${memNotes.length})</div>
          <div class="stack-sm">${notesHtml}</div>
        </div>
      `;

      document.getElementById("continue-brief-tokens").textContent = estTokens || "Brief";
      document.getElementById("continue-brief-pre").textContent = this.currentBrief || "(Empty continuation brief)";
    }
  };
  window.CC_T1 = T1;

  /* ==================== TAB 1 (LOWER): UNRESOLVED QUEUE ==================== */
  const UNRESOLVED = {
    radar: null,
    selectedSource: "all",
    loaded: false,
    limit: 20,

    showMore() {
      this.limit = (this.limit || 20) + 20;
      this.load();
    },

    async triage(itemKey, state) {
      try {
        await apiPost("/api/triage", { item_key: itemKey, state: state, snooze_days: 3 });
        showToast(`${state === "snoozed" ? "Snoozed 3d" : "Marked done"} — Undo?`, false, 5000);
        const container = document.getElementById("toast-container");
        if (container && container.lastElementChild) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "btn btn-xs btn-accent";
          btn.textContent = "Undo";
          btn.onclick = async () => {
            btn.disabled = true;
            try {
              await apiDelete(`/api/triage/${encodeURIComponent(itemKey)}`);
              showToast("Triage undone");
              this.load();
            } catch (err) {
              btn.disabled = false;
              showError("radar-error", `Undo failed: ${err.message || err}`);
            }
          };
          container.lastElementChild.appendChild(btn);
        }
        this.load();
      } catch (err) {
        showError("radar-error", `Triage failed: ${err.message || err}`);
      }
    },

    async load() {
      showError("radar-error", "");
      const btn = document.getElementById("radar-refresh-btn");
      if (btn) btn.disabled = true;

      const lim = this.limit || 20;
      try {
        const data = await apiGet(`/api/radar?limit=${encodeURIComponent(lim)}`);
        this.radar = data || {};
      } catch (err) {
        this.radar = {};
        showError("radar-error", `Unresolved Queue (/api/radar): ${err.message || err}`);
      }

      this.loaded = true;
      this.renderSourceChips();
      this.render();
      if (btn) btn.disabled = false;
    },

    setSource(src) {
      this.selectedSource = src;
      this.renderSourceChips();
      this.render();
    },

    renderSourceChips() {
      const loops = (this.radar && Array.isArray(this.radar.open_loops)) ? this.radar.open_loops : [];
      const counts = {};
      loops.forEach((it) => {
        const s = ((it && it.source) || "unknown").toString().trim().toLowerCase();
        counts[s] = (counts[s] || 0) + 1;
      });
      const total = loops.length;
      const sources = Object.keys(counts).sort();
      if (this.selectedSource !== "all" && !counts[this.selectedSource]) {
        this.selectedSource = "all";
      }

      const container = document.getElementById("radar-source-chips");
      if (!container) return;
      const chips = [
        `<button class="chip${this.selectedSource === "all" ? " active" : ""}" type="button" onclick="window.CC_UNRESOLVED.setSource('all')">All <span class="chip-count">${total}</span></button>`
      ];
      sources.forEach((s) => {
        const label = s.charAt(0).toUpperCase() + s.slice(1);
        chips.push(
          `<button class="chip${this.selectedSource === s ? " active" : ""}" type="button" data-src="${esc(s)}" onclick="window.CC_UNRESOLVED.setSource(this.dataset.src)">${esc(label)} <span class="chip-count">${counts[s]}</span></button>`
        );
      });
      container.innerHTML = chips.join("");
    },

    render() {
      const q = ((document.getElementById("radar-filter-input") || {}).value || "").trim().toLowerCase();
      const srcFilter = this.selectedSource;

      const matchSource = (item) => {
        if (srcFilter === "all") return true;
        return ((item && item.source) || "unknown").toString().trim().toLowerCase() === srcFilter;
      };
      const matchText = (...fields) => {
        if (!q) return true;
        return fields.some((f) => String(f || "").toLowerCase().includes(q));
      };

      const rawLoops = (this.radar && Array.isArray(this.radar.open_loops)) ? this.radar.open_loops : [];
      const rawOrphans = (this.radar && Array.isArray(this.radar.orphan_canvases)) ? this.radar.orphan_canvases : [];

      const loops = rawLoops.filter((it) => it && matchSource(it) && matchText(it.title, it.source, it.last_turn_preview, (it.reasons || []).join(" "), (it.reason_labels || []).join(" ")));
      const orphans = rawOrphans.filter((it) => it && matchText(it.title, it.chat_title, it.type, it.preview, (it.reasons || []).join(" "), (it.reason_labels || []).join(" ")));

      const statLoops = document.getElementById("stat-open-loops");
      const statOrphans = document.getElementById("stat-orphan-canvases");
      const loopsBadge = document.getElementById("radar-loops-badge");
      const orphansBadge = document.getElementById("radar-orphans-badge");
      if (statLoops) statLoops.textContent = String(loops.length);
      if (statOrphans) statOrphans.textContent = String(orphans.length);
      if (loopsBadge) loopsBadge.textContent = String(loops.length);
      if (orphansBadge) orphansBadge.textContent = String(orphans.length);

      const totalLoops = Number(this.radar && this.radar.totals && this.radar.totals.open_loops) || rawLoops.length;
      const showMoreLoops = totalLoops > rawLoops.length
        ? `<button class="btn btn-ghost btn-sm" type="button" onclick="window.CC_UNRESOLVED.showMore()">Show more (${rawLoops.length} of ${totalLoops})</button>`
        : "";

      const loopsEl = document.getElementById("radar-open-loops");
      if (loopsEl) {
        loopsEl.innerHTML = loops.length
          ? loops.map((it) => {
              const ref = it.chat_id || it.title || "";
              const reasons = Array.isArray(it.reason_labels) && it.reason_labels.length ? it.reason_labels : (Array.isArray(it.reasons) ? it.reasons : []);
              const tKey = it.chat_id ? `chat:${it.chat_id}` : "";
              return `
                <div class="card-interactive stack-sm" style="gap: 7px;">
                  <div class="row-between" style="align-items: flex-start;">
                    <div class="stack-sm grow" style="gap: 4px; min-width: 0;">
                      <div class="row">
                        <span style="font-weight: 600; color: var(--text-primary);">${esc(it.title || ref)}</span>
                        ${it.source ? sourcePill(it.source) : ""}
                        <span class="text-xs text-muted">${esc(it.n_msgs != null ? it.n_msgs : 0)} msgs</span>
                        ${it.updated ? `<span class="text-xs text-muted">&middot; ${esc(formatDate(it.updated))}</span>` : ""}
                      </div>
                      ${it.last_turn_preview ? `<div class="text-sm text-secondary clamp-2">${esc(it.last_turn_preview)}</div>` : ""}
                    </div>
                  </div>
                  <div class="row-between">
                    <div class="row" style="gap: 5px;">
                      ${reasons.map((r) => `<span class="reason-chip">${esc(r)}</span>`).join("")}
                    </div>
                    <div class="hover-actions">
                      <button class="btn btn-primary btn-sm" type="button" data-ref="${esc(ref)}" onclick="CC.openContinue(this.dataset.ref)">Continue</button>
                      <button class="btn btn-ghost btn-sm" type="button" data-ref="${esc(ref)}" onclick="CC.openPreviewChat(this.dataset.ref)">Preview</button>
                      ${tKey ? `<button class="btn btn-ghost btn-sm" type="button" data-tkey="${esc(tKey)}" onclick="window.CC_UNRESOLVED.triage(this.dataset.tkey, 'done')" title="Mark resolved">Done</button><button class="btn btn-ghost btn-sm" type="button" data-tkey="${esc(tKey)}" onclick="window.CC_UNRESOLVED.triage(this.dataset.tkey, 'snoozed')" title="Snooze 3 days">Snooze</button>` : ""}
                      ${safeUrl(it.url) ? `<a class="btn btn-ghost btn-sm" href="${esc(safeUrl(it.url))}" target="_blank" rel="noopener noreferrer">Open &#8599;</a>` : ""}
                    </div>
                  </div>
                </div>
              `;
            }).join("") + showMoreLoops
          : `<div class="empty-state">No open loops match the current filter.</div>`;
      }

      const orphansEl = document.getElementById("radar-orphan-canvases");
      if (orphansEl) {
        orphansEl.innerHTML = orphans.length
          ? orphans.map((c) => {
              const reasons = Array.isArray(c.reason_labels) && c.reason_labels.length ? c.reason_labels : (Array.isArray(c.reasons) ? c.reasons : []);
              return `
                <div class="card-interactive stack-sm" style="gap: 6px;">
                  <div class="row-between">
                    <div class="row grow" style="min-width: 0;">
                      <span class="truncate" style="font-weight: 600; color: var(--text-primary);">${esc(c.title || "Untitled Canvas")}</span>
                      ${c.type ? `<span class="badge badge-canvas">${esc(c.type)}</span>` : ""}
                    </div>
                  </div>
                  ${c.chat_title ? `<div class="text-xs text-muted">From chat: <span class="text-secondary">${esc(c.chat_title)}</span></div>` : ""}
                  ${c.preview ? `<div class="text-sm text-secondary clamp-2">${esc(c.preview)}</div>` : ""}
                  ${reasons.length ? `<div class="row" style="gap: 5px;">${reasons.map((r) => `<span class="reason-chip">${esc(r)}</span>`).join("")}</div>` : ""}
                </div>
              `;
            }).join("")
          : `<div class="empty-state">No orphan canvases found.</div>`;
      }
    }
  };
  window.CC_UNRESOLVED = UNRESOLVED;

  /* ==================== TAB 2: DIAGNOSTICS & STATS ==================== */
  const DIAG = {
    loaded: false,

    probeSeverityClass(status) {
      const s = String(status || "").toLowerCase();
      if (["ok", "healthy", "pass", "passed", "good", "ready"].indexOf(s) !== -1) return "ok";
      if (["warn", "warning", "degraded", "skipped", "partial"].indexOf(s) !== -1) return "warn";
      return "err";
    },

    renderDoctor(doc) {
      const bodyEl = document.getElementById("doctor-body");
      const badgeEl = document.getElementById("doctor-badge");
      if (!bodyEl) return;

      const isHealthy = Boolean(doc && (doc.healthy === true || doc.ok === true));
      if (badgeEl) {
        badgeEl.textContent = isHealthy ? "HEALTHY" : "DEGRADED";
        badgeEl.className = "pill " + (isHealthy ? "pill-ok" : "pill-warn");
      }

      const probesObj = (doc && doc.probes && typeof doc.probes === "object") ? doc.probes : {};
      const topIssues = Array.isArray(doc && doc.issues) ? doc.issues : [];
      const probeNames = Object.keys(probesObj);

      const metaParts = [];
      if (doc && doc.db_path) metaParts.push("DB: " + doc.db_path);
      if (doc && doc.root_dir) metaParts.push("Root: " + doc.root_dir);
      const metaHtml = metaParts.length ? ('<div class="doc-meta-line">' + esc(metaParts.join("  |  ")) + "</div>") : "";

      let matrixHtml = "";
      if (probeNames.length) {
        matrixHtml = '<div class="probe-matrix">' + probeNames.map((name) => {
          const info = probesObj[name] || {};
          const status = info.status || (info.detected === false ? "not_detected" : "ok");
          const dotCls = this.probeSeverityClass(status);
          const pillCls = dotCls === "ok" ? "pill-ok" : (dotCls === "warn" ? "pill-warn" : "pill-err");
          const probeIssues = Array.isArray(info.issues) ? info.issues : [];
          const matchedTop = topIssues.filter((iss) => iss && iss.probe === name);

          const renderedMsgs = [];
          const seen = {};
          probeIssues.forEach((iss) => {
            const txt = typeof iss === "string" ? iss : (iss && iss.message ? iss.message : JSON.stringify(iss));
            if (txt && !seen[txt]) {
              seen[txt] = true;
              renderedMsgs.push({ text: txt, fixed: Boolean(iss && iss.fixed), fixable: Boolean(iss && iss.fixable) });
            }
          });
          matchedTop.forEach((iss) => {
            const txt = iss.message || "";
            if (txt && !seen[txt]) {
              seen[txt] = true;
              renderedMsgs.push({ text: txt, fixed: Boolean(iss.fixed), fixable: Boolean(iss.fixable) });
            }
          });

          const issuesHtml = renderedMsgs.length
            ? ('<ul class="probe-issues">' + renderedMsgs.map((m) => (
                "<li>" + esc(m.text) +
                (m.fixed ? ' <span class="pill pill-ok" style="padding:1px 6px;font-size:10px;">fixed</span>' : "") +
                (!m.fixed && m.fixable ? ' <span class="pill pill-warn" style="padding:1px 6px;font-size:10px;">fixable</span>' : "") +
                "</li>"
              )).join("") + "</ul>")
            : "";

          return (
            '<div class="probe-row">' +
              '<div class="probe-row-top">' +
                '<span class="probe-name-wrap">' +
                  '<span class="probe-dot ' + dotCls + '"></span>' +
                  '<span>' + esc(name) + "</span>" +
                "</span>" +
                '<span class="pill ' + pillCls + '">' + esc(status) + "</span>" +
              "</div>" +
              issuesHtml +
            "</div>"
          );
        }).join("") + "</div>";
      } else if (topIssues.length) {
        matrixHtml = '<ul class="list">' + topIssues.map((iss) => {
          const sev = this.probeSeverityClass(iss.severity);
          const pillCls = sev === "ok" ? "pill-ok" : (sev === "warn" ? "pill-warn" : "pill-err");
          return (
            '<li class="list-item">' +
              '<div class="item-top">' +
                '<span class="item-title">' + esc(iss.probe || "System") + "</span>" +
                '<span class="pill ' + pillCls + '">' + esc(iss.severity || "issue") + "</span>" +
              "</div>" +
              '<div class="item-body">' + esc(iss.message || "") + "</div>" +
            "</li>"
          );
        }).join("") + "</ul>";
      } else {
        matrixHtml = '<div class="empty-state">All environment diagnostics passed with no reported issues.</div>';
      }

      const rawDetails =
        '<details class="doc-raw-details">' +
          "<summary>View Raw JSON</summary>" +
          '<pre class="prose-box mono">' + esc(JSON.stringify(doc || {}, null, 2)) + "</pre>" +
        "</details>";

      bodyEl.innerHTML = metaHtml + matrixHtml + rawDetails;
    },

    async runDoctorAutoFix() {
      const btn = document.getElementById("btn-doctor-autofix");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Fixing...";
      }
      showError("diagnostics-error", "");
      try {
        const res = await apiGet("/api/doctor?fix=true&dry_run=false", { timeoutMs: 60000 });
        this.renderDoctor(res || {});
        showToast("Environment Doctor auto-fix completed.");
      } catch (err) {
        showError("diagnostics-error", "Doctor Auto-Fix failed: " + (err && err.message ? err.message : String(err)));
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Run Auto-Fix";
        }
      }
    },

    buildSparklineSvg(dailySeries, signalMetric) {
      if (!Array.isArray(dailySeries) || !dailySeries.length) {
        return '<div class="empty-state">No daily activity series recorded in this window.</div>';
      }
      const w = 480;
      const h = 76;
      const padX = 6;
      const padTop = 8;
      const padBot = 8;
      const usableW = w - padX * 2;
      const usableH = h - padTop - padBot;

      const logVals = dailySeries.map((d) => Math.log1p(Math.max(0, Number((d && d.signal) || 0))));
      const maxLog = logVals.reduce((acc, v) => (v > acc ? v : acc), 0.001);
      const n = dailySeries.length;
      const stepX = n > 1 ? (usableW / (n - 1)) : 0;

      const pts = [];
      let markersHtml = "";

      dailySeries.forEach((d, i) => {
        const x = n > 1 ? (padX + i * stepX) : (w / 2);
        const y = padTop + usableH - (logVals[i] / maxLog) * usableH;
        pts.push(x.toFixed(1) + "," + y.toFixed(1));
        const tip = (d.date || "") + ": " + (d.signal || 0) + " " + (signalMetric || "events") +
          " (" + (d.chats || 0) + " chats, " + (d.canvases || 0) + " canvases)" + (d.is_spike ? " [SPIKE]" : "");
        const r = d.is_spike ? 3.8 : 2.2;
        const fill = d.is_spike ? "#f43f5e" : "#22d3ee";
        const opacity = d.is_spike ? "1" : "0.75";
        markersHtml +=
          '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + r + '" fill="' + fill + '" fill-opacity="' + opacity + '">' +
            "<title>" + esc(tip) + "</title>" +
          "</circle>";
      });

      const baselineY = (padTop + usableH).toFixed(1);
      const firstX = n > 1 ? padX.toFixed(1) : (w / 2).toFixed(1);
      const lastX = n > 1 ? (padX + (n - 1) * stepX).toFixed(1) : (w / 2).toFixed(1);
      const areaPts = firstX + "," + baselineY + " " + pts.join(" ") + " " + lastX + "," + baselineY;
      const firstDate = dailySeries[0].date || "";
      const lastDate = dailySeries[n - 1].date || "";

      return (
        '<div class="seis-spark-box">' +
          '<div class="seis-spark-head">' +
            '<span>Daily Activity Sparkline (log-scaled &middot; ' + esc(signalMetric || "signal") + ")</span>" +
            '<span class="mono">' + esc(firstDate) + " &rarr; " + esc(lastDate) + "</span>" +
          "</div>" +
          '<svg class="seis-svg" viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" role="img" aria-label="Log-scaled daily activity sparkline">' +
            '<defs><linearGradient id="cc-seis-grad" x1="0" y1="0" x2="0" y2="1">' +
              '<stop offset="0%" stop-color="#22d3ee" stop-opacity="0.34"/>' +
              '<stop offset="100%" stop-color="#22d3ee" stop-opacity="0.02"/>' +
            "</linearGradient></defs>" +
            '<polygon points="' + areaPts + '" fill="url(#cc-seis-grad)"/>' +
            '<polyline points="' + pts.join(" ") + '" fill="none" stroke="#22d3ee" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>' +
            markersHtml +
          "</svg>" +
        "</div>"
      );
    },

    renderSeismograph(seis) {
      const bodyEl = document.getElementById("seismograph-body");
      const badgeEl = document.getElementById("seismograph-badge");
      const fullLink = document.getElementById("link-full-seismograph");
      if (fullLink) fullLink.setAttribute("href", apiUrl("/api/seismograph/html"));
      if (!bodyEl) return;

      const chatsCount = Number((seis && seis.chats_count) || 0);
      const canvasesCount = Number((seis && seis.canvases_count) || 0);
      const outputPct = Math.round((Number((seis && seis.shipping_ratio) || 0)) * 100);
      const canvasesPerChat = Number((seis && seis.canvases_per_chat) || 0).toFixed(2);
      const spikes = Array.isArray(seis && seis.curiosity_spikes) ? seis.curiosity_spikes : [];
      const series = Array.isArray(seis && seis.daily_series) ? seis.daily_series : [];
      const metric = (seis && seis.signal_metric) || "messages";

      if (badgeEl) badgeEl.textContent = spikes.length + (spikes.length === 1 ? " spike" : " spikes");

      const kpiHtml =
        '<div class="kpi-row">' +
          '<div class="kpi"><div class="kpi-label">Chats</div><div class="kpi-val">' + esc(chatsCount) + "</div></div>" +
          '<div class="kpi"><div class="kpi-label">Canvases</div><div class="kpi-val">' + esc(canvasesCount) + "</div></div>" +
          '<div class="kpi"><div class="kpi-label">Chats With Output %</div><div class="kpi-val">' + esc(outputPct) + "%</div></div>" +
          '<div class="kpi"><div class="kpi-label">Canvases/Chat</div><div class="kpi-val">' + esc(canvasesPerChat) + "</div></div>" +
        "</div>";

      const sparkHtml = this.buildSparklineSvg(series, metric);

      let spikesHtml = '<div class="empty-state">No curiosity spikes detected in this window.</div>';
      if (spikes.length) {
        spikesHtml = '<ul class="list">' + spikes.map((sp) => {
          const topics = Array.isArray(sp.topics) ? sp.topics.filter(Boolean) : [];
          const zVal = Number(sp.z_score || 0).toFixed(2);
          const spMetric = sp.metric || metric;
          return (
            '<li class="list-item">' +
              '<div class="item-top">' +
                '<span class="item-title mono">' + esc(sp.date || "Spike") + "</span>" +
                '<div class="row" style="gap: 5px;">' +
                  '<span class="pill pill-info mono">' + esc(String(sp.signal || 0) + " " + spMetric) + "</span>" +
                  '<span class="pill pill-err mono">z=' + esc(zVal) + "</span>" +
                "</div>" +
              "</div>" +
              (topics.length
                ? ('<div class="spike-topics-wrap">' + topics.map((t) => '<span class="pill pill-cyan">' + esc(t) + "</span>").join("") + "</div>")
                : '<div class="dim">No tagged topics on this date.</div>') +
            "</li>"
          );
        }).join("") + "</ul>";
      }

      bodyEl.innerHTML = kpiHtml + sparkHtml + spikesHtml;
    },

    renderPastSelfCritic(critic) {
      if (!critic) return "";
      if (typeof critic === "string") {
        return (
          '<div class="critic-callout">' +
            '<div class="critic-callout-title"><span>Past-Self Critic</span><span class="pill pill-err">Counter-Evidence</span></div>' +
            '<div class="critic-callout-body">' + esc(critic) + "</div>" +
          "</div>"
        );
      }
      if (typeof critic !== "object") return "";

      const rawItems = critic.cautionary_echoes || critic.counter_evidence || critic.lessons || critic.superseded_decisions || critic.matches || critic.items;
      const items = Array.isArray(rawItems) ? rawItems : [];
      const headline = critic.verdict || critic.summary || critic.critique || critic.warning || critic.message || (items.length ? ("Found " + items.length + " cautionary lesson(s) from your past sessions:") : "");
      const badge = critic.risk_level || critic.severity || (items.length ? (items.length + " warnings") : "Past-Self Critic");

      let listHtml = "";
      if (items.length) {
        listHtml = '<ul class="probe-issues" style="margin-top:8px;">' + items.map((it) => {
          if (!it) return "";
          if (typeof it === "string") return "<li>" + esc(it) + "</li>";
          const t = it.title || it.decision || it.lesson || it.topic || "";
          const sig = Array.isArray(it.caution_signals) && it.caution_signals.length ? (" [" + it.caution_signals.join(", ") + "]") : "";
          const d = it.excerpt || it.reason || it.detail || it.snippet || it.content || it.summary || "";
          const contBtn = it.chat_id ? (' <button type="button" class="btn btn-xs btn-accent" data-continue-chat="' + esc(it.chat_id) + '">Open</button>') : "";
          return "<li>" + (t ? ("<strong>" + esc(t) + "</strong>" + esc(sig) + (d ? ": " : "")) : "") + esc(d) + contBtn + "</li>";
        }).join("") + "</ul>";
      }

      if (!headline && !listHtml) return "";

      return (
        '<div class="critic-callout">' +
          '<div class="critic-callout-title">' +
            '<span>Past-Self Critic</span>' +
            '<span class="pill pill-err">' + esc(badge) + "</span>" +
          "</div>" +
          (headline ? '<div class="critic-callout-body">' + esc(headline) + "</div>" : "") +
          listHtml +
        "</div>"
      );
    },

    renderCouncil(council) {
      const bodyEl = document.getElementById("council-body");
      const badgeEl = document.getElementById("council-badge");
      if (!bodyEl) return;

      const criticHtml = this.renderPastSelfCritic(council && council.critic);
      const sessions = Array.isArray(council && council.parallel_sessions) ? council.parallel_sessions : [];
      if (badgeEl) badgeEl.textContent = sessions.length + (sessions.length === 1 ? " session" : " sessions");

      if (!sessions.length) {
        bodyEl.innerHTML = criticHtml + '<div class="empty-state">No parallel multi-AI sessions detected in the current window.</div>';
        return;
      }

      const groupsHtml = '<div class="list">' + sessions.map((grp) => {
        const kws = Array.isArray(grp.shared_keywords) ? grp.shared_keywords.filter(Boolean) : [];
        const chats = Array.isArray(grp.chats) ? grp.chats : [];
        const sources = Array.isArray(grp.sources) ? grp.sources.filter(Boolean) : [];
        const title = kws.length
          ? kws.slice(0, 5).join(" \u00b7 ")
          : (chats[0] && chats[0].title ? chats[0].title : "Cross-Platform Comparison");
        const matchPct = Math.round((Number(grp.avg_similarity) || 0) * 100);
        const badgeText = (sources.length ? sources.join(" + ") : (String(grp.source_count || chats.length) + " sources")) + " \u00b7 " + matchPct + "% match";

        const chatRows = chats.map((ch) => {
          const chTitle = ch.title || ch.id || "Untitled Chat";
          const chStarted = ch.started ? String(ch.started).slice(0, 10) : "";
          const chUrl = safeUrl(ch.url);
          return (
            '<div class="council-chat-row">' +
              '<div class="council-chat-meta">' +
                (ch.source ? '<span class="pill pill-cyan">' + esc(ch.source) + "</span>" : "") +
                '<span class="item-title">' + esc(chTitle) + "</span>" +
                (chStarted ? '<span class="dim mono">' + esc(chStarted) + "</span>" : "") +
              "</div>" +
              '<div class="council-chat-actions">' +
                (ch.id ? '<button type="button" class="btn btn-xs btn-accent" data-continue-chat="' + esc(ch.id) + '">Continue</button>' : "") +
                (chUrl ? '<a class="btn btn-xs" href="' + esc(chUrl) + '" target="_blank" rel="noopener noreferrer">Open &#8599;</a>' : "") +
              "</div>" +
            "</div>"
          );
        }).join("");

        const cidsCsv = (grp.chat_ids || chats.map((c) => c.id)).filter(Boolean).join(",");
        return (
          '<div class="council-group">' +
            '<div class="item-top">' +
              '<span class="item-title">' + esc(title) + "</span>" +
              '<div class="row" style="gap: 6px;">' +
                '<span class="pill pill-info">' + esc(badgeText) + "</span>" +
                (cidsCsv ? '<button type="button" class="btn btn-xs btn-accent" data-compare-council="' + esc(cidsCsv) + '">Compare Answers</button>' : "") +
              "</div>" +
            "</div>" +
            '<div class="council-chat-list">' + chatRows + "</div>" +
            '<div class="council-diff-slot"></div>' +
          "</div>"
        );
      }).join("") + "</div>";

      bodyEl.innerHTML = criticHtml + groupsHtml;
    },

    async load() {
      const btn = document.getElementById("btn-diagnostics-refresh");
      const inp = document.getElementById("council-input");
      const q = (inp ? inp.value : "").trim();
      const councilPath = "/api/council" + (q ? ("?q=" + encodeURIComponent(q)) : "");

      showError("diagnostics-error", "");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Running Diagnostics...";
      }

      try {
        const results = await Promise.allSettled([
          apiGet("/api/doctor", { timeoutMs: 45000 }),
          apiGet("/api/seismograph", { timeoutMs: 45000 }),
          apiGet(councilPath, { timeoutMs: 45000 })
        ]);

        const errors = [];
        const labels = ["/api/doctor", "/api/seismograph", "/api/council"];
        const bodyIds = ["doctor-body", "seismograph-body", "council-body"];
        const badgeIds = ["doctor-badge", "seismograph-badge", "council-badge"];
        const renderers = [
          (d) => this.renderDoctor(d),
          (d) => this.renderSeismograph(d),
          (d) => this.renderCouncil(d)
        ];

        results.forEach((res, idx) => {
          if (res.status === "fulfilled") {
            renderers[idx](res.value || {});
          } else {
            const msg = res.reason && res.reason.message ? res.reason.message : String(res.reason);
            errors.push(labels[idx] + ": " + msg);
            const bEl = document.getElementById(bodyIds[idx]);
            if (bEl) bEl.innerHTML = '<div class="empty-state text-err">Failed to load ' + esc(labels[idx]) + ": " + esc(msg) + "</div>";
            const pill = document.getElementById(badgeIds[idx]);
            if (pill) {
              pill.textContent = "Error";
              pill.className = "pill pill-err";
            }
          }
        });

        if (errors.length) {
          showError("diagnostics-error", errors.join(" | "));
        }
        this.loaded = true;
      } catch (err) {
        showError("diagnostics-error", "Diagnostics error: " + (err && err.message ? err.message : String(err)));
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Run Diagnostics & Refresh";
        }
      }
    }
  };
  window.CC_DIAG = DIAG;

  onTab("diagnostics", () => {
    if (!DIAG.loaded) DIAG.load();
  });

  function bindDiagnosticsEvents() {
    const councilInput = document.getElementById("council-input");
    if (councilInput) {
      councilInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          DIAG.load();
        }
      });
    }

    const refreshBtn = document.getElementById("btn-diagnostics-refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", () => DIAG.load());

    const doctorFixBtn = document.getElementById("btn-doctor-autofix");
    if (doctorFixBtn) doctorFixBtn.addEventListener("click", () => DIAG.runDoctorAutoFix());

    const panel = document.getElementById("tab-diagnostics");
    if (panel) {
      panel.addEventListener("click", (e) => {
        const contBtn = e.target.closest("[data-continue-chat]");
        if (contBtn) {
          openContinue(contBtn.getAttribute("data-continue-chat"));
          return;
        }
        const cmpBtn = e.target.closest("[data-compare-council]");
        if (cmpBtn) {
          const grpEl = cmpBtn.closest(".council-group");
          const slot = grpEl ? grpEl.querySelector(".council-diff-slot") : null;
          const cids = cmpBtn.getAttribute("data-compare-council") || "";
          if (slot && cids) {
            cmpBtn.disabled = true;
            cmpBtn.textContent = "Comparing...";
            apiGet("/api/council/compare?chat_ids=" + encodeURIComponent(cids)).then((diff) => {
              const safeDiff = (diff && typeof diff === "object") ? diff : {};
              const ansPct = Math.round((Number(safeDiff.answer_similarity || 0)) * 100);
              const cons = Array.isArray(safeDiff.consensus) ? safeDiff.consensus.filter(Boolean).slice(0, 6) : [];
              const divs = Array.isArray(safeDiff.divergences) ? safeDiff.divergences.filter(Boolean).slice(0, 4) : [];
              const stances = Array.isArray(safeDiff.stance_summaries) ? safeDiff.stance_summaries.filter(Boolean) : [];
              let htmlDiff = '<div class="council-diff-box">';
              htmlDiff += '<div class="row-between" style="margin-bottom:6px;"><strong>Answer Comparison</strong><span class="pill pill-info">Answer similarity: ' + esc(ansPct) + "%</span></div>";
              if (cons.length) {
                htmlDiff += '<div style="margin-bottom:6px;"><span class="dim">Agreed concepts:</span> ' + cons.map((c) => {
                  const lbl = (c && typeof c === "object") ? (c.entity || c.label || "") : c;
                  return '<span class="pill pill-ok">' + esc(lbl) + "</span>";
                }).join(" ") + "</div>";
              }
              if (divs.length) {
                htmlDiff += '<div style="margin-bottom:6px;"><span class="dim">Key divergences:</span><ul class="probe-issues">' + divs.map((d) => {
                  const txt = typeof d === "string"
                    ? d
                    : (d.topic || d.entity || ((d.preferred && d.rejected) ? (d.preferred + " vs " + d.rejected + (d.source ? " (" + d.source + ")" : "")) : JSON.stringify(d)));
                  return "<li>" + esc(txt) + "</li>";
                }).join("") + "</ul></div>";
              }
              if (stances.length) {
                htmlDiff += stances.map((st) => (
                  '<div style="margin-top:6px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.06);"><span class="pill pill-cyan">' + esc(st.source || "AI") + '</span> <span class="text-secondary">' + esc(st.stance_summary || "") + "</span></div>"
                )).join("");
              }
              if (!cons.length && !divs.length && !stances.length) {
                htmlDiff += '<div class="dim">No detailed consensus or divergence items returned.</div>';
              }
              htmlDiff += "</div>";
              slot.innerHTML = htmlDiff;
            }).catch((err) => {
              slot.innerHTML = '<div class="council-diff-box text-err">Compare failed: ' + esc(err.message || err) + "</div>";
            }).finally(() => {
              cmpBtn.disabled = false;
              cmpBtn.textContent = "Compare Answers";
            });
          }
        }
      });
    }

    const dClose = document.getElementById("cc-drawer-close");
    const dBd = document.getElementById("cc-drawer-backdrop");
    if (dClose && dBd) {
      dClose.addEventListener("click", () => dBd.classList.remove("open"));
      dBd.addEventListener("click", (e) => { if (e.target === dBd) dBd.classList.remove("open"); });
    }
  }

  /* ---- All-Chats Sidebar Browser ---- */
  function mountAllChatsBrowser() {
    const pickerList = document.getElementById("continue-picker-list");
    if (!pickerList || !pickerList.parentElement) return;
    if (document.getElementById("qp-controls-wrap")) return;

    const aside = pickerList.parentElement;
    pickerList.style.maxHeight = "62vh";
    pickerList.style.overflowY = "auto";
    pickerList.style.paddingRight = "2px";

    const ctrl = document.createElement("div");
    ctrl.id = "qp-controls-wrap";
    ctrl.style.cssText = "display:flex;flex-direction:column;gap:7px;margin-bottom:10px;";
    ctrl.innerHTML = `
      <div style="display:flex;gap:4px;background:var(--bg-canvas);padding:3px;border-radius:6px;border:1px solid var(--border-subtle);">
        <button id="qp-mode-all" type="button" class="btn btn-sm btn-primary" style="flex:1;padding:4px 6px;font-size:11.5px;">All Chats</button>
        <button id="qp-mode-loops" type="button" class="btn btn-sm btn-ghost" style="flex:1;padding:4px 6px;font-size:11.5px;">Open Loops</button>
      </div>
      <input id="qp-all-search" class="input-box" type="search" placeholder="Search all chats by title or topic&hellip;" style="width:100%;font-size:12px;padding:6px 8px;" />
      <div style="display:flex;gap:6px;align-items:center;">
        <select id="qp-source-filter" class="input-box" style="flex:1;font-size:11.5px;padding:4px 6px;background:var(--bg-elevated);color:var(--text-primary);">
          <option value="all">All platforms</option>
        </select>
        <span id="qp-total-count" class="text-xs text-muted" style="white-space:nowrap;">&hellip;</span>
      </div>
    `;
    aside.insertBefore(ctrl, pickerList);

    const loadMoreBtn = document.createElement("button");
    loadMoreBtn.id = "qp-load-more";
    loadMoreBtn.type = "button";
    loadMoreBtn.className = "btn btn-sm btn-ghost";
    loadMoreBtn.style.cssText = "width:100%;margin-top:8px;display:none;";
    loadMoreBtn.textContent = "Load more chats (+100)";
    aside.appendChild(loadMoreBtn);

    let mode = "all";
    let offset = 0;
    const LIMIT = 100;
    let total = 0;
    let loadedChats = [];
    let searchTimer = null;
    let browseAbort = null;
    const origRefreshLoops = T1.refreshPicker.bind(T1);

    function renderAllRows() {
      const activeId = T1.currentChatId || "";
      if (!loadedChats.length) {
        pickerList.innerHTML = `<div class="empty-state">No chats match that filter.</div>`;
        loadMoreBtn.style.display = "none";
        return;
      }

      pickerList.innerHTML = loadedChats.map((c) => {
        const ref = c.chat_id || c.title || "";
        const isActive = activeId && c.chat_id && activeId === c.chat_id;
        const dt = (c.updated || "").slice(0, 10);
        return `
          <button
            type="button"
            class="quick-picker-item${isActive ? " active" : ""}"
            data-chat-ref="${esc(ref)}"
            onclick="window.CC_T1.selectPicker(this.dataset.chatRef)"
            title="${esc(c.title || ref)}${c.topic ? " \u00b7 " + esc(c.topic) : ""}"
          >
            <span class="quick-picker-title">${esc(c.title || ref)}</span>
            <span class="row" style="gap:5px;">
              ${c.source ? sourcePill(c.source) : ""}
              <span class="text-xs text-muted">${esc(c.n_msgs || 0)} msgs</span>
              ${dt ? `<span class="text-xs text-muted">&middot; ${esc(dt)}</span>` : ""}
            </span>
          </button>
        `;
      }).join("");

      const rem = Math.max(0, total - loadedChats.length);
      loadMoreBtn.style.display = rem > 0 ? "block" : "none";
      loadMoreBtn.textContent = rem > 0 ? `Load more (+${Math.min(LIMIT, rem)} of ${rem} remaining)` : "";
    }

    async function fetchBrowse(reset) {
      if (mode !== "all") return;
      if (browseAbort) {
        try { browseAbort.abort(); } catch (_) {}
      }
      const ctrl = new AbortController();
      browseAbort = ctrl;
      if (reset) {
        offset = 0;
        loadedChats = [];
      }
      const searchEl = document.getElementById("qp-all-search");
      const q = ((searchEl && searchEl.value) || "").trim();
      const srcEl = document.getElementById("qp-source-filter");
      const src = srcEl ? srcEl.value : "all";
      const countEl = document.getElementById("qp-total-count");
      if (reset && countEl) countEl.textContent = "Loading\u2026";

      try {
        const url = `/api/chats/browse?q=${encodeURIComponent(q)}&source=${encodeURIComponent(src)}&limit=${LIMIT}&offset=${offset}`;
        const data = await apiGet(url, { signal: ctrl.signal });
        if (browseAbort !== ctrl) return;
        total = Number((data && data.total) || 0);
        const batch = (data && Array.isArray(data.chats)) ? data.chats : [];
        loadedChats = reset ? batch : loadedChats.concat(batch);
        offset = loadedChats.length;

        if (srcEl && srcEl.options.length <= 1 && data.sources) {
          const entries = Array.isArray(data.sources)
            ? data.sources.map((it) => [it.source || "unknown", Number(it.count || 0)])
            : Object.entries(data.sources).map(([k, v]) => [k, Number(v || 0)]);
          const allSum = entries.reduce((a, [, v]) => a + v, 0);
          srcEl.options[0].textContent = `All platforms (${allSum.toLocaleString()})`;
          entries.forEach(([k, v]) => {
            const opt = document.createElement("option");
            opt.value = k;
            opt.textContent = `${k} (${v.toLocaleString()})`;
            srcEl.appendChild(opt);
          });
        }

        if (countEl) {
          countEl.textContent = `${loadedChats.length.toLocaleString()} / ${total.toLocaleString()}`;
        }
        renderAllRows();
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (countEl) countEl.textContent = "Error";
        pickerList.innerHTML = `<div class="empty-state">Failed to browse chats: ${esc(err.message || err)}</div>`;
      }
    }

    function setMode(nextMode) {
      mode = nextMode;
      const btnAll = document.getElementById("qp-mode-all");
      const btnLoops = document.getElementById("qp-mode-loops");
      const searchEl = document.getElementById("qp-all-search");
      const srcEl = document.getElementById("qp-source-filter");
      const countEl = document.getElementById("qp-total-count");

      if (mode === "all") {
        btnAll.className = "btn btn-sm btn-primary";
        btnLoops.className = "btn btn-sm btn-ghost";
        if (searchEl) searchEl.style.display = "block";
        if (srcEl && srcEl.parentElement) srcEl.parentElement.style.display = "flex";
        fetchBrowse(true);
      } else {
        btnAll.className = "btn btn-sm btn-ghost";
        btnLoops.className = "btn btn-sm btn-primary";
        if (searchEl) searchEl.style.display = "none";
        if (srcEl && srcEl.parentElement) srcEl.parentElement.style.display = "none";
        loadMoreBtn.style.display = "none";
        if (countEl) countEl.textContent = "Open Loops";
        origRefreshLoops();
      }
    }

    document.getElementById("qp-mode-all").addEventListener("click", () => setMode("all"));
    document.getElementById("qp-mode-loops").addEventListener("click", () => setMode("loops"));
    document.getElementById("qp-all-search").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => fetchBrowse(true), 180);
    });
    document.getElementById("qp-source-filter").addEventListener("change", () => fetchBrowse(true));
    loadMoreBtn.addEventListener("click", () => fetchBrowse(false));

    T1.refreshPicker = function () {
      if (mode === "all") return fetchBrowse(true);
      return origRefreshLoops();
    };
    const origRenderPicker = T1.renderPicker.bind(T1);
    T1.renderPicker = function (items) {
      if (mode === "all") {
        renderAllRows();
        return;
      }
      origRenderPicker(items);
    };

    try {
      const initParams = new URLSearchParams(window.location.search);
      const xrayInit = (initParams.get("xray") || "").trim();
      const sEl = document.getElementById("qp-all-search");
      if (sEl && xrayInit) sEl.value = xrayInit;
    } catch (_) {}
    fetchBrowse(true);
  }

  /* ---- Bootstrap ---- */
  function init() {
    const navSeis = document.getElementById("nav-seismograph-link");
    if (navSeis) navSeis.setAttribute("href", apiUrl("/api/seismograph/html"));

    bindDiagnosticsEvents();
    checkApiHealth();
    mountAllChatsBrowser();
    UNRESOLVED.load();

    const initialHash = (location.hash || "").replace(/^#/, "");
    if (initialHash) {
      switchTab(initialHash);
    } else {
      switchTab("continue");
    }

    try {
      const params = new URLSearchParams(window.location.search);
      const chatParam = params.get("chat");
      if (chatParam) {
        setTimeout(() => openContinue(chatParam), 120);
      }
    } catch (_) {}
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
</script>
</body>
</html>
"""


class VisualDashboardRenderer:
    """Renders the self-contained Chat Context Command Center HTML."""

    def __init__(self, title: str = _DEFAULT_TITLE) -> None:
        self.title = (title or _DEFAULT_TITLE).strip() or _DEFAULT_TITLE

    def render_command_center_html(self, api_base: str = "") -> str:
        """Return a complete dark-mode single-file HTML5 dashboard string."""
        safe_title = html.escape(self.title, quote=True)
        normalized_base = (api_base or "").strip().rstrip("/")
        api_base_json = json.dumps(normalized_base).replace("</", "<\\/")
        return (
            _COMMAND_CENTER_TEMPLATE
            .replace("__PAGE_TITLE__", safe_title)
            .replace("__API_BASE_JSON__", api_base_json)
        )
