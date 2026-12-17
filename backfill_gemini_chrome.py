import argparse
import asyncio
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import websockets

PORT_FILE = Path(__file__).resolve().parent / "data" / "server_port.txt"


def get_server_url() -> str:
    port = "8767"
    if PORT_FILE.exists():
        txt = PORT_FILE.read_text(encoding="utf-8").strip()
        if txt.isdigit():
            port = txt
    return f"http://127.0.0.1:{port}"


def fetch_recorded_ids(base_url: str) -> set[str]:
    tree = json.loads(urllib.request.urlopen(f"{base_url}/api/tree", timeout=15).read().decode())
    ids = set()
    for c in tree.get("all", []):
        cid = c.get("id") or ""
        if cid:
            ids.add(cid)
        url = c.get("url") or ""
        m = re.search(r"/(?:app|share|task|tasks|prompt|gem/[^/]+)/([a-zA-Z0-9_-]+)", url)
        if m:
            ids.add(f"gemini-{m.group(1)}")
    return ids


def is_censored(base_url: str, chat_id: str, url: str) -> bool:
    q = urllib.parse.urlencode({"chat_id": chat_id, "url": url})
    try:
        res = json.loads(urllib.request.urlopen(f"{base_url}/api/chat/is-censored?{q}", timeout=5).read().decode())
        return bool(res.get("censored"))
    except Exception:
        return False


class CDPClient:
    def __init__(self, ws):
        self.ws = ws
        self._msg_id = 0

    async def call(self, method: str, params: dict = None, session_id: str = None):
        self._msg_id += 1
        mid = self._msg_id
        payload = {"id": mid, "method": method}
        if params:
            payload["params"] = params
        if session_id:
            payload["sessionId"] = session_id
        await self.ws.send(json.dumps(payload))
        while True:
            raw = await self.ws.recv()
            data = json.loads(raw)
            if data.get("id") == mid:
                if "error" in data:
                    raise RuntimeError(f"CDP error in {method}: {data['error']}")
                return data.get("result", {})

    async def eval_js(self, session_id: str, expression: str):
        res = await self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
            session_id=session_id,
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")


EXTRACT_SIDEBAR_JS = r"""
(() => {
    const seen = new Set();
    const items = [];
    // Gemini sidebar uses <a> tags or [data-test-id="conversation"] elements
    const candidates = document.querySelectorAll(
        'a[href*="/app/"], a[href*="/gem/"], [data-test-id="conversation"], .conversation-items-container a, nav a'
    );
    for (const el of candidates) {
        const a = el.tagName === 'A' ? el : el.querySelector('a[href]');
        const href = a ? (a.getAttribute('href') || a.href || '') : '';
        const jslog = el.getAttribute('jslog') || '';
        const title = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        let convoId = '';
        const m = href.match(/\/(?:app|share|task|tasks|prompt|gem\/[^/]+)\/([a-zA-Z0-9_-]+)/);
        if (m) {
            convoId = m[1];
        } else {
            const jm = jslog.match(/["']c_([a-zA-Z0-9_-]+)["']/);
            if (jm) convoId = jm[1];
        }
        if (!convoId || convoId.length < 6) continue;
        if (seen.has(convoId)) continue;
        seen.add(convoId);
        const fullUrl = href.startsWith('http') ? href : ('https://gemini.google.com' + (href.startsWith('/') ? href : '/' + href));
        items.push({ convo_id: convoId, chat_id: 'gemini-' + convoId, title: title.slice(0, 100), url: fullUrl });
    }
    return items;
})()
"""

SCROLL_SIDEBAR_JS = r"""
(() => {
    const scrollers = document.querySelectorAll('infinite-scroller, .conversations-container, [data-test-id="conversations-list"], side-nav-content, mat-sidenav');
    let scrolled = false;
    for (const s of scrollers) {
        if (s.scrollHeight > s.clientHeight + 20) {
            const prev = s.scrollTop;
            s.scrollTop = s.scrollHeight;
            if (s.scrollTop !== prev) scrolled = true;
        }
        // Also check scrollable children
        for (const child of s.querySelectorAll('div')) {
            if (child.scrollHeight > child.clientHeight + 20 && getComputedStyle(child).overflowY !== 'visible') {
                const prev = child.scrollTop;
                child.scrollTop = child.scrollHeight;
                if (child.scrollTop !== prev) scrolled = true;
            }
        }
    }
    return scrolled;
})()
"""


SCROLL_CHAT_TOP_JS = r"""
(() => {
    const msg = document.querySelector('user-query, model-response, message-content');
    let el = msg ? msg.parentElement : null;
    const scrollers = [];
    while (el && el !== document.body) {
        const st = getComputedStyle(el);
        if (el.scrollHeight > el.clientHeight + 20 && (st.overflowY === 'auto' || st.overflowY === 'scroll' || el.tagName.toLowerCase().includes('scroller'))) {
            scrollers.push(el);
        }
        el = el.parentElement;
    }
    document.querySelectorAll('infinite-scroller.chat-history, .chat-history, [data-test-id="chat-history-container"]').forEach(s => {
        if (!scrollers.includes(s)) scrollers.push(s);
    });
    for (const s of scrollers) {
        s.scrollTop = 0;
    }
    window.scrollTo(0, 0);
    const msgs = document.querySelectorAll('user-query, model-response').length;
    const sh = scrollers.length ? Math.max(...scrollers.map(s => s.scrollHeight)) : document.body.scrollHeight;
    return { msgs, sh };
})()
"""


async def scroll_to_chat_start(cdp: CDPClient, session_id: str, max_steps: int = 20):
    prev_msgs, prev_sh = -1, -1
    stable = 0
    for _ in range(max_steps):
        res = await cdp.eval_js(session_id, SCROLL_CHAT_TOP_JS) or {}
        msgs = res.get("msgs", 0)
        sh = res.get("sh", 0)
        if msgs == prev_msgs and sh == prev_sh:
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
        prev_msgs, prev_sh = msgs, sh
        await asyncio.sleep(0.75)
    return prev_msgs


async def run(cdp_port: int, dry_run: bool, scroll_steps: int, delay: float, limit: int):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    base_url = get_server_url()
    recorded_ids = fetch_recorded_ids(base_url)
    print(f"[db] Server: {base_url} | Recorded IDs in DB: {len(recorded_ids)}")

    async with websockets.connect(f"ws://127.0.0.1:{cdp_port}/devtools/browser", max_size=16 * 1024 * 1024) as ws:
        cdp = CDPClient(ws)
        targets = (await cdp.call("Target.getTargets")).get("targetInfos", [])
        gemini_target = next(
            (t for t in targets if t.get("type") == "page" and "gemini.google.com" in (t.get("url") or "")),
            None,
        )
        if not gemini_target:
            print("[error] No open gemini.google.com tab found in Chrome.")
            return

        print(f"[cdp] Attached to: {gemini_target.get('title')} ({gemini_target.get('url')[:80]})")
        session_id = (await cdp.call("Target.attachToTarget", {"targetId": gemini_target["targetId"], "flatten": True}))["sessionId"]

        # Scroll sidebar to load older conversations
        for step in range(scroll_steps):
            moved = await cdp.eval_js(session_id, SCROLL_SIDEBAR_JS)
            if not moved:
                break
            await asyncio.sleep(1.0)

        sidebar_items = await cdp.eval_js(session_id, EXTRACT_SIDEBAR_JS) or []
        print(f"[sidebar] Found {len(sidebar_items)} total Gemini chats in sidebar.")

        missing = []
        for it in sidebar_items:
            if it["chat_id"] in recorded_ids:
                continue
            if is_censored(base_url, it["chat_id"], it["url"]):
                continue
            missing.append(it)

        print(f"[diff] Unrecorded & uncensored chats to sync: {len(missing)}")
        if limit > 0:
            missing = missing[:limit]

        for i, it in enumerate(missing, 1):
            print(f"  {i:3d}. [{it['chat_id']}] {it['title']} -> {it['url']}")

        if dry_run:
            print("\n[dry-run] Re-run without --dry-run to open and sync these chats.")
            return

        synced = 0
        for i, it in enumerate(missing, 1):
            print(f"\n[{i}/{len(missing)}] Opening: {it['title']} ({it['chat_id']})")
            # Navigate cleanly via SPA click if link exists, else Page.navigate
            click_js = f"""
            (() => {{
                const a = document.querySelector('a[href*="{it["convo_id"]}"]');
                if (a) {{ a.click(); return 'clicked'; }}
                return 'missing_link';
            }})()
            """
            nav_mode = await cdp.eval_js(session_id, click_js)
            if nav_mode != "clicked":
                await cdp.call("Page.navigate", {"url": it["url"]}, session_id=session_id)

            # Wait up to 12s for URL + messages to render
            for _ in range(24):
                await asyncio.sleep(0.5)
                ready = await cdp.eval_js(
                    session_id,
                    f"window.location.href.includes('{it['convo_id']}') && document.querySelectorAll('user-query, model-response, message-content').length > 0"
                )
                if ready:
                    break

            await asyncio.sleep(delay)
            total_msgs = await scroll_to_chat_start(cdp, session_id)
            await asyncio.sleep(0.5)

            # Trigger extension's Sync Now button directly
            await cdp.eval_js(
                session_id,
                "(() => { const b = document.getElementById('chat-context-sync-btn'); if (b && !b.disabled) { b.click(); return true; } return false; })()"
            )

            # Wait up to 8s for status to confirm Synced or appear in DB
            ok = False
            st = ""
            for _ in range(16):
                await asyncio.sleep(0.5)
                st = await cdp.eval_js(
                    session_id,
                    "document.getElementById('chat-context-status')?.textContent || ''"
                )
                if st and st.startswith("Synced"):
                    ok = True
                    break
            if ok:
                synced += 1
                print(f"  -> {st} (scrolled msgs={total_msgs})", flush=True)
            else:
                print(f"  -> status: {st or 'unknown'} (msgs={total_msgs}, continuing)", flush=True)

        print(f"\n[done] Completed backfill: {synced}/{len(missing)} synced.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=50207)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--scroll-steps", type=int, default=15)
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    asyncio.run(run(args.port, args.dry_run, args.scroll_steps, args.delay, args.limit))
