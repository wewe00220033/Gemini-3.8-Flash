#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/active_context_watcher.py — يبني «بطاقة السياق الحي» على جهاز المالك (المرحلة 0: محلي فقط).

- لا شبكة ولا مفاتيح في هذا الملف: يكتب runtime/active_context.json محلياً لا غير. الرفع مرحلة منفصلة (T5).
- المصدر: قاعدة ملخصات Antigravity بوضع القراءة فقط (mode=ro). لا يخرج منها نص محادثة:
  العنوان واسم المشروع والمصطلحات الإنجليزية المتكررة فقط، وكلها تمر على active_context.scrub_field.
- «النشاط» = آخر رسالة كتبها المالك (last_user_input_time)، لا آخر حركة للوكيل: فلا تُبقي مهمة خلفية الشات حياً.

    python tools/active_context_watcher.py --once --show     # لقطة واحدة وعرضها
    python tools/active_context_watcher.py                   # متابعة كل 60 ثانية
"""
import argparse
import collections
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import active_context as ac  # noqa: E402

DEFAULT_DB = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity", "conversation_summaries.db")
DEFAULT_OUT = os.path.join(ROOT, "runtime", "active_context.json")
MAX_IDLE_S = 6 * 3600          # أقدم من نافذة WARM لا يفيد البوت، فلا نكتبه أصلاً
HEARTBEAT_S = 600              # نفس الموضوع والمالك ما زال يكتب ➔ تجديد العمر والمصطلحات كل 10 دقائق على الأكثر
TERM_CHUNKS = 3

_NOISE_RE = re.compile(r"(?i)\b(?:https?|file|ftp)://\S+|[\w.+\-]+@[\w\-]+\.[\w.\-]+")
_WORD_RE = re.compile(r"(?<![\w@/\\.\-])[A-Za-z][A-Za-z0-9_.\-]{1,30}[A-Za-z0-9](?![\w@/\\])")
_VERSIONED_RE = re.compile(r"^[A-Za-z]+[\-_]\d{1,3}(?:\.\d{1,2})?$")      # GPT-6.3 · g_169


def _parse_ts(value):
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.year < 2000:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _project_name(workspace_uris):
    try:
        uris = json.loads(workspace_uris or "[]")
        path = urllib.parse.unquote(urllib.parse.urlparse(uris[0]).path) if uris else ""
    except (ValueError, TypeError, IndexError):
        return ""
    return path.rstrip("/").rsplit("/", 1)[-1]


def extract_terms(texts, limit=ac.MAX_TERMS):
    """المصطلحات اللاتينية «المميّزة» المكررة مرتين فأكثر. أي خلط حروف وأرقام غير نمط الإصدار يُستبعد (قد يكون كلمة سر)."""
    counts = collections.Counter()
    for text in texts:
        for w in _WORD_RE.findall(_NOISE_RE.sub(" ", str(text or ""))):
            if re.search(r"\d", w):
                if not _VERSIONED_RE.match(w):
                    continue
            elif w.islower() and not re.search(r"[_.\-]", w):
                continue                                          # كلمة إنجليزية عادية
            if not ac.looks_secret(w):
                counts[w] += 1
    return [w for w, n in counts.most_common() if n >= 2][:limit]


def collect_antigravity(db_path, now):
    """آخر 3 شاتات كتب فيها المالك خلال نافذة WARM (الأحدث أولاً)."""
    uri = "file:" + urllib.parse.quote(os.path.abspath(db_path).replace("\\", "/")) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=1.0)
    try:
        rows = conn.execute(
            "SELECT conversation_id, title, preview, workspace_uris, last_user_input_time"
            " FROM conversation_summaries WHERE parent_conversation_id = '' AND killed = 0"
            " ORDER BY last_user_input_time DESC LIMIT 20").fetchall()
        chats = []
        for cid, title, preview, uris, ts_raw in rows:
            ts = _parse_ts(ts_raw)
            if ts is None or now - ts > MAX_IDLE_S:
                continue
            chunks = conn.execute(
                "SELECT c13, c14 FROM conversations_fts_content WHERE c0 = ?"
                " ORDER BY CAST(c1 AS INTEGER) DESC LIMIT ?", (cid, TERM_CHUNKS)).fetchall()
            chats.append({
                "source": "antigravity",
                "id": cid,
                "title": title or preview,
                "project": _project_name(uris),
                "terms": extract_terms(t for row in chunks for t in row),
                "idle_s": now - ts,
            })
    finally:
        conn.close()
    chats.sort(key=lambda c: c["idle_s"])
    return chats[:ac.MAX_CHATS]


def should_write(prev, prev_at, new, now):
    """تبديل موضوع ➔ فوراً. نفس الموضوع والمالك كتب بعد آخر نسخة ➔ مرة كل HEARTBEAT_S. غير ذلك ➔ لا."""
    if prev is None or ac.topic_key(prev) != ac.topic_key(new):
        return True
    if not new["chats"] or now - prev_at < HEARTBEAT_S:
        return False
    return now - new["chats"][0]["idle_s"] > prev_at


def write_atomic(path, payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ac.parse_payload(data)                                       # لا نكتب ما سيرفضه السيرفر
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return len(data)


def _read_prev(path):
    try:
        with open(path, "rb") as f:
            return ac.parse_payload(f.read(ac.MAX_BYTES + 1)), os.stat(path).st_mtime
    except (OSError, ValueError):
        return None, 0.0


def run_once(db_path, out_path, now=None):
    """يعيد (الحمولة، حجم ما كُتب أو 0)."""
    now = time.time() if now is None else now
    payload = ac.build_payload(collect_antigravity(db_path, now))
    prev, prev_at = _read_prev(out_path)
    size = write_atomic(out_path, payload) if should_write(prev, prev_at, payload, now) else 0
    return payload, size


def _single_instance(path):
    """قفل ملف يتحرر تلقائياً بموت العملية. None = نسخة أخرى تعمل."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main(argv=None):
    ap = argparse.ArgumentParser(description="بطاقة السياق الحي — محلي فقط، بلا رفع")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--show", action="store_true", help="اطبع البطاقة كما ستخرج بالضبط")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    lock = _single_instance(args.out + ".lock")
    if lock is None:
        print("نسخة أخرى من الـ watcher شغالة بالفعل.")
        return 1
    try:
        while True:
            try:
                payload, size = run_once(args.db, args.out)
                if args.show:
                    print(json.dumps(payload, ensure_ascii=False, indent=2))
                if size:
                    print(f"[{time.strftime('%H:%M:%S')}] كُتبت البطاقة محلياً: {size} بايت · {len(payload['chats'])} شات", flush=True)
            except (sqlite3.Error, OSError, ValueError) as e:
                print(f"[{time.strftime('%H:%M:%S')}] تخطّي الدورة: {type(e).__name__}", flush=True)
                if args.once:
                    return 2
            if args.once:
                return 0
            time.sleep(max(10.0, args.interval))
    except KeyboardInterrupt:
        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
