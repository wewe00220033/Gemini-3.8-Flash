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

import hashlib
import logging
import os
import re
import sqlite3
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from config import Config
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


def _open_db(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = db_path or fts_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0)
    conn.execute("PRAGMA journal_mode=TRUNCATE")
    conn.execute("PRAGMA synchronous=NORMAL")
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


def build_memory_index_text(max_lines: Optional[int] = None, max_chars: Optional[int] = None) -> str:
    """يبني نص MEMORY_INDEX.md المشتق من المصادر الدائمة (بدون حذف القديم، وبدون فلترة العائلة/الشخصي)."""
    m_lines = int(max_lines if max_lines is not None else getattr(Config, "MEMORY_INDEX_MAX_LINES", 300) or 300)
    m_chars = int(max_chars if max_chars is not None else getattr(Config, "MEMORY_INDEX_MAX_CHARS", 14000) or 14000)

    events = memory.read_events()
    explicit_items: List[dict] = []
    recent_voices: List[dict] = []
    pending_deltas: List[dict] = []
    seen_explicit = set()
    seen_voice = set()

    for ev in reversed(events):
        if not isinstance(ev, dict):
            continue
        k = ev.get("kind")
        txt = " ".join(str(ev.get("text") or "").split())
        if not txt:
            continue
        d = ev.get("date") or ""
        eid = ev.get("source_entry_id") or ev.get("event_id") or ""
        if k == "explicit_memory" and eid not in seen_explicit:
            seen_explicit.add(eid)
            explicit_items.append({"date": d, "topic": ev.get("topic") or "notes", "text": txt[:260], "id": eid})
        elif k == "profile_delta" and ev.get("status") == "pending":
            pending_deltas.append({"date": d, "text": txt[:220], "id": ev.get("event_id") or ""})
        elif k in ("voice", "import") and eid not in seen_voice:
            seen_voice.add(eid)
            recent_voices.append({"date": d, "topic": ev.get("topic") or "notes", "text": txt[:200], "id": eid})

    lines: List[str] = [
        "# 🧭 فهرس الذاكرة الحي (`MEMORY_INDEX.md` — مشتق من السجل الدائم)",
        f"- آخر تحديث: `{memory.cairo_date_str()}` · إجمالي الأحداث: `{len(events)}` · جميع البيانات الشخصية والعائلية مضمّنة بدون فلترة.",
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


def rebuild_memory_index() -> Optional[str]:
    """يعيد بناء DATA_DIR/memory/MEMORY_INDEX.md ذرياً تحت MEMORY_LOCK."""
    path = memory.memory_index_path()
    with memory.MEMORY_LOCK:
        text = build_memory_index_text()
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
        idx_path = rebuild_memory_index()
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


def _scan_all_md_entries() -> List[Tuple[str, str, str]]:
    """يقرأ مدخلات ALL.md كـ (entry_id, date_str, body_text) دون الاعتماد على all_md_offset."""
    import archive
    path = archive.all_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            data = f.read()
    except OSError:
        return []

    parts = archive._ENTRY_RE.split(data)
    all_ads: dict = {}
    parsed = []
    for p in parts[1:]:
        ent, eid, ads = archive._parse_block_with_addenda(archive._ENTRY_MARK + p)
        parsed.append((ent, eid))
        for tid, fields in ads.items():
            b = all_ads.setdefault(tid, {})
            for k, v in fields.items():
                if v and not b.get(k):
                    b[k] = v

    out: List[Tuple[str, str, str]] = []
    for ent, eid in parsed:
        merged = archive._merge_addenda_into_entry(dict(ent), eid, all_ads)
        body = (merged.get("polished") or merged.get("raw") or "").strip()
        if not body:
            continue
        meta = str(merged.get("meta") or "")
        date_m = re.match(r"(\d{4}-\d{2}-\d{2})", meta)
        date_s = date_m.group(1) if date_m else memory.cairo_date_str()
        stable_id = eid or ("all:" + hashlib.sha1(f"{meta}\n{merged.get('raw','')}".encode("utf-8")).hexdigest()[:12])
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


def digest_new_entries(max_items: int = 50) -> dict:
    """
    دورة التنظيم الخلفي الهادئة (تُستدعى من _idle_loop فقط وقت الخمول):
    - لا تستهلك أي LLM إطلاقاً إذا لم يوجد مدخل جديد أو متغير (عبر processed_map[entry_id]=content_sha1).
    - تفهرس الجديد من ALL.md وMEMORY_IMPORT.md وتصلح نفسها لو فُقد/تلف DB أو MEMORY_INDEX.md.
    """
    global _digest_running
    with _digest_guard:
        if _digest_running:
            return {"ok": True, "skipped": True, "reason": "already_running", "processed": 0, "failed": 0}
        _digest_running = True

    processed = 0
    failed = 0
    try:
        # إصلاح ذاتي لو فُقد أو تلف ملف SQLite DB أو MEMORY_INDEX.md بعد حفظ processed_map (مراجعتا Carbon 4 و Fable 5.2)
        db_ok_before = _db_healthy_for_digest()
        if not db_ok_before and os.path.isfile(fts_db_path()):
            store.quarantine_corrupt(fts_db_path())
        force_rebuild = (not db_ok_before) or (not os.path.isfile(memory.memory_index_path()))

        # 1. MEMORY_IMPORT.md (إن وُجد)
        imp_path = memory.memory_import_path()
        if os.path.isfile(imp_path):
            try:
                with open(imp_path, "r", encoding="utf-8", errors="ignore") as f:
                    imp_txt = f.read().strip()
                if imp_txt:
                    res = commit_entry(
                        "import:MEMORY_IMPORT.md",
                        imp_txt,
                        kind="import",
                        source_path="memory/MEMORY_IMPORT.md",
                        topic="notes",
                        force=force_rebuild,
                    )
                    if not res.get("ok"):
                        failed += 1
                    elif not res.get("skipped"):
                        processed += 1
            except OSError:
                failed += 1

        # 2. مدخلات ALL.md الجديدة أو المعدّلة بـ addendum (أو إعادة الفهرسة عند force_rebuild)
        for entry_id, date_s, body in _scan_all_md_entries():
            if not force_rebuild and processed >= max_items:
                break
            res = commit_entry(
                entry_id,
                body,
                kind="voice",
                source_path="transcripts/ALL.md",
                topic="notes",
                date=date_s,
                force=force_rebuild,
            )
            if not res.get("ok"):
                failed += 1
            elif not res.get("skipped"):
                processed += 1

        # 3. ضمان وجود MEMORY_INDEX.md دائماً حتى لو كل الأحداث explicit_memory فقط
        if not os.path.isfile(memory.memory_index_path()) and os.path.isfile(memory.events_path()):
            if not rebuild_memory_index():
                failed += 1

        return {
            "ok": failed == 0,
            "skipped": processed == 0 and failed == 0,
            "processed": processed,
            "failed": failed,
            "rebuilt": force_rebuild,
            "llm_calls": 0,
        }
    except Exception as e:
        memory._record_write_error("digest_new_entries", e)
        logger.warning("⚠️ digest_new_entries error: %s", e)
        return {"ok": False, "error": str(e), "processed": processed, "failed": failed + 1}
    finally:
        with _digest_guard:
            _digest_running = False
