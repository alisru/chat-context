"""
Multi-source Chat Importers:
Parses Gemini web exports, ChatGPT copy-pastes, Claude transcripts, JSON exports, and folder files.
"""
import json
import logging
import re
import sqlite3
import urllib.parse
from pathlib import Path

_logger = logging.getLogger(__name__)


MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}(?:,\s*\d{4})?"


def parse_gemini_markdown(text: str, filename: str):
    """
    Parses Gemini web markdown export:
    # Title
    **Exported:** ...
    **Link:** [url](url)
    ## Prompt: ...
    ## Response: ...
    """
    lines = text.splitlines()
    title = filename.replace(".md", "").replace("Gemini-", "").strip()
    url = ""
    for l in lines[:15]:
        if l.startswith("# "):
            title = l[2:].strip()
        m = re.search(r"\*\*Link:\*\*\s*\[.*?\]\((https?://[^\)]+)\)", l)
        if m:
            url = m.group(1)

    sections = re.split(r"(?m)^##\s+(Prompt|Response):\s*", text)
    msgs = []
    if len(sections) > 1:
        for i in range(1, len(sections), 2):
            role_type = sections[i].lower()
            content = sections[i + 1].strip()
            role = "user" if role_type == "prompt" else "assistant"
            # Strip thought/thinking headers
            content = re.sub(r"^>\s*Thinking:.*?\n\n", "", content, flags=re.S).strip()
            if content:
                msgs.append((role, None, content))
    return title, url, msgs


def parse_chatgpt_text(text: str, filename: str):
    """
    Parses standard ChatGPT copy-pastes:
    You said: ...
    ChatGPT said: ...
    """
    title = filename.replace(".txt", "").replace("chatgpt", "ChatGPT").strip()
    sections = re.split(r"(?m)^(You|ChatGPT) said:\s*", text)
    msgs = []
    if len(sections) > 1:
        for i in range(1, len(sections), 2):
            speaker = sections[i]
            content = sections[i + 1].strip()
            role = "user" if speaker == "You" else "assistant"
            if content:
                msgs.append((role, None, content))
    return title, "", msgs


def parse_claude_text(text: str, filename: str):
    """
    Parses Claude web copy-pastes where assistant turns are preceded by date stamps.
    """
    title = filename.replace(".txt", "").replace("claude", "Claude").strip()
    # Find positions of date headers
    pattern = rf"(?m)^({MONTHS})\s*$"
    splits = re.split(pattern, text)
    if len(splits) < 3:
        return title, "", []

    msgs = []
    # Preamble before first date is the first user prompt
    preamble = splits[0].strip()
    # Strip leading menu items
    clean_pre = re.sub(r"^(?:menu-icon|Improve Prompt[^\n]*\n|New chat\n)+", "", preamble).strip()
    if clean_pre:
        msgs.append(("user", None, clean_pre))

    for i in range(1, len(splits), 2):
        ts = splits[i].strip()
        body = splits[i + 1].strip()
        # If there is another date block after this, split trailing user prompt separated by double newlines
        if i + 2 < len(splits):
            paras = [p.strip() for p in re.split(r"\n{2,}", body) if p.strip()]
            if len(paras) >= 2 and len(paras[-1]) < 1200:
                assistant_body = "\n\n".join(paras[:-1])
                if assistant_body:
                    msgs.append(("assistant", ts, assistant_body))
                msgs.append(("user", None, paras[-1]))
                continue
        if body:
            msgs.append(("assistant", ts, body))

    return title, "", msgs


def parse_gemini_copypaste(text: str, filename: str):
    """
    Parses Gemini raw copy-pastes (with 'Conversation with Gemini' and 'Custom Gem')
    """
    title = filename.replace(".txt", "").strip()
    if "Conversation with Gemini" not in text:
        return title, "", []

    parts = text.split("Conversation with Gemini", 1)
    preamble = [l.strip() for l in parts[0].splitlines() if l.strip()]
    if len(preamble) >= 2 and preamble[0].lower() == "gemini":
        title = preamble[1]

    body = parts[1].strip()
    # Split by assistant markers
    marker = r"(?m)^(?:Custom Gem|Gemini|Assistant)\s*$"
    blocks = re.split(marker, body)
    msgs = []
    role = "user"
    for b in blocks:
        b = b.strip()
        if not b or b == "Custom Gem":
            continue
        msgs.append((role, None, b))
        role = "assistant" if role == "user" else "user"

    return title, "", msgs


def _extract_json_message_text(val) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        parts = [_extract_json_message_text(item) for item in val]
        return "\n".join(p for p in parts if p).strip()
    if isinstance(val, dict):
        for key in ("text", "content", "value", "parts"):
            if key in val:
                extracted = _extract_json_message_text(val[key])
                if extracted:
                    return extracted
        return ""
    return str(val).strip()


def parse_json_chat(text: str, filename: str):
    """
    Parses standard JSON chat export:
    [{"role": "user"|"assistant", "text"|"content": "..."}]
    or {"title": "...", "messages": [...]}
    or Takeout format
    """
    if not isinstance(text, str):
        return None, "", []
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, "", []

    title = filename.replace(".json", "")
    url = ""
    msgs = []

    if isinstance(data, dict):
        raw_title = data.get("title")
        if isinstance(raw_title, str) and raw_title.strip():
            title = raw_title.strip()
        raw_url = data.get("url")
        if isinstance(raw_url, str):
            url = raw_url.strip()
        raw_msgs = data.get("messages") if data.get("messages") is not None else data.get("conversation")
        if not isinstance(raw_msgs, list):
            raw_msgs = []
    elif isinstance(data, list):
        raw_msgs = data
    else:
        raw_msgs = []

    for m in raw_msgs:
        if not isinstance(m, dict):
            continue
        raw_role = m.get("role")
        role = str(raw_role).strip() if isinstance(raw_role, str) and raw_role.strip() else ("user" if m.get("author") == "user" else "assistant")
        raw_txt = m.get("text") if m.get("text") is not None else m.get("content")
        txt = _extract_json_message_text(raw_txt)
        ts = m.get("created_at") or m.get("timestamp") or None
        if txt:
            msgs.append((role, ts, txt))

    return title, url, msgs


def parse_chat_file(path: Path):
    """Auto-detect format and parse a file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    name = path.name

    if name.endswith(".json"):
        t, u, m = parse_json_chat(text, name)
        if m:
            return {"source": "json", "title": t, "url": u, "messages": m}

    if name.endswith(".md") and (name.startswith("Gemini-") or ("## Prompt:" in text and "## Response:" in text)):
        t, u, m = parse_gemini_markdown(text, name)
        if m:
            return {"source": "gemini", "title": t, "url": u, "messages": m}

    if "You said:" in text and "ChatGPT said:" in text:
        t, u, m = parse_chatgpt_text(text, name)
        if m:
            return {"source": "chatgpt", "title": t, "url": u, "messages": m}

    if "Conversation with Gemini" in text:
        t, u, m = parse_gemini_copypaste(text, name)
        if m:
            return {"source": "gemini", "title": t, "url": u, "messages": m}

    if re.search(rf"(?m)^{MONTHS}\s*$", text) and ("claude" in name.lower() or "menu-icon" in text):
        t, u, m = parse_claude_text(text, name)
        if m:
            return {"source": "claude", "title": t, "url": u, "messages": m}

    return None


_TAKEOUT_TZ_OFFSETS = {
    "AEST": 10, "AEDT": 11, "ACST": 9.5, "ACDT": 10.5,
    "AWST": 8, "UTC": 0, "GMT": 0,
    "PST": -8, "PDT": -7, "MST": -7, "MDT": -6,
    "CST": -6, "CDT": -5, "EST": -5, "EDT": -4,
}
_TAKEOUT_TS_RE = re.compile(
    r"<br>\s*([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4},\s+\d{1,2}:\d{2}:\d{2}[\s\u202f\xa0]+[AP]M(?:\s+[A-Z]{2,5})?)\s*<br>"
)


def _parse_iso_dt(ts_iso: str):
    """Safely parse ISO-8601 timestamps and normalize naive datetimes to UTC."""
    from datetime import datetime, timezone
    if not ts_iso:
        return None
    s = str(ts_iso).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _turn_sort_key(t):
    dt = _parse_iso_dt(t[0])
    return (dt is None, dt.timestamp() if dt is not None else 0.0, str(t[0] or ""))


def _parse_takeout_ts(raw_ts: str):
    from datetime import datetime, timezone, timedelta
    s = re.sub(r"\s+", " ", raw_ts.replace("\u202f", " ").replace("\xa0", " ")).strip()
    m = re.match(r"^([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4},\s+\d{1,2}:\d{2}:\d{2}\s+[AP]M)(?:\s+([A-Z]{2,5}))?$", s)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%b %d, %Y, %I:%M:%S %p")
    except ValueError:
        return None
    off = _TAKEOUT_TZ_OFFSETS.get(m.group(2) or "UTC", 0)
    return dt.replace(tzinfo=timezone(timedelta(hours=off))).astimezone(timezone.utc).isoformat()


def _split_turns_semantic(unlinked_turns, max_gap_minutes: int = 240, soft_gap_minutes: int = 45):
    """Group chronological turns using embedding cosine similarity + time-gap heuristics.
    Falls back cleanly to time-gap splitting when the embedding backend is unavailable.
    """
    import numpy as np
    from datetime import datetime

    if not unlinked_turns:
        return []

    turn_texts = [
        f"User: {(p or '')[:400]}\nAssistant: {(r or '')[:400]}"
        for _, p, r in unlinked_turns
    ]
    try:
        from .embed import embed_texts
        vecs = embed_texts(turn_texts)
    except Exception:
        # Graceful fallback when fastembed/onnxruntime is not installed
        sessions = []
        cur = [unlinked_turns[0]]
        prev_dt = _parse_iso_dt(unlinked_turns[0][0])
        gap_limit = max(1, int(soft_gap_minutes)) * 60
        for item in unlinked_turns[1:]:
            dt = _parse_iso_dt(item[0])
            gap_secs = (dt - prev_dt).total_seconds() if (dt and prev_dt) else 0
            if gap_secs > gap_limit:
                sessions.append(cur)
                cur = [item]
            else:
                cur.append(item)
            if dt:
                prev_dt = dt
        if cur:
            sessions.append(cur)
        return sessions

    sessions = []
    cur = [unlinked_turns[0]]
    cur_vecs = [vecs[0]]
    prev_dt = _parse_iso_dt(unlinked_turns[0][0])

    for i in range(1, len(unlinked_turns)):
        ts_iso, prompt_txt, resp_txt = unlinked_turns[i]
        dt = _parse_iso_dt(ts_iso)
        gap_secs = (dt - prev_dt).total_seconds() if (dt and prev_dt) else 0

        vec = vecs[i]
        sim_prev = float(np.dot(vec, cur_vecs[-1]))
        window = np.mean(cur_vecs[-5:], axis=0)
        w_norm = float(np.linalg.norm(window))
        sim_cent = float(np.dot(vec, window / w_norm)) if w_norm > 1e-9 else sim_prev

        short_followup = len((prompt_txt or "").strip()) < 28
        should_split = False
        if gap_secs > max_gap_minutes * 60:
            should_split = True
        elif gap_secs > soft_gap_minutes * 60:
            if max(sim_prev, sim_cent) < 0.62 and not short_followup:
                should_split = True
        else:
            if sim_prev < 0.42 and sim_cent < 0.45 and not short_followup:
                should_split = True

        if should_split:
            sessions.append(cur)
            cur = [unlinked_turns[i]]
            cur_vecs = [vec]
        else:
            cur.append(unlinked_turns[i])
            cur_vecs.append(vec)

        if dt:
            prev_dt = dt

    if cur:
        sessions.append(cur)
    return sessions


def parse_gemini_takeout_html(text: str, session_gap_minutes: int = 30, semantic_split: bool = False):
    """
    Parses Google Takeout Gemini Apps MyActivity.html into per-conversation payloads.
    - Entries with a gemini.google.com/.../<id> URL in Details are grouped by convo_id.
    - Older Takeout entries without a URL are sorted chronologically and grouped either
      by semantic topic-shift + time gaps (semantic_split=True) or > session_gap_minutes.
    """
    import hashlib
    from datetime import datetime
    from bs4 import BeautifulSoup

    if not text or not isinstance(text, str):
        return []
    cells = text.split('<div class="outer-cell ')[1:]
    url_chats = {}
    unlinked_turns = []

    for c in cells:
        m_url = re.search(
            r"(https://gemini\.google\.com/(?:app|gem/[^/]+|share|task|tasks|prompt)/([a-zA-Z0-9_-]+))",
            c,
        )
        cell_soup = BeautifulSoup(c, "html.parser")
        body_div = None
        for div in cell_soup.select("div.content-cell"):
            classes = div.get("class") or []
            if "mdl-typography--text-right" not in classes:
                body_div = div
                break
        if body_div is None:
            continue
        body_html = body_div.decode_contents()
        m_ts = _TAKEOUT_TS_RE.search(body_html)
        if not m_ts:
            continue

        prompt_html = body_html[:m_ts.start()]
        resp_html = body_html[m_ts.end():]

        prompt_txt = BeautifulSoup(prompt_html, "html.parser").get_text("\n")
        prompt_txt = re.sub(r"^Prompted[\s\xa0]+", "", prompt_txt).strip()
        ts_iso = _parse_takeout_ts(m_ts.group(1))
        resp_txt = BeautifulSoup(resp_html, "html.parser").get_text("\n").strip()

        if not prompt_txt and not resp_txt:
            continue

        if m_url:
            url, convo_id = m_url.group(1), m_url.group(2)
            entry = url_chats.setdefault(convo_id, {"url": url, "turns": []})
            entry["turns"].append((ts_iso or "", prompt_txt, resp_txt))
        else:
            unlinked_turns.append((ts_iso or "", prompt_txt, resp_txt))

    payloads = []
    for convo_id, entry in url_chats.items():
        turns = sorted(entry["turns"], key=_turn_sort_key)
        messages = []
        first_prompt = ""
        for ts_iso, prompt_txt, resp_txt in turns:
            if prompt_txt:
                if not first_prompt:
                    first_prompt = prompt_txt
                messages.append({"role": "user", "text": prompt_txt, "ts": ts_iso or None})
            if resp_txt:
                messages.append({"role": "assistant", "text": resp_txt, "ts": ts_iso or None})
        if not messages:
            continue
        title = first_prompt.splitlines()[0][:90] if first_prompt else f"Gemini {convo_id}"
        payloads.append({
            "source": "gemini",
            "title": title,
            "url": entry["url"],
            "messages": messages,
        })

    if unlinked_turns:
        unlinked_turns.sort(key=_turn_sort_key)
        if semantic_split:
            sessions = _split_turns_semantic(unlinked_turns)
        else:
            gap_secs = session_gap_minutes * 60
            sessions = []
            cur = []
            prev_dt = None
            for ts_iso, prompt_txt, resp_txt in unlinked_turns:
                dt = _parse_iso_dt(ts_iso)
                if cur and dt and prev_dt and (dt - prev_dt).total_seconds() > gap_secs:
                    sessions.append(cur)
                    cur = []
                cur.append((ts_iso, prompt_txt, resp_txt))
                if dt:
                    prev_dt = dt
            if cur:
                sessions.append(cur)

        for sess in sessions:
            messages = []
            first_prompt = ""
            for ts_iso, prompt_txt, resp_txt in sess:
                if prompt_txt:
                    if not first_prompt:
                        first_prompt = prompt_txt
                    messages.append({"role": "user", "text": prompt_txt, "ts": ts_iso or None})
                if resp_txt:
                    messages.append({"role": "assistant", "text": resp_txt, "ts": ts_iso or None})
            if not messages:
                continue
            first_ts = sess[0][0] or ""
            seed = f"{first_ts}|{first_prompt[:120]}"
            sid = "gemini-takeout-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]
            title = first_prompt.splitlines()[0][:90] if first_prompt else f"Gemini Takeout {first_ts[:10]}"
            payloads.append({
                "id": sid,
                "source": "gemini",
                "title": title,
                "url": "",
                "messages": messages,
            })

    return payloads


def import_takeout_html(path: Path, con=None, semantic_split: bool = True, replace_unlinked: bool = False):
    """Parse and ingest a Google Takeout Gemini MyActivity.html file into chat_context."""
    from .db import connect
    from .embed import delete_chat_chunks
    from .ingest import ingest_payload

    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": str(exc), "chats_found": 0, "imported": 0, "censored": 0, "failed": 0}
    payloads = parse_gemini_takeout_html(text, semantic_split=semantic_split)
    if replace_unlinked:
        if not payloads or not all(isinstance(p, dict) and p.get("id") and p.get("messages") for p in payloads):
            return {
                "ok": False,
                "error": "Refusing replace_unlinked: parsed Takeout payload is empty or invalid",
                "chats_found": len(payloads),
                "imported": 0,
                "censored": 0,
                "failed": 0,
            }
    own_con = con is None
    if own_con:
        con = connect()
    imported, censored, failed = 0, 0, 0
    try:
        if replace_unlinked:
            old_ids = [r[0] for r in con.execute("SELECT id FROM chats WHERE id LIKE 'gemini-takeout-%'").fetchall()]
            for old_cid in old_ids:
                delete_chat_chunks(con, old_cid)
            con.execute("DELETE FROM messages WHERE chat_id LIKE 'gemini-takeout-%'")
            con.execute("DELETE FROM chats WHERE id LIKE 'gemini-takeout-%'")
        for p in payloads:
            ok, info = ingest_payload(con, p)
            if ok and str(info).startswith("censored-"):
                censored += 1
            elif ok:
                imported += 1
            else:
                failed += 1
        con.commit()
    finally:
        if own_con:
            con.close()
    return {"chats_found": len(payloads), "imported": imported, "censored": censored, "failed": failed}


def parse_gemini_takeout_json(data, session_gap_minutes: int = 30, semantic_split: bool = False):
    """
    Parses Google Takeout Gemini Apps MyActivity.json (list of activity dicts) into per-conversation payloads.
    - Entries with a gemini.google.com/.../<id> URL in `details` are grouped by convo_id.
    - Unlinked entries are grouped chronologically by semantic_split or session_gap_minutes.
    """
    import hashlib
    from datetime import datetime
    from bs4 import BeautifulSoup

    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            return []
    if not isinstance(data, list):
        return []

    url_chats = {}
    unlinked_turns = []

    for e in data:
        if not isinstance(e, dict):
            continue
        raw_title = str(e.get("title") or "").strip() if isinstance(e.get("title"), str) else ""
        ts_iso = str(e.get("time") or "").strip() if isinstance(e.get("time"), str) else ""
        dt_utc = _parse_iso_dt(ts_iso)
        if dt_utc is not None:
            ts_iso = dt_utc.isoformat()

        safe_items = e.get("safeHtmlItem") if isinstance(e.get("safeHtmlItem"), list) else []
        resp_html_parts = [
            item.get("html", "")
            for item in safe_items
            if isinstance(item, dict) and isinstance(item.get("html"), str) and item.get("html")
        ]
        resp_txt = ""
        if resp_html_parts:
            resp_txt = BeautifulSoup("\n".join(resp_html_parts), "html.parser").get_text("\n").strip()

        prompt_txt = re.sub(r"^Prompted[\s\xa0]+", "", raw_title).strip()
        # Skip pure feedback/UI metadata entries with no response body
        if not raw_title.startswith("Prompted") and not resp_txt:
            continue
        if not prompt_txt and not resp_txt:
            continue

        url = ""
        convo_id = ""
        details = e.get("details") if isinstance(e.get("details"), list) else []
        for d in details:
            if not isinstance(d, dict):
                continue
            raw_cand = d.get("url") if isinstance(d.get("url"), str) else (d.get("name") if isinstance(d.get("name"), str) else "")
            cand = raw_cand or ""
            m_url = re.search(
                r"(https://gemini\.google\.com/(?:app|gem/[^/]+|share|task|tasks|prompt)/([a-zA-Z0-9_-]+))",
                cand,
            )
            if m_url:
                url, convo_id = m_url.group(1), m_url.group(2)
                break

        if convo_id:
            entry = url_chats.setdefault(convo_id, {"url": url, "turns": []})
            entry["turns"].append((ts_iso, prompt_txt, resp_txt))
        else:
            unlinked_turns.append((ts_iso, prompt_txt, resp_txt))

    payloads = []
    for convo_id, entry in url_chats.items():
        turns = sorted(entry["turns"], key=_turn_sort_key)
        messages = []
        first_prompt = ""
        for ts_iso, prompt_txt, resp_txt in turns:
            if prompt_txt:
                if not first_prompt:
                    first_prompt = prompt_txt
                messages.append({"role": "user", "text": prompt_txt, "ts": ts_iso or None})
            if resp_txt:
                messages.append({"role": "assistant", "text": resp_txt, "ts": ts_iso or None})
        if not messages:
            continue
        title = first_prompt.splitlines()[0][:90] if first_prompt else f"Gemini {convo_id}"
        payloads.append({
            "source": "gemini",
            "title": title,
            "url": entry["url"],
            "messages": messages,
        })

    if unlinked_turns:
        unlinked_turns.sort(key=_turn_sort_key)
        if semantic_split:
            sessions = _split_turns_semantic(unlinked_turns)
        else:
            gap_secs = session_gap_minutes * 60
            sessions = []
            cur = []
            prev_dt = None
            for ts_iso, prompt_txt, resp_txt in unlinked_turns:
                dt = _parse_iso_dt(ts_iso)
                if cur and dt and prev_dt and (dt - prev_dt).total_seconds() > gap_secs:
                    sessions.append(cur)
                    cur = []
                cur.append((ts_iso, prompt_txt, resp_txt))
                if dt:
                    prev_dt = dt
            if cur:
                sessions.append(cur)

        for sess in sessions:
            messages = []
            first_prompt = ""
            for ts_iso, prompt_txt, resp_txt in sess:
                if prompt_txt:
                    if not first_prompt:
                        first_prompt = prompt_txt
                    messages.append({"role": "user", "text": prompt_txt, "ts": ts_iso or None})
                if resp_txt:
                    messages.append({"role": "assistant", "text": resp_txt, "ts": ts_iso or None})
            if not messages:
                continue
            first_ts = sess[0][0] or ""
            seed = f"{first_ts}|{first_prompt[:120]}"
            sid = "gemini-takeout-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]
            title = first_prompt.splitlines()[0][:90] if first_prompt else f"Gemini Takeout {first_ts[:10]}"
            payloads.append({
                "id": sid,
                "source": "gemini",
                "title": title,
                "url": "",
                "messages": messages,
            })

    return payloads


def import_takeout_json(raw_json_or_path, con=None, semantic_split: bool = False):
    """Parse and ingest a Google Takeout Gemini MyActivity.json (path or raw bytes/str) into chat_context."""
    from .db import connect
    from .ingest import ingest_payload

    is_path = isinstance(raw_json_or_path, Path)
    if not is_path and isinstance(raw_json_or_path, str) and len(raw_json_or_path) < 300 and not raw_json_or_path.lstrip().startswith(("[", "{")):
        try:
            is_path = Path(raw_json_or_path).exists()
        except OSError:
            is_path = False
    if is_path:
        try:
            raw = Path(raw_json_or_path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return {"ok": False, "error": str(exc), "chats_found": 0, "imported": 0, "censored": 0, "failed": 0}
    else:
        raw = raw_json_or_path

    payloads = parse_gemini_takeout_json(raw, semantic_split=semantic_split)
    own_con = con is None
    if own_con:
        con = connect()
    imported, censored, failed = 0, 0, 0
    try:
        for p in payloads:
            ok, info = ingest_payload(con, p)
            if ok and str(info).startswith("censored-"):
                censored += 1
            elif ok:
                imported += 1
            else:
                failed += 1
        con.commit()
    finally:
        if own_con:
            con.close()
    return {"chats_found": len(payloads), "imported": imported, "censored": censored, "failed": failed}


def import_canvases_folder(con, folder_path, workspace: str = "default") -> dict:
    """Import standalone .md/.txt/.html canvas files from a folder into the canvases table & knowledge graph."""
    import datetime as _dt
    import hashlib as _hl
    import json as _js
    from .db import make_canvas_db_content
    from .graph import index_chat_graph
    from .ingest import redact_secrets, resolve_canvas_title
    from .storage_codec import decompress_text

    root = Path(folder_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        return {"ok": False, "error": f"Folder not found: {root}", "imported": 0, "skipped": 0, "failed": 0}

    ws = (workspace or "default").strip() or "default"
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fallback_chat_id = f"local-canvases-{ws}"

    def _ensure_parent_chat(cid: str, chat_title: str = "", chat_url: str = ""):
        exists = con.execute("SELECT 1 FROM chats WHERE id=?", (cid,)).fetchone()
        if not exists:
            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, n_msgs, src_mtime, url, workspace) VALUES(?,?,?,?,?,?,?,?,?)",
                (cid, "local-canvas", chat_title or f"Imported Canvases ({ws})", now_iso, now_iso, 0, 0.0, chat_url or "", ws),
            )

    import os as _os

    imported = skipped = failed = 0
    imported_by_chat = {}
    allowed_exts = {".md", ".txt", ".html", ".htm"}
    skip_dirs = {
        ".git", ".venv", "venv", "node_modules", "__pycache__",
        "dev_archive", "dist", "build", "canvases - copy",
        "_recovered_brain_files", "_ai files and chat logs",
    }
    in_chat_context_root = root.name.lower() == "chat_context" or any(p.name.lower() == "chat_context" for p in root.parents)

    candidate_files: list[Path] = []
    for dirpath, dirnames, filenames in _os.walk(root):
        dp = Path(dirpath)
        pruned = []
        for d in sorted(dirnames):
            dl = d.lower()
            if dl in skip_dirs or dl.startswith("."):
                continue
            if dl == "chat_context" and not in_chat_context_root:
                continue
            pruned.append(d)
        dirnames[:] = pruned
        for fn in sorted(filenames):
            if fn.startswith(".") or fn.endswith(".meta.json"):
                continue
            fp = dp / fn
            if fp.suffix.lower() in allowed_exts:
                candidate_files.append(fp)

    existing_paths: set[str] = set()
    try:
        for (fp_ex,) in con.execute("SELECT file_path FROM canvases WHERE file_path IS NOT NULL AND file_path != ''").fetchall():
            if fp_ex:
                existing_paths.add(str(fp_ex).lower())
    except sqlite3.Error:
        existing_paths = set()

    for f in candidate_files:
        if not f.is_file():
            continue
        try:
            if not f.resolve().is_relative_to(root):
                skipped += 1
                continue
            # Skip files already indexed under any chat_id (prevents re-scanning real chat canvases as local files)
            if str(f).lower() in existing_paths:
                skipped += 1
                continue
            raw = f.read_text(encoding="utf-8", errors="replace").strip()
            content = redact_secrets(raw)
            if not content or len(content) < 30:
                skipped += 1
                continue

            meta = {}
            per_file_meta = f.with_name(f"{f.name}.meta.json")
            meta_file = per_file_meta if per_file_meta.exists() else f.with_suffix(".meta.json")
            if meta_file.exists():
                try:
                    parsed_meta = _js.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
                    meta = parsed_meta if isinstance(parsed_meta, dict) else {}
                except (OSError, _js.JSONDecodeError, ValueError) as exc:
                    _logger.warning("Failed to parse canvas metadata %s: %s", meta_file, exc)
                    meta = {}

            def _meta_str(key: str, default: str = "") -> str:
                val = meta.get(key)
                return val.strip() if isinstance(val, str) and val.strip() else default

            title = resolve_canvas_title(_meta_str("title", f.stem), content)
            default_type = "html" if f.suffix.lower() in {".html", ".htm"} else "markdown"
            c_type = _meta_str("type", default_type)
            chat_id = _meta_str("chat_id", fallback_chat_id)
            _ensure_parent_chat(chat_id, _meta_str("chat_title"), _meta_str("chat_url"))

            c_id = _meta_str("id") or (
                f"{chat_id}-" + _hl.sha1(f.relative_to(root).as_posix().lower().encode()).hexdigest()[:8]
            )

            db_content = make_canvas_db_content(str(f), content)
            existing = con.execute("SELECT title, content, file_path FROM canvases WHERE id=?", (c_id,)).fetchone()
            if existing is not None:
                ex_title, ex_content, ex_fp = existing[0], existing[1], existing[2]
                if ex_title == title and ex_fp == str(f) and decompress_text(ex_content) == db_content:
                    skipped += 1
                    continue
            else:
                # Deduplicate identical content imported from a different path/folder under the same title.
                content_digest = _hl.sha1(content.encode("utf-8", errors="replace")).hexdigest()
                same_title_rows = con.execute(
                    "SELECT id, content, file_path FROM canvases WHERE lower(COALESCE(title, '')) = lower(?) AND COALESCE(workspace, 'default') = ?",
                    (title, ws),
                ).fetchall()
                is_dup = False
                from .db import resolve_canvas_content
                for _sid, _sc, _sfp in same_title_rows:
                    _existing_text = resolve_canvas_content(_sfp, _sc).strip()
                    if _existing_text == content or _hl.sha1(_existing_text.encode("utf-8", errors="replace")).hexdigest() == content_digest:
                        is_dup = True
                        break
                if is_dup:
                    skipped += 1
                    continue

            con.execute(
                """INSERT INTO canvases(id, chat_id, title, content, type, file_path, workspace, updated)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET chat_id=excluded.chat_id, title=excluded.title,
                   content=excluded.content, type=excluded.type, file_path=excluded.file_path,
                   workspace=excluded.workspace, updated=excluded.updated""",
                (c_id, chat_id, title, db_content, c_type, str(f), ws, now_iso),
            )
            imported += 1
            existing_paths.add(str(f).lower())
            imported_by_chat.setdefault(chat_id, []).append(
                {"id": c_id, "title": title, "content": content, "created_at": now_iso}
            )
        except (OSError, sqlite3.Error, ValueError, TypeError) as e:
            _logger.warning("Failed to import canvas %s: %s", f.name, e)
            failed += 1

    con.commit()
    for cid, cvs in imported_by_chat.items():
        try:
            index_chat_graph(con, cid, [], cvs)
        except (sqlite3.Error, ValueError, TypeError, RuntimeError) as exc:
            _logger.warning("Failed to index chat graph for %s: %s", cid, exc)

    return {"ok": True, "folder": str(root), "workspace": ws, "imported": imported, "skipped": skipped, "failed": failed}


def import_claude_export_zip(zip_path, con=None, workspace: str = "default") -> dict:
    """Import Claude data export ZIP (conversations.json + tool_use artifacts/create_file canvases)."""
    import zipfile
    from .db import connect
    from .ingest import ingest_payload

    zp = Path(zip_path).expanduser().resolve()
    try:
        with zipfile.ZipFile(zp) as z:
            info_entry = z.getinfo("conversations.json")
            if (info_entry.external_attr >> 16) & 0o170000 == 0o120000:
                return {"ok": False, "error": "Refusing symlink entry conversations.json in ZIP", "conversations": 0, "imported": 0, "canvases_found": 0, "failed": 0}
            raw_bytes = _read_zip_member_capped(z, "conversations.json")
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": str(exc), "conversations": 0, "imported": 0, "canvases_found": 0, "failed": 0}
    if not isinstance(data, list):
        return {"ok": False, "error": "conversations.json is not a list", "conversations": 0, "imported": 0, "canvases_found": 0, "failed": 0}

    own_con = con is None
    if own_con:
        con = connect()
    imported, failed, canvases_found = 0, 0, 0
    try:
        for conv in data:
            if not isinstance(conv, dict):
                continue
            uuid = str(conv.get("uuid") or "").strip()
            if not uuid:
                continue
            title = (conv.get("name") if isinstance(conv.get("name"), str) else "").strip() or "Claude Chat"
            msgs = []
            canvases = []
            raw_chat_msgs = conv.get("chat_messages") if isinstance(conv.get("chat_messages"), list) else []
            for m in raw_chat_msgs:
                if not isinstance(m, dict):
                    continue
                role = "user" if m.get("sender") == "human" else "assistant"
                ts = m.get("created_at") or conv.get("updated_at") or ""
                parts = []
                if isinstance(m.get("text"), str) and m["text"].strip():
                    parts.append(m["text"].strip())
                content_blks = m.get("content") if isinstance(m.get("content"), list) else []
                for blk in content_blks:
                    if not isinstance(blk, dict):
                        continue
                    btype = blk.get("type")
                    if btype == "text" and isinstance(blk.get("text"), str) and blk["text"].strip():
                        if blk["text"].strip() not in parts:
                            parts.append(blk["text"].strip())
                    elif btype == "tool_use":
                        bname = blk.get("name")
                        inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                        if bname == "artifacts":
                            c_title = (inp.get("title") if isinstance(inp.get("title"), str) else "").strip()
                            c_body = (inp.get("content") if isinstance(inp.get("content"), str) else "").strip()
                            if c_title and len(c_body) >= 100:
                                canvases.append({"title": c_title, "type": "markdown", "content": c_body})
                        elif bname == "create_file":
                            raw_p = inp.get("path") if isinstance(inp.get("path"), str) else (inp.get("filename") if isinstance(inp.get("filename"), str) else "")
                            raw_p = raw_p.strip()
                            c_title = Path(raw_p).name if raw_p else ""
                            raw_b = inp.get("file_text") if isinstance(inp.get("file_text"), str) else (inp.get("content") if isinstance(inp.get("content"), str) else "")
                            c_body = raw_b.strip()
                            if c_title and len(c_body) >= 150:
                                canvases.append({"title": c_title, "type": "markdown", "content": c_body})
                txt = "\n\n".join(parts).strip()
                if txt:
                    msgs.append({"role": role, "ts": ts, "text": txt})

            if not msgs and not canvases:
                continue
            canvases_found += len(canvases)
            ok, _ = ingest_payload(con, {
                "id": f"claude-{uuid}",
                "source": "claude",
                "title": title,
                "url": f"https://claude.ai/chat/{uuid}",
                "workspace": (workspace or "default").strip() or "default",
                "created_at": conv.get("created_at") or "",
                "updated_at": conv.get("updated_at") or "",
                "messages": msgs,
                "canvases": canvases,
            })
            if ok:
                imported += 1
            else:
                failed += 1
        con.commit()
    finally:
        if own_con:
            con.close()
    return {"conversations": len(data), "imported": imported, "canvases_found": canvases_found, "failed": failed}


def import_cas_export_json(json_path, con=None) -> dict:
    """Import Canvas/Artifact Sorter (CAS) export JSON mapping chats -> canvas titles."""
    import datetime as _dt
    import hashlib as _hl
    from .db import connect
    from .ingest import redact_secrets

    p = Path(json_path).expanduser().resolve()
    try:
        cas = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": str(exc), "added": 0, "skipped_unknown_chat": 0, "skipped_dup": 0}
    if not isinstance(cas, dict):
        return {"ok": False, "error": "CAS export JSON is not an object", "added": 0, "skipped_unknown_chat": 0, "skipped_dup": 0}
    own_con = con is None
    if own_con:
        con = connect()

    now_iso = _dt.datetime.now(_dt.timezone.utc).isoformat()
    added, skipped_unknown_chat, skipped_dup = 0, 0, 0
    try:
        known_chats = {r[0] for r in con.execute("SELECT id FROM chats")}
        existing_cv = {(r[0], (r[1] or "").strip().lower()) for r in con.execute("SELECT chat_id, title FROM canvases")}
        for k, v in cas.items():
            m = re.match(r"^(?:proj_[^/]+/)?chat_([a-f0-9-]+)_cas_first_seen$", k)
            if not m or not isinstance(v, dict):
                continue
            raw_id = m.group(1)
            cid = f"claude-{raw_id}" if "-" in raw_id else f"gemini-{raw_id}"
            if cid not in known_chats:
                skipped_unknown_chat += 1
                continue
            for raw_title in v.keys():
                t = redact_secrets(re.sub(r"Export$", "", (raw_title or "").strip()).strip())
                if not t or len(t) < 2 or t.lower() in ("unknown", "canvas"):
                    continue
                if (cid, t.lower()) in existing_cv:
                    skipped_dup += 1
                    continue
                cv_id = f"{cid}-cas-{_hl.sha1(t.lower().encode()).hexdigest()[:8]}"
                con.execute(
                    """INSERT OR IGNORE INTO canvases(id, chat_id, title, content, type, file_path, workspace, updated)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (cv_id, cid, t, "", "markdown", "", "default", now_iso),
                )
                existing_cv.add((cid, t.lower()))
                added += 1
        con.commit()
    finally:
        if own_con:
            con.close()
    return {"added": added, "skipped_unknown_chat": skipped_unknown_chat, "skipped_dup": skipped_dup}


def _epoch_to_iso(ts_val) -> str:
    """Convert Unix epoch seconds (int/float) or ISO string to ISO-8601 UTC string."""
    import datetime as _dt
    if ts_val is None or ts_val == "":
        return ""
    if isinstance(ts_val, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(ts_val), tz=_dt.timezone.utc).isoformat()
        except (OSError, ValueError, OverflowError):
            return ""
    return str(ts_val).strip()


def _extract_chatgpt_node_text(msg: dict) -> str:
    """Extract clean text from an OpenAI ChatGPT export message node."""
    content = msg.get("content")
    if not isinstance(content, dict):
        return ""
    ctype = str(content.get("content_type") or "").lower()
    if ctype in ("user_editable_context", "model_editable_context"):
        return ""
    parts = content.get("parts")
    out: list[str] = []
    if isinstance(parts, list):
        for p in parts:
            if isinstance(p, str) and p.strip():
                out.append(p.strip())
            elif isinstance(p, dict):
                t = p.get("text") or p.get("content") or ""
                if isinstance(t, str) and t.strip():
                    out.append(t.strip())
    elif isinstance(content.get("text"), str) and content["text"].strip():
        out.append(content["text"].strip())
    return "\n\n".join(out).strip()


def _walk_chatgpt_mapping(mapping: dict, current_node: str | None = None) -> list[dict]:
    """Walk OpenAI ChatGPT's tree-structured mapping into chronological user/assistant turns."""
    if not isinstance(mapping, dict) or not mapping:
        return []
    ordered_nodes: list[dict] = []
    if current_node and current_node in mapping:
        seen: set[str] = set()
        cur = current_node
        chain: list[dict] = []
        while cur and cur in mapping and cur not in seen:
            seen.add(cur)
            node = mapping[cur]
            if isinstance(node, dict):
                chain.append(node)
                cur = node.get("parent")
            else:
                break
        ordered_nodes = list(reversed(chain))
    else:
        # Fallback: sort all nodes with messages by create_time
        with_msg = []
        for idx_i, node in enumerate(mapping.values()):
            if isinstance(node, dict) and isinstance(node.get("message"), dict):
                ct = node["message"].get("create_time")
                with_msg.append((float(ct) if isinstance(ct, (int, float)) else float(idx_i), idx_i, node))
        with_msg.sort(key=lambda x: (x[0], x[1]))
        ordered_nodes = [n for _, _, n in with_msg]

    msgs: list[dict] = []
    for node in ordered_nodes:
        m = node.get("message")
        if not isinstance(m, dict):
            continue
        author = m.get("author") if isinstance(m.get("author"), dict) else {}
        raw_role = str(author.get("role") or "").lower()
        if raw_role == "user":
            role = "user"
        elif raw_role == "assistant":
            role = "assistant"
        else:
            continue
        txt = _extract_chatgpt_node_text(m)
        if not txt:
            continue
        msgs.append({
            "role": role,
            "ts": _epoch_to_iso(m.get("create_time")),
            "text": txt,
        })
    return msgs


def import_chatgpt_export(path_or_data, con=None, workspace: str = "default") -> dict:
    """Import official ChatGPT data export (.zip containing conversations.json, or conversations.json directly)."""
    import zipfile
    from .db import connect
    from .ingest import ingest_payload

    data = None
    if isinstance(path_or_data, list):
        data = path_or_data
    else:
        p = Path(path_or_data).expanduser().resolve()
        try:
            if p.suffix.lower() == ".zip":
                with zipfile.ZipFile(p) as z:
                    cand = next(
                        (n for n in z.namelist() if Path(n).name.lower() == "conversations.json" and not n.startswith("__MACOSX")),
                        None,
                    )
                    if not cand:
                        return {"ok": False, "error": "No conversations.json found inside ZIP", "conversations": 0, "imported": 0, "failed": 0}
                    data = json.loads(_read_zip_member_capped(z, cand).decode("utf-8", errors="replace"))
            else:
                data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError, zipfile.BadZipFile, KeyError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc), "conversations": 0, "imported": 0, "failed": 0}

    if not isinstance(data, list):
        return {"ok": False, "error": "ChatGPT export JSON is not a list", "conversations": 0, "imported": 0, "failed": 0}

    own_con = con is None
    if own_con:
        con = connect()
    imported, failed = 0, 0
    try:
        for conv in data:
            if not isinstance(conv, dict):
                continue
            mapping = conv.get("mapping")
            if not isinstance(mapping, dict):
                continue
            msgs = _walk_chatgpt_mapping(mapping, conv.get("current_node"))
            if not msgs:
                continue
            cid_raw = str(conv.get("conversation_id") or conv.get("id") or "").strip()
            if not cid_raw:
                import hashlib as _hl
                seed = f"{conv.get('title', '')}-{conv.get('create_time', '')}-{msgs[0]['text'][:60]}"
                cid_raw = _hl.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:16]
            title = str(conv.get("title") or "").strip() or "ChatGPT Chat"
            ok, _ = ingest_payload(con, {
                "id": f"chatgpt-{cid_raw}",
                "source": "chatgpt",
                "title": title,
                "url": f"https://chatgpt.com/c/{cid_raw}",
                "workspace": workspace or "default",
                "created_at": _epoch_to_iso(conv.get("create_time")),
                "updated_at": _epoch_to_iso(conv.get("update_time") or conv.get("create_time")),
                "messages": msgs,
            })
            if ok:
                imported += 1
            else:
                failed += 1
        con.commit()
    finally:
        if own_con:
            con.close()
    return {"ok": True, "format": "chatgpt_export", "conversations": len(data), "imported": imported, "failed": failed}


def import_claude_export_json(json_path, con=None, workspace: str = "default") -> dict:
    """Import an unzipped Claude conversations.json export."""
    import tempfile
    import zipfile
    p = Path(json_path).expanduser().resolve()
    try:
        raw = p.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": str(exc), "conversations": 0, "imported": 0, "canvases_found": 0, "failed": 0}
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
        tmp_zip = Path(tf.name)
    try:
        with zipfile.ZipFile(tmp_zip, "w") as zf:
            zf.writestr("conversations.json", raw)
        res = import_claude_export_zip(tmp_zip, con=con)
        res["ok"] = res.get("ok", True)
        res["format"] = "claude_export"
        return res
    finally:
        tmp_zip.unlink(missing_ok=True)


def _read_zip_member_capped(zf, member: str, max_bytes: int = 150 * 1024 * 1024) -> bytes:
    """Read a ZIP member incrementally and abort if decompressed size exceeds max_bytes."""
    buf = bytearray()
    with zf.open(member, "r") as src:
        while True:
            chunk = src.read(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError(f"ZIP entry {member!r} exceeds max uncompressed limit ({max_bytes // (1024 * 1024)} MB)")
    return bytes(buf)


def import_takeout_zip(zip_path, con=None, semantic_split: bool = True) -> dict:
    """Import a Google Takeout .zip archive directly by scanning for Gemini MyActivity.html / MyActivity.json."""
    import tempfile
    import zipfile
    from .db import connect

    zp = Path(zip_path).expanduser().resolve()
    own_con = con is None
    if own_con:
        con = connect()
    total_imported, total_skipped = 0, 0
    matched_members: list[str] = []
    try:
        with zipfile.ZipFile(zp) as z:
            names = [n for n in z.namelist() if not n.startswith("__MACOSX") and not n.endswith("/")]
            # Prefer Gemini Apps MyActivity files if present; else any MyActivity.html/json
            gemini_names = [
                n for n in names
                if Path(n).name.lower() in ("myactivity.html", "myactivity.json")
                and any(k in n.lower() for k in ("gemini", "bard"))
            ]
            target_names = gemini_names or [
                n for n in names if Path(n).name.lower() in ("myactivity.html", "myactivity.json")
            ]
            if not target_names:
                return {"ok": False, "error": "No MyActivity.html or MyActivity.json found in Takeout ZIP", "imported": 0, "skipped": 0}
            max_total_bytes = 300 * 1024 * 1024
            total_uncompressed = 0
            with tempfile.TemporaryDirectory(prefix="ctx_takeout_") as td:
                for member in target_names:
                    info = z.getinfo(member)
                    if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                        return {"ok": False, "error": f"Blocked symlink entry in Takeout ZIP: {member}", "imported": 0, "skipped": 0}
                    matched_members.append(member)
                    norm_member = member.replace("\\", "/")
                    safe_base = Path(norm_member).name
                    if not safe_base or safe_base in (".", ".."):
                        continue
                    ext = Path(safe_base).suffix.lower()
                    out_p = Path(td) / safe_base
                    remaining = max(0, max_total_bytes - total_uncompressed)
                    if remaining <= 0:
                        return {"ok": False, "error": "Takeout ZIP exceeds total uncompressed limit (300 MB)", "imported": 0, "skipped": 0}
                    data = _read_zip_member_capped(z, member, max_bytes=min(150 * 1024 * 1024, remaining))
                    total_uncompressed += len(data)
                    out_p.write_bytes(data)
                    if ext == ".html":
                        r = import_takeout_html(out_p, con=con, semantic_split=semantic_split)
                    else:
                        r = import_takeout_json(out_p, con=con, semantic_split=semantic_split)
                    total_imported += int(r.get("imported", 0) or r.get("chats_imported", 0) or 0)
                    total_skipped += int(r.get("skipped", 0) or 0)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return {"ok": False, "error": str(exc), "imported": 0, "skipped": 0}
    finally:
        if own_con:
            con.close()
    return {
        "ok": True,
        "format": "google_takeout",
        "members": matched_members,
        "imported": total_imported,
        "skipped": total_skipped,
    }


def _detect_and_import_single_file(
    file_path: Path,
    con,
    workspace: str = "default",
    semantic_split: bool = True,
) -> dict:
    """Auto-detect export format (Google Takeout, Claude, ChatGPT, CAS, or generic chat) and import."""
    import zipfile
    from .ingest import ingest_file

    p = Path(file_path).expanduser().resolve()
    ext = p.suffix.lower()

    if ext == ".zip":
        try:
            with zipfile.ZipFile(p) as z:
                names = [n for n in z.namelist() if not n.startswith("__MACOSX") and not n.endswith("/")]
                lower_basenames = {Path(n).name.lower(): n for n in names}
                if "myactivity.html" in lower_basenames or "myactivity.json" in lower_basenames:
                    r = import_takeout_zip(p, con=con, semantic_split=semantic_split)
                    return {
                        "file": p.name,
                        "format": "google_takeout",
                        "ok": bool(r.get("ok", True)),
                        "imported": int(r.get("imported", 0)),
                        "canvases": 0,
                        "error": r.get("error", ""),
                    }
                if "conversations.json" in lower_basenames:
                    member = lower_basenames["conversations.json"]
                    c_info = z.getinfo(member)
                    if ((c_info.external_attr >> 16) & 0o170000) == 0o120000:
                        return {"file": p.name, "format": "zip_error", "ok": False, "imported": 0, "canvases": 0, "error": f"Blocked symlink entry: {member}"}
                    sample = json.loads(_read_zip_member_capped(z, member).decode("utf-8", errors="replace"))
                    first = sample[0] if isinstance(sample, list) and sample else {}
                    if isinstance(first, dict) and "mapping" in first:
                        r = import_chatgpt_export(sample, con=con, workspace=workspace)
                        return {
                            "file": p.name,
                            "format": "chatgpt_export",
                            "ok": bool(r.get("ok", True)),
                            "imported": int(r.get("imported", 0)),
                            "canvases": 0,
                            "error": r.get("error", ""),
                        }
                    if isinstance(first, dict) and ("chat_messages" in first or "uuid" in first):
                        # Extract nested conversations.json if not at root
                        if member != "conversations.json":
                            import tempfile
                            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                                tmp_z = Path(tf.name)
                            try:
                                with zipfile.ZipFile(tmp_z, "w") as zout:
                                    zout.writestr("conversations.json", _read_zip_member_capped(z, member))
                                r = import_claude_export_zip(tmp_z, con=con, workspace=workspace)
                            finally:
                                tmp_z.unlink(missing_ok=True)
                        else:
                            r = import_claude_export_zip(p, con=con, workspace=workspace)
                        return {
                            "file": p.name,
                            "format": "claude_export",
                            "ok": bool(r.get("ok", True)),
                            "imported": int(r.get("imported", 0)),
                            "canvases": int(r.get("canvases_found", 0)),
                            "error": r.get("error", ""),
                        }
            return {"file": p.name, "format": "unknown_zip", "ok": False, "imported": 0, "canvases": 0, "error": "Unrecognized ZIP archive structure"}
        except (OSError, ValueError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
            return {"file": p.name, "format": "zip_error", "ok": False, "imported": 0, "canvases": 0, "error": str(exc)}

    if ext == ".json":
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"file": p.name, "format": "json_error", "ok": False, "imported": 0, "canvases": 0, "error": str(exc)}
        if isinstance(data, list) and data and isinstance(data[0], dict):
            first = data[0]
            if "mapping" in first:
                r = import_chatgpt_export(data, con=con, workspace=workspace)
                return {"file": p.name, "format": "chatgpt_export", "ok": bool(r.get("ok", True)), "imported": int(r.get("imported", 0)), "canvases": 0, "error": r.get("error", "")}
            if "chat_messages" in first or ("uuid" in first and "name" in first):
                r = import_claude_export_json(p, con=con, workspace=workspace)
                return {"file": p.name, "format": "claude_export", "ok": bool(r.get("ok", True)), "imported": int(r.get("imported", 0)), "canvases": int(r.get("canvases_found", 0)), "error": r.get("error", "")}
            if "header" in first or "titleUrl" in first or "products" in first:
                r = import_takeout_json(data, con=con, semantic_split=semantic_split)
                return {"file": p.name, "format": "google_takeout", "ok": True, "imported": int(r.get("imported", 0) or r.get("chats_imported", 0) or 0), "canvases": 0, "error": ""}
        if isinstance(data, dict) and any(str(k).endswith("_cas_first_seen") for k in list(data.keys())[:20]):
            r = import_cas_export_json(p, con=con)
            return {"file": p.name, "format": "cas_export", "ok": True, "imported": 0, "canvases": int(r.get("added", 0)), "error": ""}
        # Fallback: generic single-chat JSON
        try:
            ok, status = ingest_file(con, p)
            return {
                "file": p.name,
                "format": "generic_chat",
                "ok": ok is not False,
                "imported": 1 if ok is True else 0,
                "canvases": 0,
                "error": "" if ok is not False else str(status),
            }
        except Exception as exc:
            return {"file": p.name, "format": "generic_chat", "ok": False, "imported": 0, "canvases": 0, "error": str(exc)}

    if ext in (".html", ".htm"):
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(8000)
        except OSError as exc:
            return {"file": p.name, "format": "html_error", "ok": False, "imported": 0, "canvases": 0, "error": str(exc)}
        if any(m in head for m in ("outer-cell", "content-cell", "Gemini Apps", "MyActivity", "mdl-grid")):
            r = import_takeout_html(p, con=con, semantic_split=semantic_split)
            return {"file": p.name, "format": "google_takeout", "ok": True, "imported": int(r.get("imported", 0) or r.get("chats_imported", 0) or 0), "canvases": 0, "error": ""}
        return {"file": p.name, "format": "skipped_html", "ok": False, "imported": 0, "canvases": 0, "error": "Not a Google Takeout HTML file"}

    if ext in (".md", ".txt"):
        try:
            ok, status = ingest_file(con, p)
            return {
                "file": p.name,
                "format": "generic_chat",
                "ok": ok is not False,
                "imported": 1 if ok is True else 0,
                "canvases": 0,
                "error": "" if ok is not False else str(status),
            }
        except Exception as exc:
            return {"file": p.name, "format": "generic_chat", "ok": False, "imported": 0, "canvases": 0, "error": str(exc)}

    return {"file": p.name, "format": "unsupported", "ok": False, "imported": 0, "canvases": 0, "error": f"Unsupported extension {ext}"}


def import_archive_path(
    target_path,
    con=None,
    workspace: str = "default",
    semantic_split: bool = True,
) -> dict:
    """Ingest a single export file OR an entire folder containing any mix of:
    - Google Takeout (.zip, MyActivity.html, MyActivity.json)
    - Claude official exports (.zip, conversations.json)
    - ChatGPT official exports (.zip, conversations.json)
    - CAS export JSONs and single-file chat logs (.json, .md, .txt)
    """
    from .db import connect

    p = Path(target_path).expanduser().resolve()
    if not p.exists():
        return {"ok": False, "error": f"Path not found: {p}", "files_scanned": 0, "imported_chats": 0, "canvases_found": 0}

    supported_exts = {".zip", ".json", ".html", ".htm", ".md", ".txt"}
    if p.is_file():
        files = [p]
    else:
        files = sorted(
            f for f in p.rglob("*")
            if f.is_file()
            and f.suffix.lower() in supported_exts
            and not any(part.startswith(".") or part == "__MACOSX" for part in f.parts)
        )

    own_con = con is None
    if own_con:
        con = connect()

    by_format: dict[str, int] = {}
    details: list[dict] = []
    imported_chats = 0
    canvases_found = 0
    failed = 0
    skipped = 0
    try:
        for fpath in files:
            res = _detect_and_import_single_file(fpath, con=con, workspace=workspace, semantic_split=semantic_split)
            details.append(res)
            fmt = str(res.get("format") or "unknown")
            imp = int(res.get("imported", 0))
            cvs = int(res.get("canvases", 0))
            if res.get("ok"):
                imported_chats += imp
                canvases_found += cvs
                by_format[fmt] = by_format.get(fmt, 0) + max(imp, cvs)
            elif fmt.startswith("skipped") or fmt == "unsupported":
                skipped += 1
            else:
                failed += 1
        con.commit()
    finally:
        if own_con:
            con.close()

    return {
        "ok": True,
        "target": str(p),
        "is_folder": p.is_dir(),
        "files_scanned": len(files),
        "imported_chats": imported_chats,
        "canvases_found": canvases_found,
        "skipped": skipped,
        "failed": failed,
        "by_format": by_format,
        "details": details[:50],
    }
