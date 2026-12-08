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
import time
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
_bootstrap_lock = threading.Lock()
_cached_owner_ctx: Optional[str] = None
_cached_owner_sig = None
_last_check_mono: float = 0.0


def reset_state():
    """إعادة ضبط حالة الكاش والمراقب (للاختبارات)."""
    global _cached_owner_ctx, _cached_owner_sig, _last_check_mono
    with _lock:
        _cached_owner_ctx = None
        _cached_owner_sig = None
        _last_check_mono = 0.0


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
            return rev_path
        except OSError as e_w:
            logger.warning("فشل كتابة review/%s.md: %s", prev_week_str, e_w)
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


def is_external_material(raw_text: str, *, is_forwarded: bool = False, is_pasted: bool = False) -> bool:
    """الحاجز 1 ضد تسمم الذاكرة: يحجب المحوّل والملصوق وحوارات المتكلمين المتعددين."""
    if is_forwarded or is_pasted:
        return True
    matches = _SPEAKER_TAG_MULTI_RE.findall(str(raw_text or ""))
    distinct = {a or b for a, b in matches if (a or b)}
    return len(distinct) >= 2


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


def _write_dynamic_profile(new_text: str, old_text: str = "") -> Optional[str]:
    global _cached_owner_sig, _last_check_mono
    valid = validate_profile_text(new_text, old_text=old_text)
    if not valid:
        return None
    p = dynamic_profile_path()
    try:
        store.atomic_write_text(p, valid + "\n", mode=0o600, fsync=True)
        with _lock:
            _cached_owner_sig = None
            _last_check_mono = 0.0
        return valid
    except OSError as e:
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
    "قواعد صارمة (حماية من التسمم):\n"
    "- استخلص فقط ما يخص المالك نفسه أو أسرته أو أسلوبه وتفضيلاته ومشاريعه الدائمة.\n"
    "- تجاهل تماماً تفاصيل الصفقات الفردية مع العملاء أو أوامر تعديل سطر عابر لوكيل خارجي.\n"
    "- لا تخترع أي أسماء أو أرقام غير مذكورة في النص.\n"
    "- أخرج محتوى ملف Markdown مباشرة بلا مقدمات."
)

_REWRITE_PROMPT = (
    "أنت مهندس ذاكرة شخصية تدمج وتحدّث ملف DYNAMIC_PROFILE.md ذرياً.\n"
    "لديك البروفايل الحالي + إضافات/مشاركات حديثة للمالك.\n"
    "أعد كتابة البروفايل كاملاً في نفس الأقسام الأربعة (## الهوية والأسلوب | ## المشاريع والقرارات الجارية | "
    "## الأسماء والمصطلحات المعتمدة | ## قيد الملاحظة (مؤقت)) بسقف ≤ 75 سطراً:\n"
    "- احذف البنود القديمة التي تم تعديلها أو التراجع عنها.\n"
    "- الاستنتاجات غير الصريحة ضعها في ## قيد الملاحظة (مؤقت) ولا ترقّها إلا إذا تكررت.\n"
    "- تجاهل المعاملات التجارية الفردية للعملاء والأوامر المؤقتة الموجهة لوكيل خارجي.\n"
    "- أخرج محتوى الملف مباشرة بلا مقدمات."
)


def _pick_generator(generate_fn=None):
    if generate_fn is not None:
        return generate_fn
    import text_assist
    if getattr(text_assist, "generate_prefer_local", None):
        return text_assist.generate_prefer_local
    return text_assist.generate


def _rewrite_dynamic_profile(extra_context: str, *, generate_fn=None) -> bool:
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
    with _lock:
        st = _load_mem_state()
        st["turns_since_update"] = 0
        st["pending_deltas"] = []
        st["learned_entities"] = extract_salient_entities(saved, existing=st.get("learned_entities"))
        st["last_updated_ts"] = time.time()
        _save_mem_state(st)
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


def apply_profile_delta(delta_text: str, *, is_external: bool = False, generate_fn=None, force_rewrite: bool = False) -> bool:
    """يدمج <profile_delta> المجاني من المساعد أو الموجة في DYNAMIC_PROFILE.md بأقل كوتا."""
    if not getattr(Config, "MEMORY_ENABLED", True) or is_external:
        return False
    clean_delta = str(delta_text or "").strip()
    if not clean_delta:
        return False

    need_rewrite = bool(force_rewrite or not os.path.isfile(dynamic_profile_path()))
    deltas_text = ""
    with _lock:
        st = _load_mem_state()
        st["learned_entities"] = extract_salient_entities(clean_delta, existing=st.get("learned_entities"))
        deltas = list(st.get("pending_deltas") or [])
        deltas.append(clean_delta[:1000])
        st["pending_deltas"] = deltas[-5:]
        st["turns_since_update"] = 0
        if len(st["pending_deltas"]) >= 3:
            need_rewrite = True
        deltas_text = "\n---\n".join(st["pending_deltas"])
        _save_mem_state(st)

    if need_rewrite:
        if _rewrite_dynamic_profile(deltas_text, generate_fn=generate_fn):
            return True
    return True


def record_voice_turn(
    raw_text: str,
    polished_text: Optional[str] = None,
    *,
    entry_id: Optional[str] = None,
    is_external: bool = False,
    generate_fn=None,
) -> bool:
    """يسجّل فويس إملاء عادي (0 LLM)؛ كل 8 مدخلات يدمجها تلقائياً في الخلفية بأقل كوتا."""
    if not getattr(Config, "MEMORY_ENABLED", True):
        return False
    if is_external or is_external_material(raw_text):
        return False

    ensure_bootstrapped(generate_fn=generate_fn)
    should_rewrite = False
    pending_ctx = ""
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
            pending_ctx = "\n---\n".join(st.get("pending_deltas") or [])
        _save_mem_state(st)

    if not should_rewrite:
        return False

    import archive
    recent_blocks = []
    for e in archive.last_entries(10):
        b = (e.get("polished") or e.get("raw") or "").strip()
        if b:
            recent_blocks.append(f"[{e.get('meta', '')}]\n{b}")
    joined = "\n\n".join(recent_blocks)
    if pending_ctx:
        joined = f"ملاحظات معلقة:\n{pending_ctx}\n\n" + joined
    if not joined.strip():
        return False
    return _rewrite_dynamic_profile(joined, generate_fn=generate_fn)
