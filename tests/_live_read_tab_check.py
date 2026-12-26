"""Manual live end-to-end probe for /api/open-tabs/read against the running server and Chrome extension.

Prefixed with '_' so normal `unittest discover -s tests -p test_*.py` ignores it.
Run explicitly via local_dev(mode='run_tests', pattern='_live_read_tab_check.py').
"""
from __future__ import annotations

import json
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8767"
PORT_FILE = Path(__file__).resolve().parent.parent / "data" / "server_port.txt"


def _base_url() -> str:
    try:
        if PORT_FILE.is_file():
            raw = PORT_FILE.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                return f"http://127.0.0.1:{int(raw)}"
    except OSError:
        pass
    return BASE


def _req(method: str, path: str, payload: dict | None = None, timeout: float = 14.0) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(f"{_base_url()}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"ok": False, "error": body[:300]}


class LiveReadTabCheck(unittest.TestCase):
    def test_live_open_tabs_read_end_to_end(self):
        st, tabs_resp = _req("GET", "/api/open-tabs", timeout=5.0)
        print(f"OPEN_TABS status={st} ok={tabs_resp.get('ok')} count={tabs_resp.get('count')} updated_at={tabs_resp.get('updated_at')}")
        self.assertEqual(st, 200)
        tabs = tabs_resp.get("tabs") or []
        self.assertGreater(len(tabs), 0)

        # Prefer safe, public or localhost non-chat tabs first
        candidates = [
            1573153844,  # https://alisru.github.io/chat-context/
            1573153441,  # https://github.com/alisru/chat-context
            1573153203,  # https://www.reddit.com/
            1573153191,  # https://gemini.google.com/usage
            1573153572,  # https://claude.ai/plugins/yours
            1573153717,  # http://127.0.0.1:5173/viewer.html
            1573153239,  # https://www.warrumbungle.nsw.gov.au/Our-Council/Grants-Funding-and-Donations
            1573153173,  # https://askell.io/
        ]
        present = {int(t["tab_id"]): t for t in tabs if t.get("tab_id") is not None}
        ordered = [tid for tid in candidates if tid in present]

        chosen = None
        first_md = None
        for tid in ordered:
            t0 = time.perf_counter()
            code, resp = _req(
                "POST",
                "/api/open-tabs/read",
                {"tab_id": tid, "format": "markdown", "max_chars": 1500, "timeout_s": 8.0},
            )
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            print(
                f"PROBE tid={tid} http={code} dt_ms={dt_ms} ok={resp.get('ok')} "
                f"err={resp.get('error')} detail={ascii(str(resp.get('detail') or '')[:140])} "
                f"hint={ascii(str(resp.get('hint') or '')[:260])} "
                f"title={ascii(str(resp.get('title') or present[tid].get('title') or '')[:55])} "
                f"sel={resp.get('selector')} total={resp.get('total_chars')} ret={resp.get('returned_chars')} "
                f"trunc={resp.get('truncated')} src_trunc={resp.get('source_truncated')} red={resp.get('redacted')}"
            )
            if resp.get("ok") and chosen is None:
                chosen = tid
                first_md = resp
            if resp.get("error") == "read_tab_timeout":
                print(f"HINT={ascii(resp.get('hint'))}")
                break

        self.assertIsNotNone(chosen, f"No candidate tab succeeded; tried={ordered}")
        print("MD_PREVIEW=" + ascii(str(first_md.get("content") or "")[:320]))

        # Test remaining formats + diff on the working tab
        for fmt in ("text", "a11y", "dom"):
            t0 = time.perf_counter()
            code, resp = _req(
                "POST",
                "/api/open-tabs/read",
                {"tab_id": chosen, "format": fmt, "max_chars": 1200, "max_depth": 8, "timeout_s": 8.0},
            )
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            print(
                f"FMT={fmt} http={code} dt_ms={dt_ms} ok={resp.get('ok')} "
                f"total={resp.get('total_chars')} ret={resp.get('returned_chars')} "
                f"trunc={resp.get('truncated')} src_trunc={resp.get('source_truncated')} err={resp.get('error')}"
            )
            print(f"{fmt.upper()}_PREVIEW=" + ascii(str(resp.get("content") or "")[:240]))
            self.assertEqual(code, 200)
            self.assertTrue(resp.get("ok"), resp)

        # Diff baseline + unchanged check (use unique query so cache is cold for baseline)
        title_word = "Theorem"
        t_d1 = time.perf_counter()
        _, d1 = _req("POST", "/api/open-tabs/read", {"tab_id": chosen, "format": "text", "query": title_word, "diff": True, "max_chars": 1200, "timeout_s": 8.0})
        dt_d1 = round((time.perf_counter() - t_d1) * 1000.0, 1)
        t_d2 = time.perf_counter()
        _, d2 = _req("POST", "/api/open-tabs/read", {"tab_id": chosen, "format": "text", "query": title_word, "diff": True, "max_chars": 1200, "timeout_s": 8.0})
        dt_d2 = round((time.perf_counter() - t_d2) * 1000.0, 1)
        print(f"DIFF_1 q={ascii(title_word)} dt_ms={dt_d1} baseline={d1.get('diff_baseline')} unchanged={d1.get('unchanged')} matches={d1.get('query_matches')} ret={d1.get('returned_chars')}")
        print(f"DIFF_2 q={ascii(title_word)} dt_ms={dt_d2} baseline={d2.get('diff_baseline')} unchanged={d2.get('unchanged')} matches={d2.get('query_matches')} ret={d2.get('returned_chars')}")
        self.assertTrue(d1.get("ok") and (d1.get("diff_baseline") or d1.get("unchanged")))
        self.assertTrue(d2.get("ok") and d2.get("unchanged"))
        self.assertEqual(d2.get("returned_chars"), 0)

        # Test url_filter matching too (active public gov page or localhost)
        _, u_res = _req("POST", "/api/open-tabs/read", {"url": "warrumbungle.nsw.gov.au/Our-Council/Grants-Funding-and-Donations", "format": "markdown", "max_chars": 800, "timeout_s": 8.0})
        print(
            f"URL_FILTER ok={u_res.get('ok')} tid={u_res.get('tab_id')} err={u_res.get('error')} "
            f"detail={ascii(str(u_res.get('detail') or '')[:140])} "
            f"hint={ascii(str(u_res.get('hint') or '')[:260])} sel={u_res.get('selector')} "
            f"total={u_res.get('total_chars')} ret={u_res.get('returned_chars')}"
        )
        if u_res.get("ok"):
            print("URL_PREVIEW=" + ascii(str(u_res.get("content") or "")[:240]))


if __name__ == "__main__":
    unittest.main()
