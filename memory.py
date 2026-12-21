# -*- coding: utf-8 -*-
"""
memory.py — محرك الذاكرة السلبي وعزل المواضيع (T8 — DEC-P2-03/04).

- Passive File-Over-App: صفر أوامر سلاش وصفر أزرار تفاعلية.
- MEMORY.md: ثوابت المالك (للقراءة فقط، منع تلوث الذاكرة Zero-Poisoning).
- daily/YYYY-MM-DD.md: فهرس يومي مختصر (سطر واحد لكل فويس).
- context/<topic>.md: سياق متحرك مضغوط (Rolling FIFO).
- review/YYYY-WW.md: تقرير مراجعة أسبوعي سلبي يُكتب أول فويس في كل أسبوع جديد.
"""

import os
import re
import json
import time
import hashlib
import datetime
import threading
import logging
from typing import Optional, Tuple, List, Dict

from config import Config
import store

logger = logging.getLogger("memory")

DEFAULT_TOPICS = ["coding", "family", "friends", "education", "religion", "notes"]
PROFILE_SECTIONS = (
    "## الهوية والأسلوب",
    "## المشاريع والقرارات الجارية",
    "## الأسماء والمصطلحات المعتمدة",
    "## قيد الملاحظة (مؤقت)",
)
PROFILE_MAX_LINES = 80
PROFILE_MAX_BYTES = 6000
MEMORY_REWRITE_EVERY = 8

_lock = threading.RLock()
MEMORY_LOCK = _lock
_bootstrap_lock = threading.Lock()
_rewrite_exec_lock = threading.Lock()  # كاتب واحد فقط لـ DYNAMIC_PROFILE.md (غير حاجب: من لم يحصل عليه يخرج فوراً ويبقى الاستحقاق محفوظاً)
_cached_owner_ctx: Optional[str] = None
_cached_owner_sig = None
_last_check_mono: float = 0.0
_write_errors: int = 0
_last_write_error: str = ""
_events_idx_cache: Dict[str, dict] = {}
_review_keys_cache: Dict[str, dict] = {}


def _file_sig(path: str) -> Optional[Tuple[int, int, int]]:
    try:
        st = os.stat(path)
        return (int(getattr(st, "st_ino", 0) or 0), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None


def _ensure_events_idx(path: str) -> dict:
    """يبني فهرس مفاتيح events.ndjson خفيفاً (sets/dicts فقط بلا الاحتفاظ بنصوص الأحداث) بـ streaming سطر بسطر."""
    abs_p = os.path.abspath(path)
    sig = _file_sig(abs_p)
    ent = _events_idx_cache.get(abs_p)
    if sig is None:
        fresh = {"ino": 0, "size": 0, "mtime_ns": 0, "ids": set(), "last_by_source": {}, "count": 0}
        _events_idx_cache[abs_p] = fresh
        return fresh
    ino, size, mtime_ns = sig
    if ent is not None and ent["ino"] == ino and ent["size"] == size and ent["mtime_ns"] == mtime_ns:
        return ent
    ids = set()
    last_by_source: Dict[str, str] = {}
    count = 0
    try:
        with open(abs_p, "r", encoding="utf-8", errors="ignore") as f:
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
                count += 1
                eid = ev.get("event_id")
                if eid:
                    ids.add(str(eid))
                src = ev.get("source_entry_id")
                if src and eid:
                    last_by_source[str(src)] = str(eid)
    except OSError:
        pass
    fresh = {"ino": ino, "size": size, "mtime_ns": mtime_ns, "ids": ids, "last_by_source": last_by_source, "count": count}
    _events_idx_cache[abs_p] = fresh
    return fresh


def _ensure_review_keys(path: str) -> dict:
    """يبني set من مفاتيح <!-- key:... --> لملفات المراجعة بـ streaming بدون قراءة الملف كله في كل إلحاق."""
    abs_p = os.path.abspath(path)
    sig = _file_sig(abs_p)
    ent = _review_keys_cache.get(abs_p)
    if sig is None:
        fresh = {"ino": 0, "size": 0, "mtime_ns": 0, "keys": set(), "nonempty": False}
        _review_keys_cache[abs_p] = fresh
        return fresh
    ino, size, mtime_ns = sig
    if ent is not None and ent["ino"] == ino and ent["size"] == size and ent["mtime_ns"] == mtime_ns:
        return ent
    keys = set()
    nonempty = size > 0
    key_re = re.compile(r"<!--\s*key:([^>]+?)\s*-->")
    try:
        with open(abs_p, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if "<!-- key:" in ln or "<!--key:" in ln:
                    for m in key_re.finditer(ln):
                        keys.add(m.group(1).strip())
    except OSError:
        pass
    fresh = {"ino": ino, "size": size, "mtime_ns": mtime_ns, "keys": keys, "nonempty": nonempty}
    _review_keys_cache[abs_p] = fresh
    return fresh


def _ends_with_newline(path: str) -> bool:
    try:
        sz = os.path.getsize(path)
        if sz <= 0:
            return True
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            return f.read(1) == b"\n"
    except OSError:
        return True


def _record_write_error(where: str, exc: Exception) -> None:
    global _write_errors, _last_write_error
    with _lock:
        _write_errors += 1
        _last_write_error = f"{where}: {type(exc).__name__}: {exc}"[:160]


def write_health() -> dict:
    """حالة أخطاء كتابة الذاكرة للعرض في /doctor."""
    with _lock:
        return {"errors": _write_errors, "last_error": _last_write_error}


def cairo_date_str(ts: Optional[float] = None) -> str:
    """تاريخ اليوم YYYY-MM-DD بتوقيت Africa/Cairo (مع احتياط UTC+02:00)."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(str(getattr(Config, "DISPLAY_TZ", "Africa/Cairo") or "Africa/Cairo"))
    except Exception:
        tz = datetime.timezone(datetime.timedelta(hours=2))
    dt = datetime.datetime.fromtimestamp(ts, tz=tz) if ts is not None else datetime.datetime.now(tz=tz)
    return dt.strftime("%Y-%m-%d")


def _norm_mem_text(text: str) -> str:
    s = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", str(text or ""))
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")
    return " ".join(s.lower().split())


def safe_arabic_slug(name: str, max_slug: int = 24) -> str:
    """slug آمن يمنع تصادم الأسماء العربية إلى ____ باستخدام بصمة sha1[:8] + جزء مقروء."""
    raw = str(name or "").strip() or "general"
    norm = _norm_mem_text(raw) or raw.lower()
    id8 = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    # يحتفظ بالحروف العربية واللاتينية والأرقام بدون رموز خطرة على المسارات
    cleaned = re.sub(r"[^\w\u0600-\u06FF]+", "_", raw, flags=re.U).strip("_").lower()
    cleaned = re.sub(r"_+", "_", cleaned)[:max_slug].strip("_")
    return f"{id8}-{cleaned}" if cleaned else id8


def events_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_EVENTS_FILE", "") or os.path.join(mem_dir, "events.ndjson")


def glossary_candidates_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_GLOSSARY_CANDIDATES_FILE", "") or os.path.join(mem_dir, "glossary_candidates.md")


def suggestions_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_SUGGESTIONS_FILE", "") or os.path.join(mem_dir, "suggestions.md")


def memory_index_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_INDEX_FILE", "") or os.path.join(mem_dir, "MEMORY_INDEX.md")


def memory_import_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_IMPORT_FILE", "") or os.path.join(mem_dir, "MEMORY_IMPORT.md")


def make_event_id(
    kind: str,
    source_entry_id: str,
    content_sha1: str,
    status: str,
    ref_id: str,
    norm_content: str,
) -> str:
    """event_id حتمي عبر canonical JSON (بدون فاصل | لمنع delimiter collision)."""
    payload = json.dumps(
        [str(kind), str(source_entry_id), str(content_sha1), str(status), str(ref_id), str(norm_content)],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:16]


def read_events() -> List[dict]:
    """يقرأ جميع أحداث events.ndjson بتسامح (يتخطى أي سطر مبتور)."""
    p = events_path()
    with _lock:
        return store.read_json_lines(p)


def append_event(
    kind: str,
    text: str,
    *,
    source_entry_id: str = "",
    content_sha1: str = "",
    status: str = "active",
    ref_id: str = "",
    topic: str = "notes",
    extra: Optional[dict] = None,
    ts: Optional[float] = None,
) -> dict:
    """
    يلحق حدثاً دائماً (Append-Only) في DATA_DIR/memory/events.ndjson تحت MEMORY_LOCK.
    - كل سطر يحمل "v": 1.
    - يمنع تكرار نفس event_id (ويرجع duplicate=True كي يواصل المستدعي الخطوتين 2 و3 بأمان).
    - يقرأ prev_event_id من آخر سطر لنفس source_entry_id مباشرة من الملف.
    """
    clean_text = str(text or "").strip()
    norm_content = _norm_mem_text(clean_text)
    if not content_sha1:
        content_sha1 = hashlib.sha1(clean_text.encode("utf-8")).hexdigest()[:16]
    eid = make_event_id(kind, source_entry_id, content_sha1, status, ref_id, norm_content)
    now_ts = float(ts if ts is not None else time.time())
    date_s = cairo_date_str(now_ts)

    with _lock:
        ep = events_path()
        idx = _ensure_events_idx(ep)
        if eid in idx["ids"]:
            return {
                "v": 1,
                "event_id": eid,
                "kind": str(kind),
                "source_entry_id": str(source_entry_id),
                "content_sha1": str(content_sha1),
                "status": str(status),
                "ref_id": str(ref_id),
                "topic": str(topic or "notes"),
                "date": date_s,
                "ts": round(now_ts, 3),
                "text": clean_text,
                "duplicate": True,
            }
        prev_eid = idx["last_by_source"].get(str(source_entry_id), "") if source_entry_id else ""

        rec = {
            "v": 1,
            "event_id": eid,
            "prev_event_id": prev_eid,
            "kind": str(kind),
            "source_entry_id": str(source_entry_id),
            "content_sha1": str(content_sha1),
            "status": str(status),
            "ref_id": str(ref_id),
            "topic": str(topic or "notes"),
            "date": date_s,
            "ts": round(now_ts, 3),
            "text": clean_text,
        }
        if extra and isinstance(extra, dict):
            rec["extra"] = extra
        try:
            if os.path.isfile(ep) and not _ends_with_newline(ep):
                store.append_line(ep, "", fsync=False, mode=0o600)
            store.append_json_line(ep, rec, fsync=True, mode=0o600)
            idx["ids"].add(eid)
            if source_entry_id:
                idx["last_by_source"][str(source_entry_id)] = eid
            idx["count"] += 1
            sig_after = _file_sig(os.path.abspath(ep))
            if sig_after is not None:
                idx["ino"], idx["size"], idx["mtime_ns"] = sig_after
        except OSError as e:
            _record_write_error("events.ndjson", e)
            logger.warning("فشل الكتابة في events.ndjson: %s", e)
            raise
        rec["duplicate"] = False
        return rec


def _append_review_md_line(path: str, header: str, line: str, dedup_key: str) -> bool:
    """يلحق سطراً في ملف مراجعة Append-Only بدون حذف أو إعادة قراءة الملف كاملاً."""
    with _lock:
        try:
            idx = _ensure_review_keys(path)
            if dedup_key and dedup_key in idx["keys"]:
                return False
            if not idx["nonempty"]:
                store.append_line(path, header, fsync=True, mode=0o600)
                idx["nonempty"] = True
            elif os.path.isfile(path) and not _ends_with_newline(path):
                store.append_line(path, "", fsync=False, mode=0o600)
            full_line = f"{line} <!-- key:{dedup_key} -->" if dedup_key else line
            store.append_line(path, full_line, fsync=True, mode=0o600)
            if dedup_key:
                idx["keys"].add(dedup_key)
            sig_after = _file_sig(os.path.abspath(path))
            if sig_after is not None:
                idx["ino"], idx["size"], idx["mtime_ns"] = sig_after
            return True
        except OSError as e:
            _record_write_error(os.path.basename(path), e)
            logger.warning("فشل الكتابة في %s: %s", os.path.basename(path), e)
            return False


def append_glossary_candidate(
    term: str,
    context: str = "",
    *,
    source_entry_id: str = "",
    status: str = "pending",
    reason: str = "",
    ts: Optional[float] = None,
) -> bool:
    """
    يسجل اقتراح مصطلح/قاموس في memory/glossary_candidates.md (Append-Only — حتى لو ظهر مرة واحدة وبدون [؟]).
    عند تغيير الحالة يُضاف سطر جديد ولا يُمسح أو يُعدّل أي سطر قديم.
    """
    clean_term = " ".join(str(term or "").split())[:120]
    if not clean_term:
        return False
    clean_ctx = " ".join(str(context or "").split()).replace("|", "/")[:160]
    clean_reason = " ".join(str(reason or "").split()).replace("|", "/")[:80]
    norm_t = _norm_mem_text(clean_term)
    cid = hashlib.sha1(norm_t.encode("utf-8")).hexdigest()[:8]
    date_s = cairo_date_str(ts)
    dedup_key = f"gl:{cid}:{status}"
    extra_s = f" ({clean_reason})" if clean_reason else ""
    line = f"- {cid} | {date_s} | {status} | `{clean_term}` | {clean_ctx}{extra_s}"
    hdr = "# 📝 مرشحات القاموس والمصطلحات (Append-Only — لا يُحذف أي سطر)"
    ok = _append_review_md_line(glossary_candidates_path(), hdr, line, dedup_key)
    if ok and source_entry_id:
        try:
            append_event(
                "glossary_candidate",
                f"{clean_term}: {clean_ctx}",
                source_entry_id=source_entry_id,
                status=status,
                ref_id=cid,
                extra={"term": clean_term, "reason": clean_reason},
                ts=ts,
            )
        except Exception:
            pass
    return ok


def append_suggestion(
    kind: str,
    text: str,
    *,
    source_entry_id: str = "",
    status: str = "pending",
    ref_id: str = "",
    ts: Optional[float] = None,
) -> bool:
    """
    يسجل اقتراح تحسين برومبت / تعارض / سؤال تعلم ذاتي في memory/suggestions.md (Append-Only).
    لا يعدّل prompts.py أو الذاكرة تلقائياً — تغيير الحالة يلحق سطراً جديداً فقط.
    """
    clean_txt = " ".join(str(text or "").split()).replace("|", "/")[:300]
    if not clean_txt:
        return False
    clean_kind = str(kind or "note").strip()[:32]
    norm_s = _norm_mem_text(f"{clean_kind}:{clean_txt}")
    sid = ref_id or hashlib.sha1(norm_s.encode("utf-8")).hexdigest()[:8]
    date_s = cairo_date_str(ts)
    dedup_key = f"sg:{sid}:{status}"
    line = f"- {sid} | {date_s} | {status} | {clean_kind} | {clean_txt}"
    hdr = "# 💡 الاقتراحات وتنبيهات التناقض وتحسين البرومبت (Append-Only — لا يُحذف أي سطر)"
    return _append_review_md_line(suggestions_path(), hdr, line, dedup_key)


def append_project_note(project_name: str, text: str, *, source_entry_id: str = "", ts: Optional[float] = None) -> Optional[str]:
    """يلحق ملاحظة دائمة بملف مشروع memory/projects/<id8>-<slug>.md (Append-Only بلا تصادم عربي)."""
    clean_txt = str(text or "").strip()
    if not project_name or not clean_txt:
        return None
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    slug = safe_arabic_slug(project_name)
    fpath = os.path.join(mem_dir, "projects", f"{slug}.md")
    date_s = cairo_date_str(ts)
    src_s = f" · `{source_entry_id}`" if source_entry_id else ""
    with _lock:
        try:
            if not os.path.isfile(fpath):
                store.append_line(fpath, f"# 📁 مشروع: {project_name.strip()} (Append-Only)", fsync=True, mode=0o600)
            store.append_line(fpath, f"\n### {date_s}{src_s}\n{clean_txt}", fsync=True, mode=0o600)
            return fpath
        except OSError as e:
            _record_write_error(f"projects/{slug}.md", e)
            logger.warning("فشل الكتابة في projects/%s.md: %s", slug, e)
            return None


def append_topic_note(topic_name: str, text: str, *, source_entry_id: str = "", ts: Optional[float] = None) -> Optional[str]:
    """يلحق ملاحظة دائمة بملف موضوع memory/topics/<id8>-<slug>.md (Append-Only بلا تصادم عربي)."""
    clean_txt = str(text or "").strip()
    if not topic_name or not clean_txt:
        return None
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    slug = safe_arabic_slug(topic_name)
    fpath = os.path.join(mem_dir, "topics", f"{slug}.md")
    date_s = cairo_date_str(ts)
    src_s = f" · `{source_entry_id}`" if source_entry_id else ""
    with _lock:
        try:
            if not os.path.isfile(fpath):
                store.append_line(fpath, f"# 🏷️ موضوع: {topic_name.strip()} (Append-Only)", fsync=True, mode=0o600)
            store.append_line(fpath, f"\n### {date_s}{src_s}\n{clean_txt}", fsync=True, mode=0o600)
            return fpath
        except OSError as e:
            _record_write_error(f"topics/{slug}.md", e)
            logger.warning("فشل الكتابة في topics/%s.md: %s", slug, e)
            return None


_EXPLICIT_SAVE_RE = re.compile(
    r"^\s*(?:احفظ\s+ذاكر[ةه]|احفظ\s+في\s+الذاكر[ةه]|سج[لّ]\s+في\s+الذاكر[ةه]|تذكر\s+ذاكر[ةه])\s*[:：]\s*(.+)$",
    re.S | re.I,
)


def parse_explicit_memory_save(text: str) -> Optional[str]:
    """يرصد الأمر الصريح «احفظ ذاكرة: ...» (صوت أو نص) ويعيد المحتوى الخام كاملاً بلا فلترة."""
    m = _EXPLICIT_SAVE_RE.match(str(text or "").strip())
    if not m:
        return None
    body = m.group(1).strip()
    return body if body else None


def save_explicit_memory(
    content: str,
    *,
    source_entry_id: str = "",
    topic: str = "notes",
    ts: Optional[float] = None,
) -> dict:
    """
    حفظ فوري ومؤكد لمعلومة طلبها المالك صراحةً («احفظ ذاكرة: ...»).
    - يشمل بيانات العائلة والبيانات الشخصية بالكامل بلا أي فلترة.
    - يسجّل في events.ndjson ثم يحدّث memory_index (SQLite + MEMORY_INDEX.md).
    """
    clean_body = str(content or "").strip()
    if not clean_body:
        return {"ok": False, "error": "محتوى فارغ"}
    src_id = source_entry_id or f"explicit_{int(ts or time.time())}"
    ev = append_event(
        "explicit_memory",
        clean_body,
        source_entry_id=src_id,
        status="confirmed",
        topic=topic,
        ts=ts,
    )
    try:
        import memory_index
        memory_index.index_event_and_rebuild(ev)
    except Exception as e:
        _record_write_error("memory_index", e)
        logger.warning("فشل تحديث الفهرس بعد explicit_memory: %s", e)
    return {"ok": True, "event_id": ev.get("event_id"), "duplicate": ev.get("duplicate", False), "date": ev.get("date")}


def reset_state():
    """إعادة ضبط حالة الكاش والمراقب (للاختبارات)."""
    global _cached_owner_ctx, _cached_owner_sig, _last_check_mono, _write_errors, _last_write_error
    with _lock:
        _cached_owner_ctx = None
        _cached_owner_sig = None
        _last_check_mono = 0.0
        _write_errors = 0
        _last_write_error = ""
        _events_idx_cache.clear()
        _review_keys_cache.clear()


def dynamic_profile_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "DYNAMIC_PROFILE_FILE", "") or os.path.join(mem_dir, "DYNAMIC_PROFILE.md")


def memory_state_path() -> str:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    return getattr(Config, "MEMORY_STATE_FILE", "") or os.path.join(mem_dir, "state.json")


def _owner_paths() -> Tuple[str, ...]:
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    mem_path = getattr(Config, "MEMORY_FILE", "") or os.path.join(mem_dir, "MEMORY.md")
    dyn_path = dynamic_profile_path()
    notes_path = getattr(Config, "NOTES_FILE", "") or os.path.join(mem_dir, "NOTES.md")
    seen = []
    for p in (mem_path, dyn_path, notes_path):
        if p and p not in seen:
            seen.append(p)
    return tuple(seen)


def has_owner_files() -> bool:
    """هل يوجد ملف MEMORY.md أو DYNAMIC_PROFILE.md أو NOTES.md غير فارغ على القرص؟"""
    for p in _owner_paths():
        try:
            if p and os.path.isfile(p) and os.path.getsize(p) > 0:
                return True
        except OSError:
            pass
    return False


def auto_owner_context(memory_cfg: Optional[dict] = None) -> Optional[str]:
    """يقرأ بروفايل المالك تلقائياً متى وُجد على القرص ما لم يُعطّل عبر MEMORY_ENABLED=0."""
    if not getattr(Config, "MEMORY_ENABLED", True):
        return None
    if not has_owner_files():
        return None
    merged = dict(memory_cfg or {})
    merged["enabled"] = True
    return get_owner_context(merged)


def get_owner_context(memory_cfg: Optional[dict] = None, force: bool = False) -> Optional[str]:
    """
    يقرأ ثوابت المالك من DATA_DIR/memory/MEMORY.md + اختياري NOTES.md (T8 / P4-01).
    - تحميل كسول آمن بمتابعة بصمة (st_mtime_ns, st_size) لكل ملف بفاصل تهدئة >= 5 ثوانٍ.
    - قص محكم: أول inject_max_lines سطراً (افتراضي 200)، ثم inject_max_bytes بايت UTF-8 (افتراضي 25600).
    - إرجاع None إذا كانت الذاكرة معطلة أو الملفات غير موجودة أو فارغة.
    """
    global _cached_owner_ctx, _cached_owner_sig, _last_check_mono

    cfg = memory_cfg or {}
    if not cfg.get("enabled", False):
        return None

    owner_paths = _owner_paths()

    def _stat_sig(p):
        try:
            st = os.stat(p)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    with _lock:
        now_mono = time.monotonic()
        if not force and _cached_owner_ctx is not None and (now_mono - _last_check_mono < 5.0):
            return _cached_owner_ctx

        _last_check_mono = now_mono
        sigs = tuple((p, _stat_sig(p)) for p in owner_paths)
        if all(s is None for _, s in sigs):
            _cached_owner_ctx = None
            _cached_owner_sig = None
            return None
        sig = sigs

        if sig == _cached_owner_sig and _cached_owner_ctx is not None and not force:
            return _cached_owner_ctx

        parts = []
        for p in owner_paths:
            if not p or not os.path.exists(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    txt = f.read().strip()
                if txt:
                    parts.append(txt)
            except OSError as e:
                logger.warning("فشل قراءة %s: %s", os.path.basename(p), e)

        raw_text = "\n\n".join(parts)
        if not raw_text.strip():
            _cached_owner_ctx = None
            _cached_owner_sig = sig
            return None

        # 1. القص بالسطور أولاً
        max_lines = int(cfg.get("inject_max_lines", 200) or 200)
        lines = raw_text.splitlines()
        clipped_lines = "\n".join(lines[:max_lines])

        # 2. القص بالبايت ثانياً (UTF-8 bytes)
        max_bytes = int(cfg.get("inject_max_bytes", 25600) or 25600)
        raw_bytes = clipped_lines.encode("utf-8")[:max_bytes]
        clipped_text = raw_bytes.decode("utf-8", errors="ignore").strip()

        _cached_owner_ctx = clipped_text if clipped_text else None
        _cached_owner_sig = sig
        return _cached_owner_ctx


def extract_and_strip_topic(text: str, allowed_topics: Optional[List[str]] = None) -> Tuple[str, str]:
    """
    يستخرج ويجرد وسم #topic من النص (T8 — DEC-P2-03).
    - يبحث عن #topic: <name>.
    - يجرد السطر تماماً من النص قبل العرض والمسودات والحراس والقاموس.
    - يتحقق من انتمائه للقائمة المسموحة، وإلا يرتد بأمان إلى 'notes'.
    """
    if not text:
        return "", "notes"

    allowed = [t.lower().strip() for t in (allowed_topics or DEFAULT_TOPICS)]
    match = re.search(r'#topic:\s*([a-zA-Z0-9_\u0600-\u06FF]+)', text, flags=re.IGNORECASE)

    clean_text = text
    if match:
        found_raw = match.group(1).lower().strip()
        topic = found_raw if found_raw in allowed else "notes"
        # حذف السطر بالكامل بما فيه السطر الجديد
        clean_text = re.sub(r'(?m)^[ \t]*#topic:[ \t]*[^\r\n]*\r?\n?', '', text, flags=re.IGNORECASE)
        # مسح أي بقايا في حال لم يكن في سطر منفصل
        clean_text = re.sub(r'#topic:[ \t]*[^\r\n]*', '', clean_text, flags=re.IGNORECASE).strip()
    else:
        topic = "notes"

    return clean_text.strip(), topic


def get_topic_context(topic: str, memory_cfg: Optional[dict] = None) -> Optional[str]:
    """
    يقرأ السياق المتحرك المضغوط للموضوع المحدد من context/<topic>.md (T8).
    سقف الحروف الافتراضي context_max_chars (800 حرف).
    """
    cfg = memory_cfg or {}
    if not cfg.get("enabled", False):
        return None

    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    safe_topic = re.sub(r'[^a-zA-Z0-9_]', '_', str(topic or "notes").lower())
    ctx_path = os.path.join(mem_dir, "context", f"{safe_topic}.md")

    if not os.path.exists(ctx_path):
        return None

    try:
        with open(ctx_path, "r", encoding="utf-8") as f:
            content = f.read().strip()
    except OSError:
        return None

    if not content:
        return None

    max_chars = int(cfg.get("context_max_chars", 800) or 800)
    return content[:max_chars].strip()


def _append_daily_line(line: str, timestamp: Optional[float] = None, memory_cfg: Optional[dict] = None):
    """يلحق سطراً واحداً ذرياً مع fsync وصلاحيات 0o600 إلى daily/YYYY-MM-DD.md."""
    cfg = memory_cfg or {}
    if not cfg.get("enabled", False):
        return
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    now = datetime.datetime.fromtimestamp(timestamp) if timestamp else datetime.datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    daily_file = os.path.join(mem_dir, "daily", f"{date_str}.md")
    with _lock:
        try:
            store.append_line(daily_file, line, fsync=True, mode=0o600)
        except OSError as e:
            logger.warning("فشل الكتابة في daily/%s.md: %s", date_str, e)


def append_daily(entry_id: str, topic: str, golden_preview: str, timestamp: Optional[float] = None, memory_cfg: Optional[dict] = None, thread_id: Optional[str] = None):
    """
    يسجل سطراً واحداً في فهرس السجل اليومي daily/YYYY-MM-DD.md (T8):
    HH:MM · #topic · <entry_id> · <أول 80 حرف من الذهبية> [· thread:<tid>]
    """
    now = datetime.datetime.fromtimestamp(timestamp) if timestamp else datetime.datetime.now()
    time_str = now.strftime("%H:%M")
    clean_snippet = " ".join(str(golden_preview or "").split())[:80]
    suffix = f" · thread:{thread_id}" if thread_id else ""
    _append_daily_line(f"{time_str} · #{topic} · {entry_id} · {clean_snippet}{suffix}", timestamp=timestamp, memory_cfg=memory_cfg)


def append_guard_warning(word: str, timestamp: Optional[float] = None, memory_cfg: Optional[dict] = None):
    """
    يسجل تنبيهاً حتمياً للألفاظ المستحدثة في فهرس daily/YYYY-MM-DD.md (T8-fix — DEC-P2-03):
    ⚠️ · guard · <word>
    """
    w_clean = str(word or "").strip()
    if not w_clean:
        return
    _append_daily_line(f"⚠️ · guard · {w_clean}", timestamp=timestamp, memory_cfg=memory_cfg)


def update_topic_context(topic: str, golden_text: str, memory_cfg: Optional[dict] = None):
    """
    يحدّث السياق المتحرك context/<topic>.md (Rolling FIFO — T8/T8-fix):
    - يقتطع ملخصاً بطول (context_max_chars // context_per_topic_n).
    - يحتفظ بآخر n مقتطفات، ويسقط سطوراً كاملة من البداية عند تجاوز السقف دون بتر الكلمات.
    """
    cfg = memory_cfg or {}
    if not cfg.get("enabled", False):
        return

    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    safe_topic = re.sub(r'[^a-zA-Z0-9_]', '_', str(topic or "notes").lower())
    ctx_dir = os.path.join(mem_dir, "context")
    try:
        os.makedirs(ctx_dir, exist_ok=True)
    except OSError:
        pass

    ctx_file = os.path.join(ctx_dir, f"{safe_topic}.md")
    n = int(cfg.get("context_per_topic_n", 3) or 3)
    max_chars = int(cfg.get("context_max_chars", 800) or 800)
    chunk_size = max(50, max_chars // max(1, n))

    snippet = " ".join(str(golden_text or "").split())[:chunk_size].strip()
    if not snippet:
        return

    with _lock:
        existing = []
        if os.path.exists(ctx_file):
            try:
                with open(ctx_file, "r", encoding="utf-8") as f:
                    for ln in f:
                        ln = ln.strip()
                        if ln:
                            existing.append(ln if ln.startswith("- ") else f"- {ln}")
            except OSError:
                existing = []

        existing.append(f"- {snippet}")
        kept = existing[-n:]

        # إسقاط سطور كاملة من البداية حتى لا تتجاوز الحروف السقف المحدد (T8-fix ثغرة 3)
        while kept and sum(len(x) + 1 for x in kept) > max_chars:
            if len(kept) == 1:
                # لو كان السطر الوحيد المتبقي أطول من السقف، يُقَص عند أقرب كلمة
                first_clipped = kept[0][:max_chars]
                kept[0] = first_clipped.rsplit(" ", 1)[0] if " " in first_clipped else first_clipped
                break
            kept.pop(0)

        content = "\n".join(kept)

        try:
            store.atomic_write_text(ctx_file, content + "\n", mode=0o600, fsync=True)
        except OSError as e:
            logger.warning("فشل تحديث context/%s.md: %s", safe_topic, e)


def _iso_week_key(dt_or_date) -> str:
    """مفتاح أسبوع ISO موحّد (YYYY-WNN) يمنع شذوذ %W (W00) في أيام 1–3 يناير."""
    iso_year, iso_week, _ = dt_or_date.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def maybe_write_weekly_review(
    glossary=None,
    guard_warnings: Optional[List[str]] = None,
    memory_cfg: Optional[dict] = None,
    now: Optional[datetime.datetime] = None,
) -> Optional[str]:
    """
    يولّد تقرير المراجعة الأسبوعي review/YYYY-WW.md للأسبوع السابق فقط (T8/T8-fix).
    - يعمل سلبياً مرة واحدة عند أول فويس في أسبوع جديد (إذا غاب فويس لأسبوعين يلخص الأسبوع المباشر السابق).
    - يفلتر ملفات daily الصادرة في الأسبوع المنصرم فقط لمنع تضخم الإحصائيات التراكمية.
    - المصادر (حتمية بلا LLM):
      1. إحصائيات #topic من سجلات daily الخاصة بالأسبوع المنصرم حصراً.
      2. تكرارات تنبيهات الحارس الحتمي المسجلة في daily على مدار الأسبوع.
      3. مدخلات القاموس المعلقة (status == 'pending').
    """
    cfg = memory_cfg or {}
    if not cfg.get("enabled", False):
        return None

    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    review_dir = os.path.join(mem_dir, "review")
    try:
        os.makedirs(review_dir, exist_ok=True)
    except OSError:
        pass

    now_dt = now or datetime.datetime.now()
    # تحديد الأسبوع السابق بمعيار ISO لمنع W00 مطلع يناير
    prev_week_dt = now_dt - datetime.timedelta(days=7)
    prev_week_str = _iso_week_key(prev_week_dt)
    rev_path = os.path.join(review_dir, f"{prev_week_str}.md")

    with _lock:
        if os.path.exists(rev_path):
            return None  # تم إنشاؤه مسبقاً لهذا الأسبوع

        # 1. إحصائيات المواضيع وتنبيهات الحارس من ملفات daily الخاصة بالأسبوع السابق فقط (T8-fix ثغرة 1 و 2)
        topic_counts: Dict[str, int] = {}
        guard_counts: Dict[str, int] = {}
        daily_dir = os.path.join(mem_dir, "daily")
        if os.path.exists(daily_dir):
            try:
                for fname in sorted(os.listdir(daily_dir)):
                    m = re.match(r"^(\d{4}-\d{2}-\d{2})\.md$", fname)
                    if not m:
                        continue
                    try:
                        f_date = datetime.date.fromisoformat(m.group(1))
                        if _iso_week_key(f_date) != prev_week_str:
                            continue
                    except ValueError:
                        continue

                    fpath = os.path.join(daily_dir, fname)
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        for ln in f:
                            ln_strip = ln.strip()
                            if ln_strip.startswith("⚠️ · guard ·"):
                                g_word = ln_strip.split("·")[-1].strip()
                                if g_word:
                                    guard_counts[g_word] = guard_counts.get(g_word, 0) + 1
                                continue

                            parts = ln.split("·")
                            if len(parts) >= 2:
                                t_part = parts[1].strip()
                                if t_part.startswith("#"):
                                    t_name = t_part[1:].strip()
                                    topic_counts[t_name] = topic_counts.get(t_name, 0) + 1
            except Exception as e_scan:
                logger.warning("خطأ في فحص مجلد daily للتقرير الأسبوعي: %s", e_scan)

        # 2. مصطلحات القاموس المعلقة
        pending_entries = []
        if glossary is not None:
            try:
                ents = glossary.entries() if callable(getattr(glossary, "entries", None)) else getattr(glossary, "entries", [])
                for it in ents:
                    if it.get("status") == "pending":
                        pending_entries.append(it)
            except Exception:
                pass

        lines = [
            f"# 📋 تقرير المراجعة الأسبوعي — أسبوع {prev_week_str}",
            "",
            "## 📊 توزيع المواضيع المسجلة:",
        ]
        if topic_counts:
            for top, cnt in sorted(topic_counts.items(), key=lambda x: -x[1]):
                lines.append(f"- `#{top}`: {cnt} تسجيل")
        else:
            lines.append("- لا توجد تسجيلات مرصودة للأسبوع المنصرم.")

        lines.extend([
            "",
            "## 📝 مصطلحات القاموس المعلقة (Pending):",
        ])
        if pending_entries:
            for p in pending_entries[:30]:
                pats = ", ".join(p.get("patterns", []))
                rep = p.get("replacement", "")
                hits = p.get("hits", 0)
                lines.append(f"- `{pats}` ➔ `{rep}` (تكرار: {hits})")
        else:
            lines.append("- لا توجد مصطلحات معلقة بانتظار التأكيد.")

        lines.extend([
            "",
            "## ⚠️ تنبيهات الحارس الحتمي للألفاظ المستحدثة:",
        ])
        if guard_counts:
            for w, cnt in sorted(guard_counts.items(), key=lambda x: -x[1]):
                lines.append(f"- `{w}`: {cnt} مرات")
        elif guard_warnings:
            for w in sorted(set(guard_warnings)):
                lines.append(f"- `{w}`")
        else:
            lines.append("- لا توجد ألفاظ غير موثقة.")

        doc = "\n".join(lines) + "\n"
        try:
            store.atomic_write_text(rev_path, doc, mode=0o600, fsync=True)
            maybe_write_monthly_review(glossary=glossary, memory_cfg=memory_cfg, now=now_dt)
            return rev_path
        except OSError as e_w:
            _record_write_error(f"review/{prev_week_str}.md", e_w)
            logger.warning("فشل كتابة review/%s.md: %s", prev_week_str, e_w)
            return None


def maybe_write_monthly_review(
    glossary=None,
    memory_cfg: Optional[dict] = None,
    now: Optional[datetime.datetime] = None,
) -> Optional[str]:
    """يولّد تقرير المراجعة الشهري review/YYYY-MM.md للشهر المنصرم (Append-Only — لا يُعاد الكتابة لو وُجد)."""
    cfg = memory_cfg or {}
    if not cfg.get("enabled", False):
        return None
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    review_dir = os.path.join(mem_dir, "review")
    now_dt = now or datetime.datetime.now()
    first_of_this = now_dt.replace(day=1)
    prev_month_last = first_of_this - datetime.timedelta(days=1)
    prev_month_str = prev_month_last.strftime("%Y-%m")
    rev_path = os.path.join(review_dir, f"{prev_month_str}.md")

    with _lock:
        if os.path.exists(rev_path):
            return None
        os.makedirs(review_dir, exist_ok=True)
        daily_dir = os.path.join(mem_dir, "daily")
        topic_counts: Dict[str, int] = {}
        total_entries = 0
        if os.path.isdir(daily_dir):
            for fname in sorted(os.listdir(daily_dir)):
                if not fname.startswith(prev_month_str + "-") or not fname.endswith(".md"):
                    continue
                fpath = os.path.join(daily_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        for ln in f:
                            if ln.strip().startswith("⚠️ · guard ·"):
                                continue
                            parts = ln.split("·")
                            if len(parts) >= 2 and parts[1].strip().startswith("#"):
                                t_name = parts[1].strip()[1:]
                                topic_counts[t_name] = topic_counts.get(t_name, 0) + 1
                                total_entries += 1
                except OSError:
                    pass
        lines = [
            f"# 🗓️ تقرير المراجعة الشهري — {prev_month_str}",
            "",
            f"- إجمالي التسجيلات المرصودة: `{total_entries}`",
            "",
            "## 📊 توزيع المواضيع:",
        ]
        if topic_counts:
            for top, cnt in sorted(topic_counts.items(), key=lambda x: -x[1]):
                lines.append(f"- `#{top}`: {cnt} تسجيل")
        else:
            lines.append("- لا توجد تسجيلات في الشهر المنصرم.")
        doc = "\n".join(lines) + "\n"
        try:
            store.atomic_write_text(rev_path, doc, mode=0o600, fsync=True)
            return rev_path
        except OSError as e_w:
            _record_write_error(f"review/{prev_month_str}.md", e_w)
            logger.warning("فشل كتابة review/%s.md: %s", prev_month_str, e_w)
            return None


# ======================================================================
# الذاكرة والهوية التطورية الذاتية (Self-Evolving Memory — DYNAMIC_PROFILE.md)
# ======================================================================
_PROFILE_DELTA_RE = re.compile(r"<profile_delta>(.*?)</profile_delta>", re.I | re.S)
_SPEAKER_TAG_MULTI_RE = re.compile(r"(?m)(?:🗣️(\d+):|(?:المتكلم|Speaker)\s*(\d+)\s*:)")


def _default_mem_state() -> dict:
    return {
        "schema_version": 1,
        "bootstrapped": False,
        "last_entry_id": None,
        "turns_since_update": 0,
        "rewrite_due": False,
        "pending_deltas": [],
        "learned_entities": [],
        "last_updated_ts": 0.0,
    }


def _load_mem_state() -> dict:
    p = memory_state_path()
    data = store.load_json_tolerant(p, default=_default_mem_state(), schema_version=1)
    if not isinstance(data, dict):
        data = _default_mem_state()
    for k, v in _default_mem_state().items():
        data.setdefault(k, v if not isinstance(v, list) else list(v))
    return data


def _save_mem_state(state: dict) -> None:
    try:
        store.atomic_write_json(memory_state_path(), state, schema_version=1, mode=0o600)
    except Exception as e:
        logger.warning("فشل حفظ state.json للذاكرة: %s", e)


def _read_dynamic_profile_raw() -> str:
    p = dynamic_profile_path()
    if not os.path.isfile(p):
        return ""
    try:
        with open(p, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


_AI_PASTE_SELF_RE = re.compile(
    r"(?:بصفتي\s+(?:مساعد|نموذج)\s*(?:ذكاء\s*اصطناعي)?|as an ai(?: language model)?|i'?m an ai assistant)",
    re.I,
)


def is_external_material(raw_text: str, *, is_forwarded: bool = False, is_pasted: bool = False) -> bool:
    """الحاجز 1 ضد تسمم الذاكرة: يحجب المحوّل والملصوق وحوارات المتكلمين المتعددين وردود AI الملصوقة."""
    if is_forwarded or is_pasted:
        return True
    txt = str(raw_text or "")
    matches = _SPEAKER_TAG_MULTI_RE.findall(txt)
    distinct = {a or b for a, b in matches if (a or b)}
    if len(distinct) >= 2:
        return True
    # رصد نص رد AI خارجي ملصوق من متكلم واحد (دون الإنذار الكاذب على الفويس العادي)
    if _AI_PASTE_SELF_RE.search(txt):
        return True
    if "```" in txt and len(re.findall(r"(?m)^#{1,3}\s+\S+", txt)) >= 2:
        return True
    return False


def parse_and_strip_profile_delta(text: str) -> Tuple[str, str]:
    """يستخلص بلوكات <profile_delta>...</profile_delta> ويجردها تماماً قبل الإرسال لتليجرام."""
    raw = str(text or "")
    deltas = [m.strip() for m in _PROFILE_DELTA_RE.findall(raw) if m and m.strip()]
    clean = _PROFILE_DELTA_RE.sub("", raw).strip()
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, "\n".join(deltas).strip()


def validate_profile_text(new_text: str, old_text: str = "") -> Optional[str]:
    """الحاجز 3: يزيل أي أسرار/أقواس كود، يرفض الانهيار الفجائي >70%، ويقص لسقف 80 سطر / 6KB."""
    cleaned = str(new_text or "").strip()
    cleaned = re.sub(r"^```(?:markdown|md)?\s*\n?", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\n?```\s*$", "", cleaned).strip()
    if not cleaned:
        return None
    try:
        import logkit
        cleaned = logkit.redact(cleaned)
    except Exception:
        pass
    if len(cleaned) < 20:
        return None
    old_clean = str(old_text or "").strip()
    if len(old_clean) >= 120 and len(cleaned) < 0.30 * len(old_clean):
        logger.warning("🛡️ حارس البروفايل: رُفض تحديث فقد >70%% من حجم البروفايل السابق (%d -> %d)", len(old_clean), len(cleaned))
        return None

    lines = cleaned.splitlines()[:PROFILE_MAX_LINES]
    clipped = "\n".join(lines).strip()
    raw_bytes = clipped.encode("utf-8")[:PROFILE_MAX_BYTES]
    clipped = raw_bytes.decode("utf-8", errors="ignore").strip()
    return clipped if len(clipped) >= 20 else None


def _archive_dynamic_profile_snapshot(old_text: str) -> None:
    """يحفظ نسخة قديمة كاملة من DYNAMIC_PROFILE.md في history/dynamic_profile.log قبل أي إعادة كتابة."""
    clean_old = str(old_text or "").strip()
    if not clean_old:
        return
    mem_dir = getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))
    hist_path = os.path.join(mem_dir, "history", "dynamic_profile.log")
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    block = f"\n=== snapshot {stamp} ===\n{clean_old}\n"
    try:
        store.append_line(hist_path, block, fsync=True, mode=0o600)
    except OSError as e:
        _record_write_error("history/dynamic_profile.log", e)
        logger.warning("فشل أرشفة لقطة DYNAMIC_PROFILE: %s", e)


def _write_dynamic_profile(new_text: str, old_text: str = "") -> Optional[str]:
    global _cached_owner_sig, _last_check_mono
    valid = validate_profile_text(new_text, old_text=old_text)
    if not valid:
        return None
    p = dynamic_profile_path()
    try:
        with _lock:
            if old_text and old_text.strip() and old_text.strip() != valid.strip():
                _archive_dynamic_profile_snapshot(old_text)
            store.atomic_write_text(p, valid + "\n", mode=0o600, fsync=True)
            _cached_owner_sig = None
            _last_check_mono = 0.0
        return valid
    except OSError as e:
        _record_write_error("DYNAMIC_PROFILE.md", e)
        logger.warning("فشل حفظ DYNAMIC_PROFILE.md: %s", e)
        return None


def extract_salient_entities(text: str, existing: Optional[List[str]] = None, max_entities: int = 25) -> List[str]:
    """يستخرج أهم الأسماء والمصطلحات المميزة ديناميكياً لتغذية تلميح طبقة A."""
    out: List[str] = []
    seen = set()

    def _add(tok: str):
        clean = str(tok or "").strip("`\"'«».,:;()[]{}")
        if len(clean) < 2 or len(clean) > 36:
            return
        low = clean.lower()
        if low in ("the", "and", "for", "with", "notes", "none", "null", "true", "false"):
            return
        if low not in seen and len(out) < max_entities:
            seen.add(low)
            out.append(clean)

    # 1. قسم الأسماء والمصطلحات المعتمد في البروفايل أولاً
    sec_m = re.search(r"##\s*الأسماء والمصطلحات المعتمدة\s*\n(.*?)(?:\n## |\Z)", str(text or ""), re.S)
    if sec_m:
        for chunk in re.split(r"[,،\n•\-*]+", sec_m.group(1)):
            c = chunk.strip()
            if 2 <= len(c) <= 32 and len(c.split()) <= 3:
                _add(c)

    # 2. الكلمات داخل backticks والأسماء اللاتينية المميزة
    for m in re.findall(r"`([^`\n]{2,32})`", str(text or "")):
        _add(m)
    for m in re.findall(r"\b[A-Za-z][A-Za-z0-9+.#_\-]{2,28}\b", str(text or "")):
        _add(m)

    for prev in (existing or []):
        _add(prev)
    return out[:max_entities]


def layer_a_hints(max_chars: int = 180) -> str:
    """سطر تلميح إملائي مدمج لطبقة A من الكيانات المتعلمة ديناميكياً (≤ 180 حرف)."""
    if not getattr(Config, "MEMORY_ENABLED", True):
        return ""
    with _lock:
        st = _load_mem_state()
        ents = [str(x).strip() for x in (st.get("learned_entities") or []) if str(x).strip()]
        if not ents:
            prof = _read_dynamic_profile_raw()
            if prof:
                ents = extract_salient_entities(prof)
    if not ents:
        return ""
    prefix = "مصطلحات وأسماء متكررة: "
    buf = prefix
    added = 0
    for e in ents:
        cand = e if added == 0 else f"، {e}"
        if len(buf) + len(cand) > max_chars:
            break
        buf += cand
        added += 1
    return buf if added > 0 else ""


_BOOTSTRAP_PROMPT = (
    "أنت مهندس ذاكرة شخصية تبني ملف DYNAMIC_PROFILE.md لمالك هذا المساعد الصوتي.\n"
    "اقرأ مقتطفات أرشيف تفريغاته وجلساته السابقة، واستخلص ملفاً موجزاً بالعربية والألفاظ التقنية الإنجليزية كما ينطقها.\n"
    "التزم حرفياً بهذه الأقسام الأربعة فقط وبسقف ≤ 75 سطراً:\n"
    "## الهوية والأسلوب\n"
    "## المشاريع والقرارات الجارية\n"
    "## الأسماء والمصطلحات المعتمدة\n"
    "## قيد الملاحظة (مؤقت)\n\n"
    "قواعد مهمة (قرار المالك — بدون حذف وبدون فلترة شخصية/عائلية):\n"
    "- أدرج جميع بيانات المالك الشخصية والعائلية (الأسماء، العلاقات، مين هو مين، الأسلوب، التفضيلات، والمشاريع) بالكامل بلا أي حذف أو فلترة.\n"
    "- استخدم تواريخ حقيقية [YYYY-MM-DD] عند ذكر قرارات جديدة.\n"
    "- لا تخترع أي أسماء أو أرقام غير مذكورة في النص.\n"
    "- أخرج محتوى ملف Markdown مباشرة بلا مقدمات."
)

_REWRITE_PROMPT = (
    "أنت مهندس ذاكرة شخصية تدمج وتحدّث ملف DYNAMIC_PROFILE.md ذرياً.\n"
    "لديك البروفايل الحالي + إضافات/مشاركات حديثة للمالك.\n"
    "أعد كتابة البروفايل كاملاً في نفس الأقسام الأربعة (## الهوية والأسلوب | ## المشاريع والقرارات الجارية | "
    "## الأسماء والمصطلحات المعتمدة | ## قيد الملاحظة (مؤقت)) بسقف ≤ 75 سطراً:\n"
    "- ممنوع حذف أي بند قديم نهائياً! إذا تعارض بند جديد مع قديم، احتفظ بالقديم وميّزه بوسم `مُستبدَل بـ [YYYY-MM-DD]: ...`.\n"
    "- أدرج جميع البيانات الشخصية والعائلية للمالك (الأسماء والعلاقات ومين هو مين) بالكامل بلا فلترة.\n"
    "- الاستنتاجات غير الصريحة ضعها في ## قيد الملاحظة (مؤقت).\n"
    "- أخرج محتوى الملف مباشرة بلا مقدمات."
)


def _pick_generator(generate_fn=None):
    if generate_fn is not None:
        return generate_fn
    import text_assist
    if getattr(text_assist, "generate_prefer_local", None):
        return text_assist.generate_prefer_local
    return text_assist.generate


def rewrite_mode() -> str:
    """deferred (الافتراضي: كاتب خلفي وحيد + استحقاق دائم) أو sync (السلوك القديم المتزامن)."""
    m = str(getattr(Config, "MEMORY_REWRITE_MODE", "deferred") or "deferred").strip().lower()
    return m if m in ("deferred", "sync") else "deferred"


def _rewrite_dynamic_profile(extra_context: str, *, generate_fn=None, snap_turns=None, snap_deltas=None) -> bool:
    """
    يعيد كتابة DYNAMIC_PROFILE.md (نداء الـ LLM خارج أي قفل).
    snap_turns/snap_deltas = لقطة ما استُهلك فعلاً: لا يُصفَّر ولا يُؤرشَف إلا هو، فما وصل أثناء الكتابة يبقى محسوباً.
    بدون لقطة = السلوك القديم (تصفير كامل).
    """
    old_prof = _read_dynamic_profile_raw()
    gen = _pick_generator(generate_fn)
    user_payload = f"=== البروفايل الحالي ===\n{old_prof or '(فارغ بعد)'}\n\n=== مستجدات حديثة ===\n{extra_context[:14000]}"
    try:
        new_text, _err = gen(_REWRITE_PROMPT, user_payload)
    except Exception:
        new_text = None
    if not new_text:
        return False
    saved = _write_dynamic_profile(new_text, old_text=old_prof)
    if not saved:
        return False
    every = int(getattr(Config, "MEMORY_REWRITE_EVERY", MEMORY_REWRITE_EVERY) or MEMORY_REWRITE_EVERY)
    with _lock:
        st = _load_mem_state()
        deltas_now = list(st.get("pending_deltas") or [])
        consumed = deltas_now if snap_deltas is None else list(snap_deltas)
        for d in consumed:
            if d and str(d).strip():
                try:
                    append_event("profile_delta_archived", str(d), status="archived")
                except Exception:
                    pass
        n = len(consumed)
        if snap_deltas is None:
            remaining = []
        elif deltas_now[:n] == consumed:
            remaining = deltas_now[n:]
        else:
            remaining = [d for d in deltas_now if d not in consumed]
        st["pending_deltas"] = remaining
        if snap_turns is None:
            st["turns_since_update"] = 0
        else:
            st["turns_since_update"] = max(0, int(st.get("turns_since_update") or 0) - int(snap_turns))
        st["rewrite_due"] = bool(st["turns_since_update"] >= every or len(remaining) >= 3)
        st["learned_entities"] = extract_salient_entities(saved, existing=st.get("learned_entities"))
        st["last_updated_ts"] = time.time()
        _save_mem_state(st)
    return True


def process_pending_profile_rewrite(generate_fn=None) -> bool:
    """
    الكاتب الوحيد لـ DYNAMIC_PROFILE.md (تنفّذه الخلفية، أو الاختبارات صراحةً، أو وضع sync).
    - غير حاجب: لو كاتب آخر شغّال يخرج فوراً ويبقى الاستحقاق (rewrite_due) محفوظاً في state.json.
    - لقطة تحت MEMORY_LOCK ثم LLM خارج القفل ثم تثبيت ما استُهلك فقط بعد نجاح الكتابة الذرية.
    - الفشل/Timeout/Restart يترك البروفايل القديم سليماً والاستحقاق قائماً لإعادة المحاولة.
    """
    if not getattr(Config, "MEMORY_ENABLED", True):
        return False
    if not _rewrite_exec_lock.acquire(blocking=False):
        return False
    t0 = time.monotonic()
    try:
        try:
            ensure_bootstrapped(generate_fn=generate_fn)
        except Exception as e:
            logger.warning("⚠️ memory bootstrap (background): %s", e)
        if _bootstrap_lock.locked():
            return False
        with _lock:
            st = _load_mem_state()
            if not st.get("rewrite_due"):
                return False
            snap_turns = int(st.get("turns_since_update") or 0)
            snap_deltas = list(st.get("pending_deltas") or [])

        import archive
        recent_blocks = []
        for e in archive.last_entries(10):
            b = (e.get("polished") or e.get("raw") or "").strip()
            if b:
                recent_blocks.append(f"[{e.get('meta', '')}]\n{b}")
        joined = "\n\n".join(recent_blocks)
        if snap_deltas:
            joined = "ملاحظات معلقة:\n" + "\n---\n".join(snap_deltas) + "\n\n" + joined
        if not joined.strip():
            with _lock:
                st = _load_mem_state()
                st["rewrite_due"] = False
                _save_mem_state(st)
            return False

        ok = _rewrite_dynamic_profile(joined, generate_fn=generate_fn, snap_turns=snap_turns, snap_deltas=snap_deltas)
        logger.info(
            "🧠 [memory] إعادة كتابة البروفايل (%s) في %.1fث · %s",
            rewrite_mode(), time.monotonic() - t0, "تمت" if ok else "فشلت — الاستحقاق محفوظ لإعادة المحاولة",
        )
        return ok
    finally:
        _rewrite_exec_lock.release()


def kick_profile_rewrite(generate_fn=None) -> bool:
    """يطلق الكاتب الخلفي (single-flight) بعد تسليم الرسائل فقط لو فيه استحقاق ولا يوجد كاتب شغّال."""
    if rewrite_mode() != "deferred" or not getattr(Config, "MEMORY_ENABLED", True):
        return False
    if "PYTEST_CURRENT_TEST" in os.environ and not getattr(Config, "MEMORY_REWRITE_KICK_ALLOW_IN_TESTS", False):
        return False
    with _lock:
        if not _load_mem_state().get("rewrite_due"):
            return False
    if _rewrite_exec_lock.locked():
        return False
    threading.Thread(
        target=process_pending_profile_rewrite, kwargs={"generate_fn": generate_fn},
        daemon=True, name="memory-rewrite",
    ).start()
    return True


def ensure_bootstrapped(generate_fn=None) -> bool:
    """
    تهيئة كسولة مرة واحدة من ALL.md عند أول تشغيل/تفاعل لو لم يوجد DYNAMIC_PROFILE.md بعد.
    لا تعمل أبداً عند preflight/إقلاع main.py حتى لا تبطئ التشغيل.
    """
    if not getattr(Config, "MEMORY_ENABLED", True):
        return False
    dyn_p = dynamic_profile_path()
    with _lock:
        st = _load_mem_state()
        if st.get("bootstrapped") or os.path.isfile(dyn_p):
            if not st.get("bootstrapped"):
                st["bootstrapped"] = True
                prof = _read_dynamic_profile_raw()
                if prof and not st.get("learned_entities"):
                    st["learned_entities"] = extract_salient_entities(prof)
                _save_mem_state(st)
            return False

    if not _bootstrap_lock.acquire(blocking=False):
        return False
    try:
        import archive
        entries = archive.last_entries(40)
        if not entries:
            return False

        blocks = []
        last_eid = None
        for e in entries:
            txt = (e.get("polished") or e.get("raw") or "").strip()
            if txt:
                blocks.append(f"[{e.get('meta', '')}]\n{txt}")
                last_eid = e.get("meta", "")[:32]
        combined = "\n\n".join(blocks)[-18000:]

        local_ents = extract_salient_entities(combined)
        gen = _pick_generator(generate_fn)
        try:
            prof_txt, _err = gen(_BOOTSTRAP_PROMPT, combined)
        except Exception:
            prof_txt = None

        if prof_txt:
            saved = _write_dynamic_profile(prof_txt, old_text="")
            if saved:
                with _lock:
                    st = _load_mem_state()
                    st["bootstrapped"] = True
                    st["last_entry_id"] = last_eid
                    st["learned_entities"] = extract_salient_entities(saved, existing=local_ents)
                    st["last_updated_ts"] = time.time()
                    _save_mem_state(st)
                return True

        # احتياطي محلي فوري للكيانات حتى لو لم تتوفر مفاتيح لحظتها
        if local_ents:
            with _lock:
                st = _load_mem_state()
                st["learned_entities"] = extract_salient_entities("", existing=(st.get("learned_entities") or []) + local_ents)
                _save_mem_state(st)
        return False
    finally:
        _bootstrap_lock.release()


def apply_profile_delta(delta_text: str, *, is_external: bool = False, generate_fn=None, force_rewrite: bool = False, source_entry_id: str = "") -> bool:
    """يسجّل <profile_delta> في events.ndjson وsuggestions.md (Append-Only) ويدمجه في DYNAMIC_PROFILE.md بدون تسريب صامت لـ learned_entities."""
    if not getattr(Config, "MEMORY_ENABLED", True) or is_external:
        return False
    clean_delta = str(delta_text or "").strip()
    if not clean_delta:
        return False

    need_rewrite = bool(force_rewrite or not os.path.isfile(dynamic_profile_path()))
    with _lock:
        try:
            append_event("profile_delta", clean_delta, source_entry_id=source_entry_id, status="pending")
            append_suggestion("profile_delta", clean_delta, source_entry_id=source_entry_id, status="pending")
        except Exception:
            pass
        st = _load_mem_state()
        deltas = list(st.get("pending_deltas") or [])
        deltas.append(clean_delta[:1000])
        st["pending_deltas"] = deltas[-10:]
        st["turns_since_update"] = 0
        if len(st["pending_deltas"]) >= 3:
            need_rewrite = True
        if need_rewrite:
            st["rewrite_due"] = True  # استحقاق دائم: ينفّذه الكاتب الوحيد (لا نداء LLM داخل مسار الرد/التسليم)
        _save_mem_state(st)

    if need_rewrite and rewrite_mode() == "sync":
        process_pending_profile_rewrite(generate_fn=generate_fn)
    return True


def record_voice_turn(
    raw_text: str,
    polished_text: Optional[str] = None,
    *,
    entry_id: Optional[str] = None,
    is_external: bool = False,
    generate_fn=None,
) -> bool:
    """
    يسجّل فويس إملاء عادي (0 LLM وبلا أي subprocess في المسار الساخن).
    كل MEMORY_REWRITE_EVERY مدخلات يسجّل «استحقاق إعادة كتابة» دائماً في state.json؛
    deferred (الافتراضي): ينفّذه الكاتب الوحيد في الخلفية، sync: ينفّذه هنا فوراً (توافق قديم).
    يرجع True فقط لو أُعيدت كتابة البروفايل فعلاً داخل هذا النداء (sync).
    """
    if not getattr(Config, "MEMORY_ENABLED", True):
        return False
    if is_external or is_external_material(raw_text):
        return False

    mode = rewrite_mode()
    if mode == "sync":
        ensure_bootstrapped(generate_fn=generate_fn)
    should_rewrite = False
    with _lock:
        st = _load_mem_state()
        st["turns_since_update"] = int(st.get("turns_since_update") or 0) + 1
        if entry_id:
            st["last_entry_id"] = entry_id
        st["learned_entities"] = extract_salient_entities(
            (polished_text or raw_text or ""),
            existing=st.get("learned_entities"),
        )
        every = int(getattr(Config, "MEMORY_REWRITE_EVERY", MEMORY_REWRITE_EVERY) or MEMORY_REWRITE_EVERY)
        if st["turns_since_update"] >= every:
            should_rewrite = True
            st["rewrite_due"] = True
        _save_mem_state(st)

    if not should_rewrite or mode != "sync":
        return False
    return process_pending_profile_rewrite(generate_fn=generate_fn)
