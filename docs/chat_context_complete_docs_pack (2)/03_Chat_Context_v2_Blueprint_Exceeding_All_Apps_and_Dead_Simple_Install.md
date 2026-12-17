# Chat Context v2.0 Blueprint: Exceeding Every App & Dead-Simple Install

**Date:** December 7, 2026  
**Goal:** Beat every competing AI memory and MCP platform on recall precision, zero-loss capture, bi-temporal truth, and multi-client coverage while installing in under 60 seconds with zero terminal commands.

---

## 1. Part A: Dead-Simple Zero-Friction Installation & Distribution

### 1.1 Eliminating Every Desktop Packaging Failure Mode
1. **Per-User Inno Setup Installer (`PrivilegesRequired=lowest`):** Install into `%LOCALAPPDATA%\ChatContext` with zero UAC admin prompts ([Inno Setup](https://jrsoftware.org/inno-setup/documentation/)). Bundle `uv.exe` + pinned Python `3.12` (`uv.lock`) via [python-build-standalone](https://docs.astral.sh/uv/guides/install-python/)—or a PyInstaller `--onedir` / WinPython runtime for offline installs—avoiding `--onefile` 30s unpack delays and Windows Defender heuristic flags ([PyInstaller vs Nuitka](https://www.runcell.dev/blog/pyinstaller-vs-nuitka-benchmark)). Check/bundle `vc_redist.x64.exe` so `onnxruntime` never hits `DLL load failed` ([ONNX Troubleshooting](https://onnxruntime.ai/docs/genai/howto/troubleshoot.html)).
2. **Code Signing Without SmartScreen Friction (Australian/Indie Reality):** Microsoft removed instant SmartScreen bypass for EV certificates in 2024—EV, OV, and Azure Artifact Signing all build reputation identically across releases ([Microsoft Learn](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options)). Because Azure Artifact Signing restricts individual sign-ups to US/Canada, use **[SignPath Foundation](https://signpath.org/)** (free cloud HSM signing for qualifying OSI-licensed OSS) or a standard OV certificate.
3. **System Tray Daemon (`pystray`):** Replace `start_chat_context.bat` with a headless `pystray` tray icon (`Open Dashboard`, `Sync Status`, `Setup MCP Clients`, `Remote Web Tunnel`, `Check Updates`, `Quit`). Run `icon.run()` on the main thread (required for macOS Cocoa) and FastAPI/uvicorn in a daemon thread ([pystray docs](https://pystray.readthedocs.io/en/latest/usage.html)).
4. **Hyper-V Port-Conflict Immunity:** Bind `127.0.0.1` with automatic port fallback, write the active port to `%LOCALAPPDATA%\ChatContext\runtime.json`, and expose `/api/status`.
5. **1-Click Auto-Configuration for All MCP Clients (`chat-context setup-mcp`):** Safely back up and merge `mcpServers` using **absolute paths** (GUI apps ignore shell `PATH`):
   * **Claude Desktop:** `%APPDATA%\Claude\claude_desktop_config.json` + 1-click `.mcpb` bundle ([MCPB spec](https://blog.modelcontextprotocol.io/posts/2025-11-20-adopting-mcpb/)).
   * **Cursor:** `~/.cursor/mcp.json` ([Cursor MCP](https://safeguard.sh/resources/blog/add-mcp-server-cursor-mcp-json)).
   * **Claude Code:** `claude mcp add chat-context -s user -- <abs_python> -m ctx.mcp_server` ([Claude Code MCP](https://code.claude.com/docs/en/mcp-quickstart)).
   * **Gemini CLI:** `~/.gemini/settings.json` with `"trust": true` ([Gemini CLI MCP](https://geminicli.com/docs/tools/mcp-server/)).
   * **Remote Web AI (`claude.ai` / ChatGPT Connectors):** Keep local tools on **stdio** (zero ports, zero tunnels). Provide an opt-in "Remote Web Tunnel" tray toggle launching `cloudflared` or `ngrok` with an auto-generated Bearer token and 1-click clipboard copy.

### 1.2 Cross-Browser Extension & Zero-Extension Local Watchers
1. **Chrome Web Store + Native Messaging Auto-Wake:** Scope `host_permissions` strictly to `https://chatgpt.com/*`, `https://claude.ai/*`, and `https://gemini.google.com/*` (never `<all_urls>`), bundle all selectors inside the extension (MV3 Blue Argon compliance), publish a public HTTPS privacy policy, and register a lightweight Native Messaging host (`HKCU\Software\Google\Chrome\NativeMessagingHosts\com.chatcontext.host`) so opening an AI tab auto-wakes the local daemon without needing `127.0.0.1` in `host_permissions` ([Chrome Native Messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging), [CWS Policies](https://developer.chrome.com/docs/webstore/program-policies/policies)).
2. **Firefox & Safari WebExtension Parity:** Chrome 148+/152+ now supports `browser.*` natively; declare `background.scripts` alongside `service_worker` and add `browser_specific_settings.gecko.data_collection_permissions` (`"required": ["none"]`) for Firefox AMO ([MDN](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Build_a_cross-browser_extension), [Extension.js](https://extension.js.org/docs/features/multi-platform-builds)). Package Safari via Apple's `xcrun safari-web-extension-packager` in Xcode Cloud ([Apple Docs](https://developer.apple.com/documentation/safariservices/packaging-a-web-extension-for-safari)).
3. **Zero-Extension Local Agent Log Watchers:** Automatically tail local transcripts on disk so CLI/IDE users don't even need a browser extension:
   * **Claude Code:** `~/.claude/projects/<encoded-cwd>/<session-id>.jsonl` (watching before its 30-day `cleanupPeriodDays` auto-deletion!).
   * **Cursor (IDE & Agent):** `.../Cursor/User/globalStorage/state.vscdb` (`cursorDiskKV`: `composerData:*`, `bubbleId:*`) + `~/.cursor/projects/<proj>/agent-transcripts/*.jsonl`.
   * **Gemini CLI:** `~/.gemini/tmp/<project_hash>/chats/`.
   * **OpenAI Codex:** `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`.
   * **Claude Desktop:** `%APPDATA%\Claude` (handling Windows MSIX virtualization under `%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Roaming\Claude\`).

---

## 2. Part B: Target Quantitative Benchmarks & 11-Point Differentiation Roadmap

### 2.1 Quantitative Benchmarks to Beat
1. **PrecisionMemBench ([arXiv:2605.11325](https://arxiv.org/abs/2605.11325)):** 89 cases testing precision, topic-drift noise isolation, and mid-session mutability. External leader Hebby scores **65% precision** (28/43) and 53% overall, while Supermemory (18%), Zep (6%), and Mem0 (6%) fail. **Target: >70% precision.**
2. **LoCoMo & LongMemEval:** Multi-session QA, temporal reasoning, and abstention. EverOS runs **0.27s** median latency; Hebby keeps **~5% token overhead**; Memoria hits **80.8% `knowledge-update`** (`400` prompt tokens); Nemori hits **0.794** on LoCoMo (`2,745` tokens). **Target: <= 250 ms median latency, <5% token overhead.**
3. **2WikiMultiHopQA / MuSiQue:** Multi-hop associative recall (`HippoRAG 2` +9.5% F1 over dense). **Target: 2-hop deterministic SQLite entity/file/wikilink traversal without OpenIE LLM cost.**
4. **Anthropic Contextual Retrieval ([Anthropic](https://www.anthropic.com/research/contextual-retrieval)):** **-49%** top-20 failure rate with situating chunk headers (`-67%` with reranking).

### 2.2 Technical Stack & 11 Remaining Gaps to Close
1. **Automated Eval Harness (`tests/eval_bench.py`):** Measure precision, abstention, mid-session mutability, `R@5`, and `nDCG@10` on every release.
2. **4-Layer Progressive Wake-Up (`L0`–`L3`) + Deterministic Turn-1 Hooks:** `SessionStart` / `UserPromptSubmit` / `PreCompact` hooks (<2,000 chars) + optional Turn-1 web prompt header so models never suffer the 40–50% "lazy tool-call" skip rate.
3. **Contextual Headers + RRF (`k=60`) + FlashRank/Jina Cross-Encoder + Optional ColBERT MaxSim:** Prepend `[Chat: {title} | Topic: {topic}]` to every chunk (or use Jina Late Chunking), fuse `chunks_fts` + ONNX vectors via RRF (`k=60`), rerank top-30 with `FlashRank` (`ms-marco-MiniLM-L-12-v2`, 23–34 MB INT8, ~400 ms CPU) or `jina-reranker-v1-tiny-en` (33M, 8k ctx) or `float16` SQLite BLOB MaxSim.
4. **Calibrated Abstention Floor:** Replace `min_score=0` with a calibrated cosine/cross-encoder threshold so topic-drift queries return `[]` instead of poisoning context.
5. **Mid-Session Mutability & Memoria Exponential Decay:** Add intra-chat turn-recency decay (`w = exp(-0.02 * x_norm)`) and retraction flagging (`"never mind"`, `"instead use"`) alongside bi-temporal `entity_key` + `valid_from`/`valid_to` on `memory_notes`.
6. **Secret & PII Redaction:** Strip `<private>` blocks and API key patterns (`sk-...`, `AIza...`, `ghp_...`, `token=...`) at ingest time.
7. **Git-Commit / Codebase Provenance:** Link Antigravity/CLI sessions to repo/branch/commit hashes (optional `ChatContext-Session` git trailer).
8. **Token-Budgeted Extractive Synthesis:** Add `synthesize=True` to `get_context_pack` for tight 600-token answers alongside raw verbatim retrieval.
9. **Latency & Token-Savings Telemetry:** Log p50/p95 MCP latency and token savings in the dashboard.
10. **Vector Scaling (`sqlite-vec` `bit[N]` Binary Quantization) & Safe Multi-Device Sync:** Keep 500k+ chunk archives <10 ms in flat RAM, and add CRDT/JSONL delta sync for `memory_notes` and `censored_chats`.
11. **Zero-LLM Sleep-Time Distillation & Bidirectional Obsidian Sync:** Idle background pass generating per-chat `get_digest` summaries and topic briefs, plus SHA-256 bidirectional Markdown sync and local screenshot/PDF OCR indexing.
