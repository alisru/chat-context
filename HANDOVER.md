# HANDOVER — Chat Context
Live: v2.11.9 | Restart seq 139 (ckpt 9617622, PID 57064) | MCP: 69 full / 18 compact
Rule: Seek-first — HANDOVER.md + grep_files/slice; avoid full reads.

## Open
- #521 Doc hygiene
- #522 VTL Re-open + tab-order
- #99 Manual close
- #518 Local node --check

## Anchors
- ctx/mcp_server.py: 1506 _COMPACT_GROUPS, 2170 _safe_int, 2200 _format_tool_result, 6564 _read_app_version, 6873 handle_scoped_jsonrpc
- ctx/server.py: 7302 topics_recluster, 10083 archive-window
- ctx/task_board.py: 122 slugify_board_segment
- ctx/morning_radar.py: 658 compile_window, 770 find_stalled_ideas
- ctx/help_guide.py: 7 HELP_TOPICS, 114 get_help
- ui/tabs.html: 651 restoreHistoryEntry, 741 scheduleAutoSave, 1054 updateLodRing
- extension/chrome_extension/background.js: 13 _sanitizeUrl, 295 onMoved, 518 onMessage

## Change Tail
- [26-12-26] Bugfix/perf pass (seq 139, PID 57064: `chunks_fts` repaired on boot, scribe lock+init cache, radar 2489->225ms, 415/415 OK)
- [26-12-26] FTS5 diag + guards: widened `search_engine.py` + `server.py` guards (seq 138, PID 44896)
- [26-12-26] Wave 4 token diet + #524 shared is_gdrive_stub (seq 137, tools/list->4961, radar 3346->1325, outline 3325->1942, 106/106 OK)
- [26-12-26] #523 Wave 3 token diet (seq 136, PID 47220; tools/list 8309->5534, tests 8/8)
- [26-12-26] #515 tab tools in context_ops (8/8)
- [26-12-26] #516 server.json/README -> 2.11.9
- [26-12-26] #507 filter gdrive_link stubs
- [26-12-26] #508 CHATS_WRITE_LOCK recluster
