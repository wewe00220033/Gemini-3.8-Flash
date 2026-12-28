# -*- coding: utf-8 -*-
"""
memory_index.py — فهرس الذاكرة الدائم والبحث العربي (P3 — FTS5 + Append-Only Commit Protocol).

الضمانات المعمارية المعتمدة:
1. لا فلترة للبيانات الشخصية أو العائلية (قرار المالك 2026-12-19):
   كل الأسماء والعلاقات والسياق الشخصي والعائلي تدخل الفهرس والبحث والرسالة التالتة بلا حذف.
2. لا `content=''` في FTS5: نستخدم جدول `docs` + `docs_fts USING fts5(norm_text, content='docs', content_rowid='id')`
   مع triggers متزامنة داخل نفس المعاملة و`journal_mode=TRUNCATE`، وبديل نصي صامت عند غياب FTS5 أو تلف DB.
3. بروتوكول Commit من 3 خطوات تحت `memory.MEMORY_LOCK` (`RLock`) باستخدام `(entry_id, content_sha1)` في `processed_map`:
   - (1) إلحاق الحدث في `events.ndjson` (إن كان مكرراً لا نوقف الخطوتين 2 و3).
   - (2) معاملة SQLite واحدة لتحديث `docs`+`docs_fts` + إعادة بناء ذرية لـ `MEMORY_INDEX.md`.
   - (3) تحديث `processed_map[entry_id] = content_sha1` في `memory/state.json`.
"""

import gc
import hashlib
import json
import logging
import math
import os
import random
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import Config
import guards
import memory
import store

logger = logging.getLogger("memory_index")

_fts_available_cache: Optional[bool] = None
_digest_guard = threading.Lock()
_digest_running = False


def fts_db_path() -> str:
    return getattr(Config, "MEMORY_FTS_DB", "") or os.path.join(Config.DATA_DIR, "state", "memory_fts.db")


def _norm_arabic(text: str) -> str:
    """تطبيع عربي موحّد مع assistant._norm_q."""
    try:
        import assistant
        return " ".join(assistant._norm_q(text).split())
    except Exception:
        s = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", str(text or ""))
        s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")
        return " ".join(s.lower().split())


def check_fts5(force: bool = False) -> bool:
    """يفحص توفر FTS5 في محرك SQLite الحالي (نتيجة مخبأة)."""
    global _fts_available_cache
    if _fts_available_cache is not None and not force:
        return _fts_available_cache
    ok = False
    conn = None
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
        conn.execute("INSERT INTO _t VALUES ('اختبار عربي')")
        row = conn.execute("SELECT x FROM _t WHERE _t MATCH 'عربي'").fetchone()
        ok = bool(row)
    except Exception:
        ok = False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    _fts_available_cache = ok
    return ok


def _trim_memory() -> None:
    """يحرر مراجع بايثون غير المستخدمة ويطلب من glibc إعادة الصفحات الفارغة للنظام (Linux)."""
    try:
        gc.collect()
    except Exception:
        pass
    if os.name == "posix":
        try:
            import ctypes
            libc = ctypes.CDLL("libc.so.6")
            if hasattr(libc, "malloc_trim"):
                libc.malloc_trim(0)
        except Exception:
            pass


def _open_db(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = db_path or fts_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0)
    conn.execute("PRAGMA journal_mode=TRUNCATE")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-1024")
    conn.execute("PRAGMA mmap_size=0")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id TEXT UNIQUE NOT NULL,
            source_path TEXT NOT NULL DEFAULT '',
            date TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'voice',
            topic TEXT NOT NULL DEFAULT 'notes',
            content_sha1 TEXT NOT NULL DEFAULT '',
            snippet TEXT NOT NULL DEFAULT '',
            norm_text TEXT NOT NULL DEFAULT '',
            updated_at REAL NOT NULL DEFAULT 0
        )
        """
    )
    if check_fts5():
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts
            USING fts5(norm_text, content='docs', content_rowid='id')
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
                INSERT INTO docs_fts(rowid, norm_text) VALUES (new.id, new.norm_text);
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
                INSERT INTO docs_fts(docs_fts, rowid, norm_text) VALUES('delete', old.id, old.norm_text);
            END
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
                INSERT INTO docs_fts(docs_fts, rowid, norm_text) VALUES('delete', old.id, old.norm_text);
                INSERT INTO docs_fts(rowid, norm_text) VALUES (new.id, new.norm_text);
            END
            """
        )
    conn.commit()
    return conn


def _upsert_doc_row(
    conn: sqlite3.Connection,
    *,
    entry_id: str,
    source_path: str,
    date: str,
    kind: str,
    topic: str,
    content_sha1: str,
    snippet: str,
    norm_text: str,
    updated_at: float,
) -> None:
    conn.execute(
        """
        INSERT INTO docs (entry_id, source_path, date, kind, topic, content_sha1, snippet, norm_text, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(entry_id) DO UPDATE SET
            source_path=excluded.source_path,
            date=excluded.date,
            kind=excluded.kind,
            topic=excluded.topic,
            content_sha1=excluded.content_sha1,
            snippet=excluded.snippet,
            norm_text=excluded.norm_text,
            updated_at=excluded.updated_at
        """,
        (entry_id, source_path, date, kind, topic, content_sha1, snippet, norm_text, updated_at),
    )


def _count_pending_review_lines(path: str) -> int:
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return sum(1 for ln in f if ln.startswith("- ") and " | pending | " in ln)
    except OSError:
        return 0


def _list_md_links(subdir: str, limit: int = 20) -> List[str]:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    d = os.path.join(mem_dir, subdir)
    if not os.path.isdir(d):
        return []
    out = []
    try:
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".md"):
                out.append(f"{subdir}/{fn}")
    except OSError:
        return []
    return out[-limit:]


def build_memory_index_text(max_lines: Optional[int] = None, max_chars: Optional[int] = None, jobs: Optional[List[Tuple[str, str, str, str, str]]] = None) -> str:
    """يبني نص MEMORY_INDEX.md المشتق من المصادر الدائمة (بدون حذف القديم، وبدون فلترة العائلة/الشخصي)."""
    m_lines = int(max_lines if max_lines is not None else getattr(Config, "MEMORY_INDEX_MAX_LINES", 300) or 300)
    m_chars = int(max_chars if max_chars is not None else getattr(Config, "MEMORY_INDEX_MAX_CHARS", 14000) or 14000)

    # قراءة streaming بدون تحميل events.ndjson كاملاً في RAM
    total_events = 0
    explicit_items: List[dict] = []
    recent_voices: List[dict] = []
    pending_deltas: List[dict] = []
    ep = memory.events_path()
    if os.path.isfile(ep):
        with memory.MEMORY_LOCK:
            try:
                with open(ep, "r", encoding="utf-8", errors="ignore") as f:
                    for raw in f:
                        s = raw.strip()
                        if not s:
                            continue
                        try:
                            ev = json.loads(s)
                        except Exception:
                            continue
                        if not isinstance(ev, dict):
                            continue
                        total_events += 1
                        k = ev.get("kind")
                        if k not in ("explicit_memory", "digest_fact", "profile_delta", "voice", "import"):
                            continue
                        txt = " ".join(str(ev.get("text") or "").split())
                        if not txt:
                            continue
                        d = (ev.get("extra") or {}).get("voice_date") or ev.get("date") or ""      # تاريخ الفويس نفسه، مش يوم المراجعة
                        eid = ev.get("source_entry_id") or ev.get("event_id") or ""
                        if k in ("explicit_memory", "digest_fact"):
                            explicit_items.append({"date": d, "topic": ev.get("topic") or "notes", "text": txt[:260], "id": ev.get("event_id") or eid})
                            if len(explicit_items) > 120:
                                explicit_items = explicit_items[-100:]
                        elif k == "profile_delta" and ev.get("status") == "pending":
                            pending_deltas.append({"date": d, "text": txt[:220], "id": ev.get("event_id") or ""})
                            if len(pending_deltas) > 40:
                                pending_deltas = pending_deltas[-30:]
                        elif k in ("voice", "import"):
                            recent_voices.append({"date": d, "topic": ev.get("topic") or "notes", "text": txt[:200], "id": eid})
                            if len(recent_voices) > 200:
                                recent_voices = recent_voices[-160:]
            except OSError:
                pass

    # عكس مع إزالة التكرار للحفاظ على نفس الترتيب (الأحدث أولاً)
    dedup_exp: List[dict] = []
    seen_e = set()
    for it in reversed(explicit_items):
        if it["id"] not in seen_e:
            seen_e.add(it["id"])
            dedup_exp.append(it)
    explicit_items = dedup_exp

    dedup_v: List[dict] = []
    seen_v = set()
    for it in reversed(recent_voices):
        if it["id"] not in seen_v:
            seen_v.add(it["id"])
            dedup_v.append(it)
    recent_voices = dedup_v
    pending_deltas = list(reversed(pending_deltas))

    cov = coverage_stats(jobs=jobs)
    lines: List[str] = [
        "# 🧭 فهرس الذاكرة الحي (`MEMORY_INDEX.md` — مشتق من السجل الدائم)",
        f"- آخر تحديث: `{memory.cairo_date_str()}` · إجمالي الأحداث: `{total_events}` · جميع البيانات الشخصية والعائلية مضمّنة بدون فلترة.",
        f"- تغطية المراجعة الذكية (`PixVerse`): **`{cov['digested']} / {cov['total']}`** مدخل (متبقٍ للمراجعة: `{cov['pending']}` · مفهرس بحثياً: `{cov['indexed']}`).",
        "",
    ]

    # 1. حقائق وقرارات صريحة مؤكدة من المالك (تشمل العائلة والشخصي بالكامل)
    lines.append("## 1. حقائق وقرارات وتفضيلات مؤكدة")
    if explicit_items:
        for it in explicit_items[:60]:
            lines.append(f"- [{it['date']}] `#{it['topic']}` {it['text']}")
    else:
        lines.append("- لا توجد عناصر محفوظة عبر «احفظ ذاكرة:» بعد.")
    lines.append("")

    # 2. ملخص أحدث الذاكرة اليومية والمستوردة
    imp_path = memory.memory_import_path()
    if os.path.isfile(imp_path):
        try:
            with open(imp_path, "r", encoding="utf-8", errors="ignore") as f:
                imp_txt = f.read().strip()
            if imp_txt:
                lines.append("## 2. مقتطف من الذاكرة المستوردة (`MEMORY_IMPORT.md`)")
                for ln in imp_txt.splitlines()[:40]:
                    lines.append(ln)
                lines.append("")
        except OSError:
            pass

    lines.append("## 3. أحدث الفويسات والسياقات المفهرسة")
    if recent_voices:
        for it in recent_voices[:80]:
            lines.append(f"- [{it['date']}] `#{it['topic']}` ({it['id'][:12]}): {it['text']}")
    else:
        lines.append("- لا توجد فويسات مفهرسة بعد.")
    lines.append("")

    # 3. روابط المشاريع والمواضيع التفصيلية
    proj_links = _list_md_links("projects", limit=25)
    topic_links = _list_md_links("topics", limit=25)
    if proj_links or topic_links:
        lines.append("## 4. ملفات المشاريع والمواضيع التفصيلية")
        for pl in proj_links:
            lines.append(f"- مشروع: `{pl}`")
        for tl in topic_links:
            lines.append(f"- موضوع: `{tl}`")
        lines.append("")

    # 4. طابور المراجعة اليومية/الأسبوعية (Append-Only)
    gl_cnt = _count_pending_review_lines(memory.glossary_candidates_path())
    sg_cnt = _count_pending_review_lines(memory.suggestions_path())
    lines.append("## 5. طابور المراجعة")
    lines.append(f"- مرشحات القاموس المعلقة (`glossary_candidates.md`): `{gl_cnt}`")
    lines.append(f"- الاقتراحات والتنبيهات المعلقة (`suggestions.md`): `{sg_cnt}`")
    if pending_deltas:
        lines.append("- أحدث إشارات الذاكرة قيد المراجعة:")
        for pd in pending_deltas[:15]:
            lines.append(f"  - [{pd['date']}] {pd['text']}")

    clipped = lines[:m_lines]
    body = "\n".join(clipped).strip()
    if len(body) > m_chars:
        body = body[:m_chars].rsplit("\n", 1)[0].strip()
    return body + "\n"


def rebuild_memory_index(jobs: Optional[List[Tuple[str, str, str, str, str]]] = None) -> Optional[str]:
    """يعيد بناء DATA_DIR/memory/MEMORY_INDEX.md ذرياً تحت MEMORY_LOCK."""
    path = memory.memory_index_path()
    with memory.MEMORY_LOCK:
        text = build_memory_index_text(jobs=jobs)
        try:
            store.atomic_write_text(path, text, mode=0o600, fsync=True)
            return path
        except OSError as e:
            memory._record_write_error("MEMORY_INDEX.md", e)
            logger.warning("فشل كتابة MEMORY_INDEX.md: %s", e)
            return None


def get_index_context(max_chars: Optional[int] = None) -> str:
    """يقرأ MEMORY_INDEX.md بميزانيته المستقلة تماماً عن memory.get_owner_context()."""
    if not getattr(Config, "MEMORY_ENABLED", True):
        return ""
    path = memory.memory_index_path()
    if not os.path.isfile(path):
        return ""
    cap = int(max_chars if max_chars is not None else getattr(Config, "MEMORY_INDEX_MAX_CHARS", 14000) or 14000)
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read().strip()
        return txt[:cap].strip() if txt else ""
    except OSError:
        return ""


def _safe_sqlite_op(fn: Callable[[sqlite3.Connection], object]):
    """ينفّذ عملية SQLite مع عزل أي قاعدة تالفة وإعادة بنائها بأمان."""
    db_p = fts_db_path()
    for attempt in range(2):
        conn = None
        try:
            conn = _open_db(db_p)
            res = fn(conn)
            conn.close()
            return res
        except sqlite3.DatabaseError as e:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if attempt == 0 and os.path.isfile(db_p):
                logger.warning("تعذرت قراءة memory_fts.db (%s) — عزل وإعادة بناء", e)
                store.quarantine_corrupt(db_p)
                continue
            memory._record_write_error("memory_fts.db", e)
            return None
        except Exception as e:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            memory._record_write_error("memory_fts.db", e)
            return None
    return None


def index_event_and_rebuild(ev: dict) -> bool:
    """يدرج حدثاً واحداً (مثل explicit_memory) في docs+docs_fts ويعيد بناء MEMORY_INDEX.md."""
    if not isinstance(ev, dict):
        return False
    eid = str(ev.get("source_entry_id") or ev.get("event_id") or "")
    txt = str(ev.get("text") or "").strip()
    if not eid or not txt:
        return False
    norm_txt = _norm_arabic(txt)
    snippet = " ".join(txt.split())[:260]
    with memory.MEMORY_LOCK:
        _safe_sqlite_op(
            lambda conn: (
                _upsert_doc_row(
                    conn,
                    entry_id=eid,
                    source_path=str(ev.get("kind") or "event"),
                    date=str(ev.get("date") or memory.cairo_date_str()),
                    kind=str(ev.get("kind") or "event"),
                    topic=str(ev.get("topic") or "notes"),
                    content_sha1=str(ev.get("content_sha1") or ""),
                    snippet=snippet,
                    norm_text=norm_txt,
                    updated_at=float(ev.get("ts") or time.time()),
                ),
                conn.commit(),
            )
        )
        rebuild_memory_index()
    return True


def commit_entry(
    entry_id: str,
    text: str,
    *,
    kind: str = "voice",
    source_path: str = "",
    topic: str = "notes",
    date: str = "",
    ts: Optional[float] = None,
    force: bool = False,
    hook_after_step1: Optional[Callable[[], None]] = None,
    hook_after_step2: Optional[Callable[[], None]] = None,
    skip_index_rebuild: bool = False,
) -> dict:
    """
    بروتوكول Commit الآمن للاستئناف بعد الانقطاع (تحت memory.MEMORY_LOCK):
      (1) إلحاق events.ndjson — إن كان مكرراً لا يتوقف، بل يواصل (2) و(3)!
      (2) معاملة SQLite واحدة (docs + triggers -> docs_fts) + إعادة بناء ذرية لـ MEMORY_INDEX.md.
      (3) تحديث processed_map[entry_id] = content_sha1 في memory/state.json.
    """
    clean_text = str(text or "").strip()
    if not entry_id or not clean_text:
        return {"ok": False, "skipped": True, "reason": "empty"}
    sha1 = hashlib.sha1(clean_text.encode("utf-8")).hexdigest()[:16]
    now_ts = float(ts if ts is not None else time.time())
    date_s = date or memory.cairo_date_str(now_ts)

    with memory.MEMORY_LOCK:
        st = memory._load_mem_state()
        pmap = st.get("processed_map")
        if not isinstance(pmap, dict):
            pmap = {}
        if not force and pmap.get(entry_id) == sha1:
            return {"ok": True, "skipped": True, "entry_id": entry_id, "content_sha1": sha1}

        # الخطوة 1: إلحاق events.ndjson (لو event_id موجود مسبقاً نكمل الخطوتين 2 و3!)
        ev = memory.append_event(
            kind,
            clean_text,
            source_entry_id=entry_id,
            content_sha1=sha1,
            status="active",
            topic=topic,
            extra={"source_path": source_path} if source_path else None,
            ts=now_ts,
        )
        if hook_after_step1 is not None:
            hook_after_step1()

        # الخطوة 2: معاملة SQLite واحدة + إعادة بناء ذرية لـ MEMORY_INDEX.md
        norm_txt = _norm_arabic(clean_text)
        snippet = " ".join(clean_text.split())[:260]
        def _tx(conn):
            _upsert_doc_row(
                conn,
                entry_id=entry_id,
                source_path=source_path,
                date=date_s,
                kind=kind,
                topic=topic,
                content_sha1=sha1,
                snippet=snippet,
                norm_text=norm_txt,
                updated_at=now_ts,
            )
            conn.commit()
            return True

        db_res = _safe_sqlite_op(_tx)
        idx_path = "deferred" if skip_index_rebuild else rebuild_memory_index()
        if hook_after_step2 is not None:
            hook_after_step2()

        # الخطوة 3: لا يُحفظ المؤشر في state.json إلا بعد نجاح الخطوتين 1 و2 فعلياً (مراجعة Opus 5.5 ج6)
        if not db_res or not idx_path:
            return {
                "ok": False,
                "skipped": False,
                "entry_id": entry_id,
                "content_sha1": sha1,
                "event_id": ev.get("event_id"),
                "event_duplicate": bool(ev.get("duplicate")),
                "db_ok": bool(db_res),
                "index_ok": bool(idx_path),
            }

        st = memory._load_mem_state()
        pmap = st.get("processed_map")
        if not isinstance(pmap, dict):
            pmap = {}
        pmap[entry_id] = sha1
        st["processed_map"] = pmap
        st["last_digest_ts"] = now_ts
        memory._save_mem_state(st)

        return {
            "ok": True,
            "skipped": False,
            "entry_id": entry_id,
            "content_sha1": sha1,
            "event_id": ev.get("event_id"),
            "event_duplicate": bool(ev.get("duplicate")),
            "db_ok": True,
            "index_ok": True,
        }


def search(query: str, limit: int = 5, *, force_fallback: bool = False) -> List[dict]:
    """
    بحث عربي في الذاكرة عبر SQLite FTS5 (`docs_fts`) مع بديل نصي صامت عند غياب FTS5 أو فشل DB.
    لفويس كامل استعمل search_voice: هنا بتتاخد أول 8 كلمات بس.
    يعيد قائمة dicts: {"entry_id", "date", "kind", "topic", "snippet", "source"}.
    """
    q_norm = _norm_arabic(query)
    tokens = [t for t in re.findall(r"[\w\u0600-\u06FF]+", q_norm) if len(t) >= 2]
    if not tokens:
        return []

    if not force_fallback and check_fts5():
        match_expr = " OR ".join(f'"{t}"' for t in tokens[:8])

        def _query_fts(conn):
            rows = conn.execute(
                """
                SELECT d.entry_id, d.date, d.kind, d.topic, d.snippet, d.source_path
                FROM docs_fts f
                JOIN docs d ON d.id = f.rowid
                WHERE docs_fts MATCH ?
                ORDER BY bm25(docs_fts), d.updated_at DESC
                LIMIT ?
                """,
                (match_expr, int(limit)),
            ).fetchall()
            return [
                {
                    "entry_id": r[0],
                    "date": r[1],
                    "kind": r[2],
                    "topic": r[3],
                    "snippet": r[4],
                    "source": "fts5",
                }
                for r in rows
            ]

        res = _safe_sqlite_op(_query_fts)
        if res is not None:
            return res

    # بديل نصي صامت (events.ndjson + MEMORY_IMPORT.md + daily/)
    hits: List[dict] = []
    seen = set()
    for ev in reversed(memory.read_events()):
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("source_entry_id") or ev.get("event_id") or "")
        txt = str(ev.get("text") or "")
        tn = _norm_arabic(txt)
        if any(t in tn for t in tokens) and eid not in seen:
            seen.add(eid)
            hits.append(
                {
                    "entry_id": eid,
                    "date": str(ev.get("date") or ""),
                    "kind": str(ev.get("kind") or "event"),
                    "topic": str(ev.get("topic") or "notes"),
                    "snippet": " ".join(txt.split())[:240],
                    "source": "fallback_events",
                }
            )
            if len(hits) >= limit:
                return hits

    imp_path = memory.memory_import_path()
    if os.path.isfile(imp_path):
        try:
            with open(imp_path, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    if any(t in _norm_arabic(ln) for t in tokens):
                        hits.append(
                            {
                                "entry_id": "import:MEMORY_IMPORT.md",
                                "date": "",
                                "kind": "import",
                                "topic": "notes",
                                "snippet": ln.strip()[:240],
                                "source": "fallback_import",
                            }
                        )
                        if len(hits) >= limit:
                            return hits
        except OSError:
            pass

    try:
        import archive
        for tok in tokens[:3]:
            for h in archive.find(tok, limit=max(1, limit - len(hits))):
                key = str(h.get("meta") or "")[:32]
                if key in seen:
                    continue
                seen.add(key)
                hits.append(
                    {
                        "entry_id": key,
                        "date": str(h.get("meta") or "")[:10],
                        "kind": "voice",
                        "topic": "notes",
                        "snippet": str(h.get("line") or "")[:240],
                        "source": "fallback_archive",
                    }
                )
                if len(hits) >= limit:
                    return hits
    except Exception:
        pass
    return hits


def _spoken_words(text: str) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for t in re.findall(r"[\w\u0600-\u06FF]+", _norm_arabic(text)):
        if len(t) >= 3 and not t.isdigit():
            counts[t] = counts.get(t, 0) + 1
    return counts


def _key_words(conn, text: str, n: int = 8) -> Dict[str, float]:
    """أكتر كلمات مميِّزة في الفويس كله ووزن كل واحدة: متكررة هنا ونادرة في الأرشيف."""
    counts = _spoken_words(text)
    total = conn.execute("SELECT count(*) FROM docs").fetchone()[0]
    conn.execute("CREATE VIRTUAL TABLE temp.words USING fts5vocab('main', 'docs_fts', 'row')")
    words, seen = list(counts), {}
    for i in range(0, len(words), 400):
        part = words[i:i + 400]
        seen.update(conn.execute(f"SELECT term, doc FROM temp.words WHERE term IN ({','.join('?' * len(part))})", part))
    # كلمة في فويس واحد بس غالباً غلطة تفريغ، وكلمة في أكتر من عُشر الأرشيف مابتميّزش حاجة
    rank = {w: min(counts[w], 4) * math.log(total / k) for w, k in seen.items() if 2 <= k <= max(20, total / 10)}
    return {w: rank[w] for w in sorted(rank, key=lambda w: -rank[w])[:n]}


def _read_index(query: Callable[[sqlite3.Connection], Any], name: str):
    def _or_none(conn):
        try:
            return query(conn)
        except sqlite3.DatabaseError as e:      # من غير كده _safe_sqlite_op هيعزل قاعدة سليمة. التالفة search بيكتشفها
            logger.warning("⚠️ %s رجع للبحث القديم: %s", name, e)
            return None

    return _safe_sqlite_op(_or_none) if check_fts5() else None


def search_voice(text: str, limit: int = 5, skip_entry_id: str = "") -> List[dict]:
    """
    أقرب فويسات قديمة لفويس كامل. بيبحث بأكتر 8 كلمات مميِّزة فيه كله (متكررة هنا ونادرة في الأرشيف)، مش بأوله
    اللي غالباً «بص يا صديقي دلوقتي». والمقتطف بيبقى الجزء المطابق نفسه.
    """
    if not _spoken_words(text):
        return []

    def _query(conn):
        best = list(_key_words(conn, text))
        if not best:
            return []
        rows = conn.execute(
            """
            SELECT d.entry_id, d.date, d.kind, d.topic, d.snippet, snippet(docs_fts, 0, '', '', '…', 36)
            FROM docs_fts f JOIN docs d ON d.id = f.rowid
            WHERE docs_fts MATCH ? AND d.entry_id <> ?
            ORDER BY bm25(docs_fts), d.updated_at DESC LIMIT ?
            """,
            (" OR ".join(f'"{w}"' for w in best), skip_entry_id, int(limit)),
        ).fetchall()
        return [{"entry_id": r[0], "date": r[1], "kind": r[2], "topic": r[3], "snippet": f"{r[4][:80]} … {r[5]}", "source": "fts5"} for r in rows]

    res = _read_index(_query, "search_voice")
    return res if res is not None else search(text, limit=limit)


_WORD_RE = re.compile(r"[^\W_]+")
_NO_MEANING_ALONE_RE = re.compile(r"(?:الخيار|الاختيار|البند|البنود)\s*[«\"(]?\s*(?:[أابجد]\b|[A-Z]?\d)")      # «اعتمد الاختيار أ»: أ إيه؟
_WORD_PREFIX_RE = re.compile(r"^(?:[وف]?(?:بال|كال|لل|ال)|[وف])(?=\w{3})")


def _stems(text: str) -> set:
    """كلمات مميِّزة من غير «ال» و«و» اللي في أولها، عشان «الورشة» تلاقي «ورشة»."""
    return {w for x in _WORD_RE.findall(_norm_arabic(text)) if len(w := _WORD_PREFIX_RE.sub("", x)) >= 3 and not w.isdigit()}


def _iter_facts():
    """معلومات المراجعة من events.ndjson سطر سطر، من غير ما الملف كله يتحمّل في الرامات."""
    try:
        with open(memory.events_path(), "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if '"kind":"digest_fact"' not in ln:
                    continue
                try:
                    yield json.loads(ln)
                except ValueError:
                    continue
    except OSError:
        return


def voice_texts(entry_ids: List[str]) -> List[str]:
    """كلام الفويسات دي من فهرس البحث."""
    ids = list(dict.fromkeys(entry_ids))[:50]
    return _read_index(lambda conn: [r[0] for r in conn.execute(
        f"SELECT norm_text FROM docs WHERE entry_id IN ({','.join('?' * len(ids))})", ids)], "voice_texts") or []


def voice_share(phrase: str) -> float:
    """نسبة الفويسات اللي فيها الكلام ده. مافيش فهرس = 0."""
    q = " ".join(re.sub(r"[^\w]+", " ", _norm_arabic(phrase)).split())
    if not q:
        return 0.0
    return _read_index(lambda conn: conn.execute("SELECT count(*) FROM docs_fts WHERE docs_fts MATCH ?", (f'"{q}"',)).fetchone()[0]
                       / max(1, conn.execute("SELECT count(*) FROM docs").fetchone()[0]), "voice_share") or 0.0


def related_facts(text: str, known: str = "", skip_entry_id: str = "", limit: int = 5, cap: int = 900) -> List[dict]:
    """
    معلومات قديمة عن موضوع الفويس نفسه (T-82)، من أي مشروع أو من غير مشروع خالص: [{"date", "text"}]، الأقرب الأول.
    المعلومة بتتاخد لو طلعت من فويس شبه ده (نفس بحث search_voice) وبتشاركه في كلامه المميِّز. واللي مكتوب أصلاً في
    known (البطاقات) بيتساب. قايمة فاضية أحسن من كلام مالوش علاقة.
    """
    def _query(conn):
        keys = _key_words(conn, text, 12)
        topic: Dict[str, float] = {}
        for w, weight in keys.items():
            for st in _stems(w):
                topic[st] = max(topic.get(st, 0), weight)
        if not topic:
            return []
        near = dict(conn.execute(
            "SELECT d.entry_id, d.date FROM docs_fts f JOIN docs d ON d.id = f.rowid WHERE docs_fts MATCH ? AND d.entry_id <> ? ORDER BY bm25(docs_fts) LIMIT 15",
            (" OR ".join(f'"{w}"' for w in list(keys)[:8]), skip_entry_id)))
        count, found, total = {}, {}, 0
        for e in _iter_facts():
            total += 1
            body = " ".join(str(e.get("text") or "").split())
            words = frozenset(_stems(body))
            both = words & topic.keys()
            for w in both:
                count[w] = count.get(w, 0) + 1
            if both and e.get("source_entry_id") in near and not _NO_MEANING_ALONE_RE.search(body):
                found[words] = (both, body, e)                  # نفس الكلام اتكرر: الأحدث
        ranked = []
        for words, (both, body, e) in found.items():
            # كلمة في أكتر من 3% من المعلومات مابتحددش موضوع. وكلمة واحدة تكفي بس لو نادرة وهي أهم كلام الفويس
            clear = [w for w in both if count[w] <= max(12, total * 0.03)]
            if len(clear) >= 2 or (clear and count[clear[0]] <= 12 and topic[clear[0]] >= 0.8 * max(topic.values())):
                ranked.append((sum(topic[w] for w in clear) / math.sqrt(6 + len(words)), float(e.get("ts") or 0), words, body, e))
        ranked.sort(key=lambda x: (-x[0], -x[1]))
        have, out, taken, size = _stems(known), [], [], 0
        for score, _, words, body, e in ranked:
            if len(out) >= limit or score < ranked[0][0] * 0.5:
                break
            if len(words - have) <= len(words) * 0.3 or any(len(words & t) >= 0.6 * len(words) for t in taken):
                continue                                        # مكتوبة في البطاقة، أو نفس معلومة اتاخدت بصياغة تانية
            body = body[:260]
            if size + len(body) > cap:
                continue
            size += len(body)
            taken.append(words)
            out.append({"date": near[e["source_entry_id"]], "text": body})
        return out

    return _read_index(_query, "related_facts") or []


def _iter_all_md_blocks(path: str):
    """قارئ streaming لكتل ALL.md كتلة بكتلة بدلاً من تحميل الملف كاملاً في RAM."""
    import archive
    mark = archive._ENTRY_MARK
    buf: List[str] = []
    in_entry = False
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith(mark):
                if in_entry and buf:
                    yield "".join(buf)
                buf = [line]
                in_entry = True
            elif in_entry:
                buf.append(line)
        if in_entry and buf:
            yield "".join(buf)


def _scan_all_md_entries() -> List[Tuple[str, str, str]]:
    """يقرأ مدخلات ALL.md بـ streaming كتلة بكتلة كـ (entry_id, date_str, body_text)."""
    import archive
    path = archive.all_path()
    if not os.path.isfile(path):
        return []
    all_ads: dict = {}
    parsed = []
    try:
        for block in _iter_all_md_blocks(path):
            ent, eid, ads = archive._parse_block_with_addenda(block)
            if not ads:
                # احتفظ بالأساسي فقط (بدون نسخ زائدة)
                merged = ent
                body = (merged.get("polished") or merged.get("raw") or "").strip()
                meta = str(merged.get("meta") or "")
                parsed.append((eid, meta, body, merged.get("raw") or "", False))
            else:
                parsed.append((eid, str(ent.get("meta") or ""), (ent.get("polished") or ent.get("raw") or "").strip(), ent.get("raw") or "", ent))
                for tid, fields in ads.items():
                    b = all_ads.setdefault(tid, {})
                    for k, v in fields.items():
                        if v and not b.get(k):
                            b[k] = v
    except OSError:
        return []

    out: List[Tuple[str, str, str]] = []
    for eid, meta, body, raw_txt, ent_obj in parsed:
        if ent_obj is not False and eid in all_ads:
            merged = archive._merge_addenda_into_entry(dict(ent_obj), eid, all_ads)
            body = (merged.get("polished") or merged.get("raw") or "").strip()
            meta = str(merged.get("meta") or meta)
            raw_txt = merged.get("raw") or raw_txt
        elif eid in all_ads:
            ad = all_ads[eid]
            if ad.get("polished"):
                body = str(ad["polished"]).strip()
        if not body:
            continue
        date_m = re.match(r"(\d{4}-\d{2}-\d{2})", meta)
        date_s = date_m.group(1) if date_m else memory.cairo_date_str()
        stable_id = eid or ("all:" + hashlib.sha1(f"{meta}\n{raw_txt}".encode("utf-8")).hexdigest()[:12])
        out.append((stable_id, date_s, body))
    return out


def is_digest_running() -> bool:
    with _digest_guard:
        return _digest_running


def _db_healthy_for_digest() -> bool:
    """يتحقق سريعاً أن memory_fts.db موجود وسليم وقابل للقراءة (يرصد التلف حتى لو الملف موجود)."""
    db_p = fts_db_path()
    if not os.path.isfile(db_p):
        return False
    conn = None
    try:
        conn = sqlite3.connect(db_p, timeout=5.0)
        chk = conn.execute("PRAGMA quick_check(1)").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            return False
        cnt = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        if cnt == 0 and (memory._load_mem_state().get("processed_map") or {}):
            return False
        return True
    except sqlite3.DatabaseError:
        return False
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def digest_log_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_DIGEST_LOG_FILE", "") or os.path.join(mem_dir, "digest_log.ndjson")


def read_digest_log() -> List[dict]:
    """يقرأ سجل إثبات تنفيذ وكيل الذاكرة (digest_log.ndjson — Append-Only)."""
    with memory.MEMORY_LOCK:
        return store.read_json_lines(digest_log_path())


def _append_digest_log(rec: dict) -> bool:
    payload = dict(rec or {})
    payload["v"] = 1
    payload.setdefault("ts", round(time.time(), 3))
    payload.setdefault("date", memory.cairo_date_str())
    with memory.MEMORY_LOCK:
        try:
            store.append_json_line(digest_log_path(), payload, fsync=True, mode=0o600)
            return True
        except OSError as e:
            memory._record_write_error("digest_log.ndjson", e)
            logger.warning("فشل الكتابة في digest_log.ndjson: %s", e)
            return False


def _pick_digest_models() -> List[str]:
    """يختار قائمة موديلات PixVerse لمعالج الذاكرة فقط (order أو random مع تجربة البديل عند الرفض)."""
    raw = getattr(Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra",))
    if isinstance(raw, str):
        models = [m.strip() for m in raw.split(",") if m.strip()]
    else:
        models = [str(m).strip() for m in raw if str(m).strip()]
    if not models:
        models = ["gpt-6.3-astra"]
    mode = str(getattr(Config, "MEMORY_DIGEST_MODEL_MODE", "order") or "order").strip().lower()
    if mode == "random" and len(models) > 1:
        shuffled = list(models)
        random.shuffle(shuffled)
        return shuffled
    return models


_DIGEST_SYSTEM_PROMPT = (
    "أنت وكيل تنظيم وفهرسة الذاكرة الدائمة للمالك (تعمل عبر PixVerse فقط).\n"
    "قرار المالك (2026-12-19): ممنوع حذف أو فلترة أي بيانات شخصية أو عائلية (الأسماء، العلاقات، مين هو مين، التفضيلات، المشاريع).\n"
    "المطلوب: اقرأ المدخل الحالي بدقة (حتى لو كان كلمة أو كلمتين أو ثلاث كلمات!) وأخرج كائن JSON صالح **فقط** بدون أي شرح أو مقدمات، بهذا الشكل الحرفي:\n"
    "{\n"
    '  "status": "ok" أو "noop",\n'
    '  "summary": "ملخص موجز في جملة واحدة",\n'
    '  "topic": "coding|family|friends|education|religion|notes",\n'
    '  "facts": ["ثوابت دائمة فقط: عائلة/أسماء/علاقات/تفضيلات دائمة/قرارات مقفولة/مشاريع ثابتة"],\n'
    '  "glossary_candidates": [{"term": "المصطلح", "reason": "السبب"}],\n'
    '  "suggestions": [{"kind": "prompt|conflict|note", "text": "الوصف"}],\n'
    '  "reason": "سبب قصير يثبت قراءة الفويس (إلزامي خصوصاً لو status=noop)"\n'
    "}\n"
    "قواعد صارمة لمنع تلوث الفهرس:\n"
    "- ممنوع تماماً وضع الأسئلة الزمنية المؤقتة، أو الساعات (مثل 11:50 أو 12:20)، أو الأعطال اللحظية العابرة داخل `facts` — ضعها داخل `suggestions` بنوع `note`.\n"
    "- ممنوع وضع أي عبارة غير مؤكدة سمعياً وتحوي `[؟]` داخل `facts` — انقلها إلى `glossary_candidates` أو `suggestions` مع الحفاظ على النص الأصلي للمراجعة.\n"
    "- لو الفويس مجرد كلمة أو جملة عابرة مفيش فيها حقائق دائمة جديدة: أخرج status='noop' مع summary وreason واضح يثبت إنك قرأت الفويس.\n"
    "- لا تكتب أي نص خارج كائن JSON."
)


# T-69: زيادة على البرومبت، بسويتش MEMORY_FACT_DETAILS_MODE. القواعد اللي فوق زي ما هي
_DIGEST_DETAILS_RULES = (
    "\n\nتفاصيل كل معلومة (تلغي شكل facts اللي فوق):\n"
    '- كل عنصر في `facts` كائن: {"text": "المعلومة", "project": "اسم المشروع", "by": "المالك" أو "شخص تاني" أو "غير واضح", "about": "المعلومة عن مين أو إيه"}.\n'
    "- `project`: واحد من دول بس، حرفياً: {projects}. لو مش واضح من الكلام نفسه اكتبه فاضي، وممنوع التخمين.\n"
    "- `by`: مين اللي قال الكلام. لو المدخل مكالمة أو فيديو أو ناس بتتكلم مع بعضها: اللي مش باين إنه المالك يتكتب «شخص تاني» أو «غير واضح». رأي حد تاني مش قرار المالك.\n"
    "- `glossary_candidates`: اسم أداة أو شخص أو مكان مكتوب غلط أو مش معروف بس. ممنوع الكلام العادي، وممنوع كتابة تانية لاسم معروف (زي 6.3 و6 3).\n"
    "- `conflict`: لما كلام المالك يناقض كلام قديم ليه بس، ويتكتب فيه القديم والجديد. النصايح وملاحظات الأمان نوعها note."
)
_FACT_BY = ("المالك", "شخص تاني", "غير واضح")


def _project_names() -> List[str]:
    try:
        import memory_cards
        return [c["name"] for c in memory_cards.projects()]
    except Exception as e:
        logger.warning("⚠️ memory_digest: أسماء المشاريع: %s", type(e).__name__)
        return []


def _digest_system_prompt() -> str:
    if getattr(Config, "MEMORY_FACT_DETAILS_MODE", "off") != "on":
        return _DIGEST_SYSTEM_PROMPT
    return _DIGEST_SYSTEM_PROMPT + _DIGEST_DETAILS_RULES.replace("{projects}", "، ".join(_project_names()) or "(مفيش)")


def _fact_with_details(item: Any) -> Tuple[str, dict]:
    """(نص المعلومة، تفاصيلها). النص بيتكتب قدامه المشروع، و«كلام شخص تاني» لو مش المالك، عشان أي حد يقراه يعرف."""
    if not isinstance(item, dict):
        return (item, {}) if isinstance(item, str) else ("", {})
    text = " ".join(str(item.get("text") or "").split())
    by = str(item.get("by") or "").strip()
    known = {n.casefold(): n for n in _project_names()}
    info = {
        "project": known.get(str(item.get("project") or "").strip().casefold(), ""),
        "by": by if by in _FACT_BY else "غير واضح",
        "about": " ".join(str(item.get("about") or "").split())[:80],
    }
    tags = [x for x in (info["project"], {"شخص تاني": "كلام شخص تاني", "غير واضح": "المتكلم مش واضح"}.get(info["by"], "")) if x]
    return (f"[{' · '.join(tags)}] {text}" if tags and text else text), info


_ALLOWED_SUGGESTION_KINDS = ("prompt", "conflict", "note")
_TEMP_FACT_RE = re.compile(
    r"(?:\[\s*[؟?]\s*\]|"
    r"الساع[ةه]\s+(?:كانت|دلوقتي|الآن)|"
    r"الوقت\s+(?:دلوقتي|الحالي|المتبقي)|"
    r"توقع\s+التنفيذ|المتوقع\s+الساع[ةه]|"
    r"لا\s+يوجد\s+زر|لا\s+يظهر\s+حالياً|"
    r"يرغب\s+المالك\s+في\s+معرفة|"
    r"يحتاج\s+المالك\s+إلى\s+توضيح|"
    r"[؟?]\s*$)"
)


def _is_temporary_or_uncertain_fact(fact: str) -> bool:
    """حارس حتمي يمنع تسرب العبارات المؤقتة أو المشكوك فيها سمعياً `[؟]` إلى الحقائق الدائمة."""
    return bool(_TEMP_FACT_RE.search(str(fact or "").strip()))


def parse_digest_json(text: str) -> Tuple[Optional[dict], Optional[str]]:
    """
    يفحص مخرج وكيل الذاكرة (Guard صارم): يقبل JSON خالصاً فقط (أو داخل fenced ```json)
    ويطابق الـ schema بالكامل، وينقل أي حقيقة مؤقتة أو تحوي [؟] إلى suggestions تلقائياً.
    """
    raw = str(text or "").strip()
    if not raw:
        return None, "empty_output"
    cleaned = re.sub(r"^```(?:json)?\s*\n?", "", raw, flags=re.I)
    cleaned = re.sub(r"\n?```\s*$", "", cleaned).strip()
    if not (cleaned.startswith("{") and cleaned.endswith("}")):
        return None, "no_json_object"
    try:
        obj = json.loads(cleaned)
    except ValueError as e:
        return None, f"invalid_json: {e}"

    if not isinstance(obj, dict):
        return None, "json_not_object"
    status = str(obj.get("status") or "").strip().lower()
    if status not in ("ok", "noop"):
        return None, f"invalid_status: {status!r}"
    summary = " ".join(str(obj.get("summary") or "").split())
    if not summary:
        return None, "missing_summary"
    reason = " ".join(str(obj.get("reason") or "").split())
    if status == "noop" and not reason:
        return None, "noop_missing_reason"

    facts_raw = obj.get("facts") if obj.get("facts") is not None else []
    if not isinstance(facts_raw, list):
        return None, "facts_not_list"

    gl_raw = obj.get("glossary_candidates") if obj.get("glossary_candidates") is not None else []
    if not isinstance(gl_raw, list):
        return None, "glossary_not_list"
    norm_gl: List[dict] = []
    for item in gl_raw[:10]:
        if isinstance(item, dict):
            term = " ".join(str(item.get("term") or "").split())[:120]
            rsn = " ".join(str(item.get("reason") or "").split())[:120]
            if term:
                norm_gl.append({"term": term, "reason": rsn})
        elif isinstance(item, str) and item.strip():
            norm_gl.append({"term": " ".join(item.split())[:120], "reason": ""})

    sg_raw = obj.get("suggestions") if obj.get("suggestions") is not None else []
    if not isinstance(sg_raw, list):
        return None, "suggestions_not_list"
    norm_sg: List[dict] = []
    for item in sg_raw[:10]:
        if isinstance(item, dict):
            sk = str(item.get("kind") or "note").strip().lower()
            if sk not in _ALLOWED_SUGGESTION_KINDS:
                sk = "note"
            st = " ".join(str(item.get("text") or "").split())[:300]
            if st:
                norm_sg.append({"kind": sk, "text": st})
        elif isinstance(item, str) and item.strip():
            norm_sg.append({"kind": "note", "text": " ".join(item.split())[:300]})

    # حارس حتمي: الحقائق الدائمة فقط في facts، والمؤقت أو [؟] يُنقل بدون حذف إلى suggestions
    norm_facts: List[str] = []
    fact_details: Dict[str, dict] = {}
    for x in facts_raw[:15]:
        x, info = _fact_with_details(x)
        if not x.strip():
            continue
        f_clean = " ".join(x.split())[:300]
        if _is_temporary_or_uncertain_fact(f_clean):
            norm_sg.append({"kind": "note", "text": f"[مؤقت/غير مؤكد] {f_clean}"[:300]})
        else:
            norm_facts.append(f_clean)
            if info:
                fact_details[f_clean] = info

    raw_topic = str(obj.get("topic") or "notes").strip().lower()
    allowed_topics = tuple(getattr(memory, "DEFAULT_TOPICS", ("coding", "family", "friends", "education", "religion", "notes")))
    topic = raw_topic if raw_topic in allowed_topics else "notes"
    return {
        "status": status,
        "summary": summary[:400],
        "topic": topic,
        "facts": norm_facts,
        "fact_details": fact_details,
        "glossary_candidates": norm_gl,
        "suggestions": norm_sg[:15],
        "reason": reason[:200],
    }, None


def _default_pixverse_digest_caller(model: str, system_prompt: str, user_prompt: str, *, queue: str = "", timeout_s: Optional[float] = None) -> Tuple[Optional[str], str, float, Optional[str]]:
    """يستدعي PixVerse **فقط** عبر LocalCliDriver (لا شلبي ولا Flash أبداً)."""
    cmd = str(getattr(Config, "PIXVERSE_POLISH_CMD", "") or "").strip()
    if not cmd:
        return None, model, 0.0, "pixverse_not_configured"
    import importlib
    engines = importlib.import_module("engines")
    timeout_s = float(timeout_s or getattr(Config, "MEMORY_DIGEST_TIMEOUT_SEC", 180.0) or 180.0)
    res = engines.LocalCliDriver().complete(
        "pixverse",
        {
            "command": cmd,
            "model": model,
            "timeout_s": timeout_s,
            "input_format": "stdin_delimited",
            "queue": "pixverse",
            **({"queue": queue} if queue else {}),
        },
        system_prompt,
        user_prompt,
        priority=False,
    )
    if res.ok:
        return res.text, (res.model or model), float(res.elapsed_s or 0.0), None
    return None, (res.model or model), float(res.elapsed_s or 0.0), (res.error or "pixverse_empty")


def _collect_eligible_jobs() -> List[Tuple[str, str, str, str, str]]:
    """يجمع جميع المدخلات المؤهلة الفريدة من MEMORY_IMPORT.md ثم ALL.md (بترتيب الأقدم ➔ الأحدث)."""
    jobs: List[Tuple[str, str, str, str, str]] = []
    imp_path = memory.memory_import_path()
    if os.path.isfile(imp_path):
        try:
            with open(imp_path, "r", encoding="utf-8", errors="ignore") as f:
                imp_txt = f.read().strip()
            if imp_txt:
                jobs.append(("import:MEMORY_IMPORT.md", imp_txt, "import", "memory/MEMORY_IMPORT.md", memory.cairo_date_str()))
        except OSError:
            pass
    for entry_id, date_s, body in _scan_all_md_entries():
        jobs.append((entry_id, body, "voice", "transcripts/ALL.md", date_s))
    return jobs


def _entry_sha1(body: str) -> str:
    return hashlib.sha1(str(body or "").strip().encode("utf-8")).hexdigest()[:16]


def _sync_digested_map_from_log(jobs: Optional[List[Tuple[str, str, str, str, str]]] = None) -> Dict[str, str]:
    """
    يبني/يهاجر digested_map بأمان من سجل الإثبات الدائم digest_log.ndjson (فقط status ∈ {applied, noop}).
    يعتمد content_sha1 المحفوظ في السجل إن وُجد، أو يطابق مع السجل الحالي في jobs كترحيل لمرة واحدة فقط.
    """
    job_sha = {eid: _entry_sha1(body) for eid, body, *_ in (jobs or [])}
    with memory.MEMORY_LOCK:
        st = memory._load_mem_state()
        dmap = st.get("digested_map")
        if not isinstance(dmap, dict):
            dmap = {}
        changed = False
        for rec in store.read_json_lines(digest_log_path()):
            if not isinstance(rec, dict):
                continue
            if rec.get("status") not in ("applied", "noop"):
                continue
            eid = str(rec.get("entry_id") or "")
            if not eid:
                continue
            r_sha = str(rec.get("content_sha1") or "")
            if r_sha:
                if dmap.get(eid) != r_sha:
                    dmap[eid] = r_sha
                    changed = True
            elif eid not in dmap and eid in job_sha:
                # ترحيل آمن للسجلات القديمة قبل حقل content_sha1 حتى لا يُعاد استهلاك الـ 4 فويسات الأولى
                dmap[eid] = job_sha[eid]
                changed = True
        if changed:
            st["digested_map"] = dmap
            memory._save_mem_state(st)
        return dict(dmap)


def _record_digested(entry_id: str, expected_sha1: str) -> bool:
    """يحدّث digested_map ذرياً بعد نجاح كتابة digest_log.ndjson فقط مع التحقق من عدم تغيّر البصمة."""
    with memory.MEMORY_LOCK:
        st = memory._load_mem_state()
        dmap = st.get("digested_map")
        if not isinstance(dmap, dict):
            dmap = {}
        dmap[entry_id] = expected_sha1
        st["digested_map"] = dmap
        memory._save_mem_state(st)
        return True


def _select_backfill_batch(pending: List[Tuple[str, str, str, str, str]], batch_size: int) -> List[Tuple[str, str, str, str, str]]:
    """
    اختيار دفعة متوازنة تمنع تجويع الأقدم (Opus 5.5 + Carbon 4 ج10):
    نصف الدفعة تقريباً من الأحدث + النصف الباقي من الأقدم حتى تتغطى ALL.md بالكامل.
    """
    cap = max(1, int(batch_size or 5))
    if len(pending) <= cap:
        return list(reversed(pending))
    new_quota = (cap + 1) // 2
    old_quota = cap - new_quota
    chosen: List[Tuple[str, str, str, str, str]] = []
    seen = set()
    # الأحدث أولاً
    for item in reversed(pending):
        if len(chosen) >= new_quota:
            break
        if item[0] not in seen:
            seen.add(item[0])
            chosen.append(item)
    # ثم الأقدم حتى لا يُنسى أي فويس قديم
    for item in pending:
        if len(chosen) >= new_quota + old_quota:
            break
        if item[0] not in seen:
            seen.add(item[0])
            chosen.append(item)
    return chosen


def coverage_stats(jobs: Optional[List[Tuple[str, str, str, str, str]]] = None) -> dict:
    """إحصاءات التغطية الموحّدة بين ALL.md وMEMORY_IMPORT.md: مفهرس بحثياً vs مُتعلَّم منه بالـ AI."""
    if jobs is None:
        jobs = _collect_eligible_jobs()
    st = memory._load_mem_state()
    pmap = st.get("processed_map") if isinstance(st.get("processed_map"), dict) else {}
    dmap = _sync_digested_map_from_log(jobs)
    total = len(jobs)
    digested = sum(1 for eid, body, *_ in jobs if dmap.get(eid) == _entry_sha1(body))
    indexed = sum(1 for eid, body, *_ in jobs if pmap.get(eid) == _entry_sha1(body))
    return {
        "total": total,
        "digested": digested,
        "pending": max(0, total - digested),
        "indexed": indexed,
    }


_POOL_EXHAUSTED_MARKERS = ("no eligible account", "لا توجد حسابات")
_CONTENT_FILTER_MARKERS = ("500063", "sensitive information", "contains sensitive", "content_policy")


def _is_pool_exhausted_error(err: object) -> bool:
    s = str(err or "").lower()
    return any(m in s for m in _POOL_EXHAUSTED_MARKERS)


def _is_content_filter_error(err: object) -> bool:
    """يرصد رفض فلتر المحتوى من بوابة PixVerse (مثل err=500063) الذي يتكرر بنفس النص على كل الحسابات والموديلات."""
    s = str(err or "").lower()
    return any(m in s for m in _CONTENT_FILTER_MARKERS)


def next_pixverse_reset_cairo_str(now_utc: Optional[float] = None) -> str:
    """يرجع موعد التصفير اليومي القادم لحسابات PixVerse (00:05 UTC) بصيغة HH:MM بتوقيت القاهرة."""
    import datetime as _dt
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(str(getattr(Config, "DISPLAY_TZ", "Africa/Cairo") or "Africa/Cairo"))
    except Exception:
        tz = _dt.timezone(_dt.timedelta(hours=2))
    now = _dt.datetime.fromtimestamp(now_utc, tz=_dt.timezone.utc) if now_utc is not None else _dt.datetime.now(_dt.timezone.utc)
    reset_utc = now.replace(hour=0, minute=5, second=0, microsecond=0)
    if now >= reset_utc:
        reset_utc = reset_utc + _dt.timedelta(days=1)
    return reset_utc.astimezone(tz).strftime("%H:%M")


def _evaluate_handoff_alert(cov: dict) -> Optional[dict]:
    """
    يراقب اقتراب انتهاء مراجعة الجولة الأولى (gpt-6.3-astra):
    - عند pending <= WARN_FROM (افتراضي 50): يرسل تنبيهاً كل WARN_STEP (افتراضي 5) بدون تكرار.
    - عند pending == 0 (مع total > 0): يرسل رسالة اكتمال نهائية تذكّر المالك بمراجعة المخرجات
      وكلام الوكيل قبل بدء جولة Claude Fable 5.2 (بدون أي تحويل تلقائي وبدون أوامر!).
    """
    total = int((cov or {}).get("total") or 0)
    pending = int((cov or {}).get("pending") or 0)
    digested = int((cov or {}).get("digested") or 0)
    if total <= 0:
        return None
    warn_from = max(0, int(getattr(Config, "MEMORY_HANDOFF_WARN_FROM", 50) or 0))
    warn_step = max(1, int(getattr(Config, "MEMORY_HANDOFF_WARN_STEP", 5) or 5))
    target_model = str(getattr(Config, "MEMORY_HANDOFF_TARGET_MODEL", "claude-fable-5-2") or "claude-fable-5-2").strip()
    if warn_from <= 0:
        return None

    with memory.MEMORY_LOCK:
        st = memory._load_mem_state()
        last_ms = st.get("handoff_last_milestone")
        done_sent = bool(st.get("handoff_done_sent"))

        if pending == 0:
            if done_sent:
                return None
            st["handoff_done_sent"] = True
            st["handoff_last_milestone"] = 0
            memory._save_mem_state(st)
            return {
                "kind": "completed",
                "total": total,
                "digested": digested,
                "pending": 0,
                "target_model": target_model,
            }

        # لو وصلت فويسات جديدة بعد الاكتمال، نعيد التسلح لدورة الاكتمال القادمة
        changed = False
        if done_sent:
            st["handoff_done_sent"] = False
            changed = True

        if pending <= warn_from:
            # مثال: step=5 -> bucket(50)=50, bucket(49)=50, bucket(45)=45, bucket(44)=45 ...
            bucket = ((pending + warn_step - 1) // warn_step) * warn_step
            if last_ms is None or bucket < int(last_ms):
                st["handoff_last_milestone"] = bucket
                memory._save_mem_state(st)
                return {
                    "kind": "countdown",
                    "milestone": bucket,
                    "total": total,
                    "digested": digested,
                    "pending": pending,
                    "target_model": target_model,
                }
        elif last_ms is not None and pending > warn_from + warn_step:
            st["handoff_last_milestone"] = None
            changed = True

        if changed:
            memory._save_mem_state(st)
    return None


def _format_handoff_alert(alert: Optional[dict]) -> str:
    if not alert:
        return ""
    target = str(alert.get("target_model") or "claude-fable-5-2")
    total = int(alert.get("total") or 0)
    digested = int(alert.get("digested") or 0)
    pending = int(alert.get("pending") or 0)
    if alert.get("kind") == "completed":
        return (
            f"🏁 خلاص! الجولة الأولى خلصت بالكامل ({digested}/{total}).\n"
            f"⏸️ مفيش تحويل تلقائي — كلّم الوكيل الأول عشان نراجع سوا "
            f"(suggestions.md · glossary_candidates.md · digest_log.ndjson · events.ndjson) "
            f"ونتعلم من اللي حصل قبل ما نبدأ جولة {target}."
        )
    if alert.get("kind") == "countdown":
        return (
            f"⏳ اقتراب انتهاء الجولة الأولى: باقي {pending} مدخل ({digested}/{total}) "
            f"— جهّز نفسك نراجع سوا مع الوكيل قبل الانتقال لـ {target}."
        )
    return ""


def format_digest_notification(res: dict) -> str:
    """يبني رسالة تليجرام واضحة ومختصرة لدورة معالج الذاكرة (مع تنبيهات العد التنازلي والاكتمال لـ Fable)."""
    cov = res.get("coverage") or {}
    cov_s = f"{cov.get('digested', 0)}/{cov.get('total', 0)} (متبقٍ {cov.get('pending', 0)})" if cov else "?"
    processed = int(res.get("processed") or 0)
    failed = int(res.get("failed") or 0)
    handoff_txt = _format_handoff_alert(res.get("handoff_alert"))
    extra = f"\n\n{handoff_txt}" if handoff_txt else ""
    if res.get("pool_exhausted"):
        reset_hm = next_pixverse_reset_cairo_str()
        part = f" · عولجت {processed}" if processed else ""
        return (
            f"⏸️ دورة الذاكرة: حسابات PixVerse خلصت (في التبريد حتى {reset_hm} القاهرة){part}\n"
            f"📊 التغطية: {cov_s}"
            + extra
        )
    models_s = ",".join(dict.fromkeys(res.get("models_used") or [])) or "—"
    blocked = int(res.get("blocked") or 0)
    return (
        f"🧭 دورة الذاكرة ({models_s}): راجعت {processed}"
        + (f" · محجوب محتوى {blocked}" if blocked else "")
        + (f" · فشل {failed}" if failed else "")
        + f"\n📊 التغطية: {cov_s}"
        + extra
    )


def _process_entry_with_pixverse(
    entry_id: str,
    body: str,
    *,
    kind: str,
    source_path: str,
    date_s: str,
    pixverse_fn: Optional[Callable[[str, str, str], Tuple[Optional[str], str, float, Optional[str]]]] = None,
    force: bool = False,
    rebuild_index: bool = True,
) -> dict:
    """
    يعالج مدخلاً واحداً عبر PixVerse فقط مع:
    - التبديل بين الموديلات (Astra 6.3 ↔ Fable 5.2 أو عشوائي) عند الرفض أو الخطأ أو المخرج غير الصالح.
    - إثبات التنفيذ الفعلي على القرص في digest_log.ndjson + events.ndjson.
    - تحديث digested_map **فقط** بعد كتابة إثبات applied/noop في digest_log.ndjson.
    """
    clean_body = str(body or "").strip()
    if not entry_id or not clean_body:
        return {"ok": False, "skipped": True, "reason": "empty"}
    sha1 = _entry_sha1(clean_body)

    if not force:
        with memory.MEMORY_LOCK:
            dmap = (memory._load_mem_state().get("digested_map") or {})
            if isinstance(dmap, dict) and dmap.get(entry_id) == sha1:
                return {"ok": True, "skipped": True, "entry_id": entry_id, "content_sha1": sha1}

    caller = pixverse_fn or _default_pixverse_digest_caller
    models = _pick_digest_models()
    details_on = getattr(Config, "MEMORY_FACT_DETAILS_MODE", "off") == "on"
    user_payload = (
        f"معرّف المدخل: {entry_id}\n"
        f"التاريخ: {date_s}\n"
        f"المصدر: {source_path}\n\n"
        f"نص المدخل:\n{clean_body[:16000]}"
    )

    last_err = "no_models"
    attempts = 0
    pool_exhausted = False
    content_blocked = False
    all_refused = True
    for model in models:
        attempts += 1
        nxt = "تبديل للموديل التالي" if attempts < len(models) else "بلا موديل بديل"
        t0 = time.monotonic()
        try:
            raw_out, confirmed_model, reported_elapsed, err = caller(model, _digest_system_prompt(), user_payload)
        except Exception as e:
            raw_out, confirmed_model, reported_elapsed, err = None, model, time.monotonic() - t0, f"{type(e).__name__}: {e}"
        el = float(reported_elapsed or (time.monotonic() - t0))
        eff_model = str(confirmed_model or model)

        if err or not raw_out:
            all_refused = False
            last_err = str(err or "empty_response")[:160]
            _append_digest_log({
                "entry_id": entry_id,
                "content_sha1": sha1,
                "model": eff_model,
                "elapsed_s": round(el, 2),
                "attempt": attempts,
                "status": "error",
                "error": last_err,
                "written_to": [],
            })
            if _is_pool_exhausted_error(last_err):
                pool_exhausted = True
                logger.info("⏸️ memory_digest: [%s] · %s · %.1fث · نفدت حسابات PixVerse — إيقاف فوري للدورة", entry_id[:12], eff_model, el)
                break
            if _is_content_filter_error(last_err):
                content_blocked = True
                logger.info("🛡️ memory_digest: [%s] · %s · %.1fث · رفض محتوى PixVerse (500063) — فهرسة بحثية وتخطي بلا تكرار", entry_id[:12], eff_model, el)
                break
            logger.info("⚠️ memory_digest: [%s] · %s · %.1fث · error=%s — %s", entry_id[:12], eff_model, el, last_err[:60], nxt)
            continue

        if guards.is_refusal_text(raw_out):
            last_err = "safety_refusal"
            _append_digest_log({
                "entry_id": entry_id,
                "content_sha1": sha1,
                "model": eff_model,
                "elapsed_s": round(el, 2),
                "attempt": attempts,
                "status": "refusal",
                "reason": "كشف رفض فلتر أمان — إعادة بموديل بديل",
                "written_to": [],
            })
            logger.info("🛡️ memory_digest: [%s] · %s · %.1fث · refusal — %s", entry_id[:12], eff_model, el, nxt)
            continue

        all_refused = False

        parsed, parse_err = parse_digest_json(raw_out)
        if parse_err or not parsed:
            last_err = str(parse_err or "invalid_output")[:120]
            _append_digest_log({
                "entry_id": entry_id,
                "content_sha1": sha1,
                "model": eff_model,
                "elapsed_s": round(el, 2),
                "attempt": attempts,
                "status": "invalid_output",
                "error": last_err,
                "written_to": [],
            })
            logger.info("⚠️ memory_digest: [%s] · %s · %.1fث · invalid_output=%s — %s", entry_id[:12], eff_model, el, last_err, nxt)
            continue

        # نجاح التحقق! الالتزام بالمدخل الأساسي أولاً (commit_entry) قبل كتابة الحقائق/المرشحات لمنع الآثار الجزئية
        topic = parsed["topic"]
        commit_res = commit_entry(
            entry_id,
            clean_body,
            kind=kind,
            source_path=source_path,
            topic=topic,
            date=date_s,
            force=force,
            skip_index_rebuild=not rebuild_index,
        )
        if not commit_res.get("ok"):
            last_err = "commit_failed"
            _append_digest_log({
                "entry_id": entry_id,
                "content_sha1": sha1,
                "model": eff_model,
                "elapsed_s": round(el, 2),
                "attempt": attempts,
                "status": "error",
                "error": "commit_failed",
                "written_to": [],
            })
            return {"ok": False, "skipped": False, "entry_id": entry_id, "error": "commit_failed", "model": eff_model}

        written_to: List[str] = ["events.ndjson", "memory_fts.db"]
        facts_written = 0
        gl_written = 0
        sg_written = 0

        for fact in parsed["facts"]:
            ev_f = memory.append_event(
                "digest_fact",
                fact,
                source_entry_id=entry_id,
                status="active",
                topic=topic,
                extra={"model": eff_model, "source_path": source_path, **({"voice_date": date_s, **parsed["fact_details"].get(fact, {})} if details_on else {})},
            )
            if not ev_f.get("duplicate"):
                facts_written += 1

        if facts_written:
            written_to.append("events.ndjson#digest_fact")
        for item in parsed["glossary_candidates"]:
            if memory.append_glossary_candidate(item["term"], clean_body[:120], source_entry_id=entry_id, reason=item["reason"]):
                gl_written += 1
        if gl_written:
            written_to.append("glossary_candidates.md")

        for item in parsed["suggestions"]:
            if memory.append_suggestion(item["kind"], item["text"], source_entry_id=entry_id):
                sg_written += 1
        if sg_written:
            written_to.append("suggestions.md")
            try:                                                # موعد حرج جوه الاقتراحات: يتسجل هنا، والإرسال من main (T-242)
                import deadline_alerts
                deadline_alerts.note([x["text"] for x in parsed["suggestions"]], deadline_alerts.voice_time(date_s), entry_id)
            except Exception as e:
                logger.warning("⚠️ deadline: %s", type(e).__name__)

        if parsed["status"] == "noop":
            memory.append_event(
                "voice_reviewed",
                parsed["summary"],
                source_entry_id=entry_id,
                content_sha1=sha1,
                status="noop",
                topic=topic,
                extra={"model": eff_model, "reason": parsed["reason"]},
            )
            written_to.append("events.ndjson#voice_reviewed")

        # إعادة بناء MEMORY_INDEX.md لتضمين digest_fact والعدادات المحدثة فوراً (أو مؤجلة لنهاية الدورة)
        if rebuild_index:
            if not rebuild_memory_index():
                return {"ok": False, "skipped": False, "entry_id": entry_id, "error": "index_rebuild_failed", "model": eff_model}
            written_to.append("MEMORY_INDEX.md")
        else:
            written_to.append("MEMORY_INDEX.md(deferred)")

        proof_status = "noop" if (parsed["status"] == "noop" and facts_written == 0 and gl_written == 0 and sg_written == 0) else "applied"
        proof_ok = _append_digest_log({
            "entry_id": entry_id,
            "content_sha1": sha1,
            "model": eff_model,
            "elapsed_s": round(el, 2),
            "attempt": attempts,
            "status": proof_status,
            "topic": topic,
            "facts_count": facts_written,
            "glossary_count": gl_written,
            "suggestions_count": sg_written,
            "reason": parsed["reason"] or parsed["summary"][:120],
            "written_to": written_to,
        })
        if not proof_ok:
            return {"ok": False, "skipped": False, "entry_id": entry_id, "error": "digest_log_write_failed", "model": eff_model}

        # تحديث digested_map بعد كتابة الإثبات الدائم فقط (ج10: Fable + Opus + Carbon)
        _record_digested(entry_id, sha1)
        logger.info(
            "🧭 memory_digest: [%s] · model=%s · %.1fث · status=%s · كتب في: %s (حقائق=%d, قاموس=%d, اقتراحات=%d)",
            entry_id[:12], eff_model, el, proof_status, ", ".join(written_to), facts_written, gl_written, sg_written,
        )
        return {
            "ok": True,
            "skipped": False,
            "entry_id": entry_id,
            "model": eff_model,
            "elapsed_s": round(el, 2),
            "status": proof_status,
            "written_to": written_to,
            "facts_count": facts_written,
            "glossary_count": gl_written,
            "suggestions_count": sg_written,
        }

    # رفض محتوى دائم من بوابة PixVerse (500063) أو رفض كل الموديلات -> نحفظه في الفهرس البحثي + ملاحظة مراجعة ونعلّمه لتفادي التكرار اللانهائي
    if content_blocked or (attempts > 0 and all_refused):
        written_blk: List[str] = []
        commit_blk = commit_entry(
            entry_id,
            clean_body,
            kind=kind,
            source_path=source_path,
            topic="notes",
            date=date_s,
            force=force,
            skip_index_rebuild=not rebuild_index,
        )
        if not commit_blk.get("ok"):
            return {"ok": False, "skipped": False, "entry_id": entry_id, "error": "commit_failed", "attempts": attempts, "pool_exhausted": False}
        written_blk.extend(["events.ndjson", "memory_fts.db"])
        memory.append_event(
            "voice_reviewed",
            clean_body[:160],
            source_entry_id=entry_id,
            content_sha1=sha1,
            status="blocked_content",
            topic="notes",
            extra={"reason": last_err},
        )
        written_blk.append("events.ndjson#voice_reviewed")
        if memory.append_suggestion(
            "note",
            f"المدخل [{entry_id[:12]}] توقف بفلتر محتوى PixVerse ({last_err[:100]}) — محفوظ في الفهرس البحثي بالكامل ولم يُعاد تكراره.",
            source_entry_id=entry_id,
            status="pending",
        ):
            written_blk.append("suggestions.md")
        if rebuild_index:
            rebuild_memory_index()
            written_blk.append("MEMORY_INDEX.md")
        else:
            written_blk.append("MEMORY_INDEX.md(deferred)")
        _append_digest_log({
            "entry_id": entry_id,
            "content_sha1": sha1,
            "model": eff_model if attempts else "pixverse",
            "elapsed_s": 0.0,
            "attempt": attempts,
            "status": "blocked_content",
            "error": last_err,
            "written_to": written_blk,
        })
        _record_digested(entry_id, sha1)
        return {
            "ok": True,
            "skipped": False,
            "content_blocked": True,
            "entry_id": entry_id,
            "model": eff_model if attempts else "pixverse",
            "status": "blocked_content",
            "written_to": written_blk,
        }

    # فشل كل موديلات PixVerse -> لا نلمس digested_map لكي يعاد نفس الفويس في الدورة التالية
    if pool_exhausted:
        return {"ok": False, "skipped": False, "entry_id": entry_id, "error": last_err, "attempts": attempts, "pool_exhausted": True}
    memory._record_write_error(f"digest:{entry_id[:12]}", RuntimeError(last_err))
    logger.warning("⚠️ memory_digest: فشل [%s] بعد %d محاولات PixVerse (%s) — سيعاد لاحقاً", entry_id[:12], attempts, last_err)
    return {"ok": False, "skipped": False, "entry_id": entry_id, "error": last_err, "attempts": attempts, "pool_exhausted": False}


def digest_new_entries(
    max_items: Optional[int] = None,
    *,
    pixverse_fn: Optional[Callable[[str, str, str], Tuple[Optional[str], str, float, Optional[str]]]] = None,
    require_llm: Optional[bool] = None,
) -> dict:
    """
    دورة التنظيم الخلفي الهادئة (تُستدعى من _idle_loop فقط وقت الخمول):
    - تفهرس بحثياً أي مدخل جديد/تالف (0 كوتا) عبر processed_map.
    - تراجع بالذكاء عبر **PixVerse فقط** (Astra 6.3 ↔ Fable 5.2) باستخدام `digested_map` المنفصل
      ودفعة Backfill متوازنة (الأحدث + الأقدم) حتى تُغطى ALL.md وMEMORY_IMPORT.md بالكامل.
    """
    global _digest_running
    with _digest_guard:
        if _digest_running:
            return {"ok": True, "skipped": True, "reason": "already_running", "processed": 0, "failed": 0}
        _digest_running = True

    in_pytest = ("PYTEST_CURRENT_TEST" in os.environ)
    if require_llm is None:
        use_pixverse = bool(
            pixverse_fn is not None
            or (
                str(getattr(Config, "PIXVERSE_POLISH_CMD", "") or "").strip()
                and (not in_pytest or getattr(Config, "MEMORY_DIGEST_ALLOW_IN_TESTS", False))
            )
        )
    else:
        use_pixverse = bool(require_llm)

    batch_limit = int(max_items if max_items is not None else getattr(Config, "MEMORY_DIGEST_BACKFILL_BATCH", 5) or 5)
    processed = 0
    failed = 0
    blocked = 0
    llm_calls = 0
    pool_exhausted = False
    models_used: List[str] = []
    try:
        # 1. جمع جميع المدخلات المؤهلة من ALL.md وMEMORY_IMPORT.md
        jobs = _collect_eligible_jobs()

        # 2. إصلاح ذاتي للفهرس البحثي فقط (0 كوتا) لو فُقد أو تلف DB أو MEMORY_INDEX.md
        db_ok_before = _db_healthy_for_digest()
        if not db_ok_before and os.path.isfile(fts_db_path()):
            store.quarantine_corrupt(fts_db_path())
        force_rebuild = (not db_ok_before) or (not os.path.isfile(memory.memory_index_path()))

        if force_rebuild or not use_pixverse:
            rebuilt_any = False
            for entry_id, body, kind, source_path, date_s in jobs:
                if not force_rebuild and processed >= (max_items or 50):
                    break
                res = commit_entry(
                    entry_id, body, kind=kind, source_path=source_path,
                    topic="notes", date=date_s, force=force_rebuild,
                    skip_index_rebuild=True,
                )
                if not res.get("ok"):
                    failed += 1
                elif not res.get("skipped"):
                    rebuilt_any = True
                    if not use_pixverse:
                        processed += 1
            if (force_rebuild or rebuilt_any) and not use_pixverse:
                if not rebuild_memory_index(jobs=jobs):
                    failed += 1

        # 3. مسار PixVerse الذكي عبر digested_map المنفصل (Backfill آمن: الجديد + الأقدم!)
        if use_pixverse:
            dmap = _sync_digested_map_from_log(jobs)
            pending_ai = [j for j in jobs if dmap.get(j[0]) != _entry_sha1(j[1])]
            batch = _select_backfill_batch(pending_ai, batch_limit)
            for entry_id, body, kind, source_path, date_s in batch:
                res = _process_entry_with_pixverse(
                    entry_id,
                    body,
                    kind=kind,
                    source_path=source_path,
                    date_s=date_s,
                    pixverse_fn=pixverse_fn,
                    force=False,
                    rebuild_index=False,
                )
                if not res.get("skipped"):
                    llm_calls += 1
                    if res.get("ok") and res.get("model"):
                        models_used.append(res["model"])
                if not res.get("ok"):
                    failed += 1
                    if res.get("pool_exhausted"):
                        pool_exhausted = True
                        break
                elif not res.get("skipped"):
                    if res.get("content_blocked"):
                        blocked += 1
                    else:
                        processed += 1
                _trim_memory()

        # 4. إعادة بناء MEMORY_INDEX.md مرة واحدة فقط في نهاية الدورة (تمرير jobs لمنع إعادة مسح ALL.md)
        if (not os.path.isfile(memory.memory_index_path()) and os.path.isfile(memory.events_path())) or (use_pixverse and (processed > 0 or blocked > 0)):
            if not rebuild_memory_index(jobs=jobs):
                failed += 1

        cov = coverage_stats(jobs=jobs)
        handoff_alert = _evaluate_handoff_alert(cov) if use_pixverse else None
        return {
            "ok": failed == 0,
            "skipped": processed == 0 and failed == 0 and blocked == 0 and not handoff_alert,
            "processed": processed,
            "failed": failed,
            "blocked": blocked,
            "pool_exhausted": pool_exhausted,
            "rebuilt": force_rebuild,
            "llm_calls": llm_calls,
            "models_used": models_used,
            "coverage": cov,
            "handoff_alert": handoff_alert,
        }
    except Exception as e:
        memory._record_write_error("digest_new_entries", e)
        logger.warning("⚠️ digest_new_entries error: %s", e)
        return {"ok": False, "error": str(e), "processed": processed, "failed": failed + 1}
    finally:
        with _digest_guard:
            _digest_running = False
        if use_pixverse and (processed > 0 or blocked > 0):
            try:
                if not os.path.isfile(memory.memory_index_path()):
                    rebuild_memory_index()
            except Exception:
                pass
        _trim_memory()
