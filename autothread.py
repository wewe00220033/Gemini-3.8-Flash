# -*- coding: utf-8 -*-
"""
autothread.py — محرك الربط التلقائي للخيوط الصوتية (Auto-Connect) ومصنّف النية المحلي (P4-02).

المبادئ الحاكمة (Slim MVP · ملف 23):
1. حالة الخيوط التلقائية `status="auto"` معزولة تماماً في `SESSIONS_DIR/auto_threads.json` ولا تلمس `sessions.current_id()`.
2. الفويس اليتيم (`count == 1`) لا يُرقّى ولا يفتح ملف جلسة؛ تتفعل الاستمرارية فقط عند `count >= 2` (بدون أي مساس بنقاء طبقة A).
3. الفجوة الحقيقية تخصم مدة التسجيل: `real_gap = max(0, msg_ts - duration_sec - last_ts)` لحل خدعة `msg["date"]` مع الفويسات الطويلة.
4. لا يعتمد أبداً على LLM في قرار الربط أو تصنيف النية — حتمي 100% ومقيد زمنياً وذري الحفظ عبر `store.atomic_write_json`.
"""

import math
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from config import Config
import store

SCHEMA_VERSION = 1
MAX_TOKENS = 400
RECENT_MAX = 4
PASTE_MAX_CHARS = 8000
PASTE_MERGE_GAP_SEC = 3.0

_lock = threading.RLock()
_cache = None
_cache_path = None
_idf_cache = {"sig": None, "idf": {}, "doc_count": 0}

_AR_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_AR_WORD_RE = re.compile(r"[\u0621-\u064A]{2,}")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#._\-]{1,30}")

_AR_STOP_WORDS = frozenset({
    "في", "من", "على", "عن", "الي", "الى", "مع", "ده", "دي", "دا", "دول", "اللي", "اللي",
    "انا", "انت", "انتي", "انتوا", "احنا", "هو", "هي", "هم", "كان", "كانت", "يكون", "تكون",
    "بس", "بقى", "كده", "عشان", "علشان", "يعني", "تمام", "ماشي", "طيب", "طب", "كمان", "برضه",
    "برضو", "ولا", "ولو", "لو", "او", "و", "ثم", "حتى", "مش", "ممكن", "عندي", "عندك", "ليه",
    "ازاي", "ايه", "اي", "فين", "امتى", "لازم", "عايز", "عاوز", "حاجه", "حاجة", "بتاع", "بتاعه",
    "بتاعة", "جدا", "خالص", "قوي", "اوي", "هنا", "هناك", "كل", "بعض", "غير", "بين", "تحت", "فوق",
    "قبل", "بعد", "دلوقتي", "النهارده", "امبارح", "بكره", "بص", "شوف", "قول", "اعمل", "نعمل",
    "خلينا", "خليه", "نخلي", "بتعمل", "بيعمل", "الحته", "الموضوع", "النقطه", "دي", "ده",
    "يشتغل", "تشتغل", "يعطل", "تعطل", "الخلفيه", "خلفيه", "الشغل", "شغل", "بتاع", "واحد", "تاني", "تانيه",
})
_LATIN_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "this", "that", "from", "into", "have", "has", "not", "but",
})

# إشارات الاستكمال الخطابي في الفويسات القصيرة/المتتابعة بالضمائر (عند real_gap <= 300s)
_DISCOURSE_PREFIX_PHRASES = (
    "نقطه تانيه", "حاجه تانيه", "نفس الموضوع", "الحته دي", "الجزء ده", "الجزئيه دي",
    "بص بقى", "طب لو", "طيب لو", "طيب بص", "وبالنسبه ل", "بالنسبه ل", "على فكره",
    "كمان في", "برضه في", "برضو في", "وكمان لو", "ولو خلينا", "يعني لو", "الموضوع ده",
    "الموضوع دا", "البتاع ده", "كمل على", "استكمالا ل", "بالاضافه ل", "نرجع ل",
)
_DISCOURSE_LEAD_WORDS = frozenset({
    "طيب", "طب", "كمان", "برضه", "برضو", "وكمان", "وبرضه", "وبرضو",
    "وبعدين", "يعني", "فالمهم", "المهم", "المقصود", "قصدي", "نسيت", "افتكرت", "اضافه",
})

# عبارات توجيه الذاكرة الدائمة الصريح (NOTES.md فقط — لا يمس MEMORY.md)
_STRICT_MEMORY_PHRASES = (
    "احفظ ده عندك", "احفظ عندي", "احفظها عندك", "احفظ المعلومه", "احفظ في بروفايلي",
    "احفظ في البروفايل", "احفظ في الذاكره", "سجل ده عندك", "سجل عندك", "سجلها عندك",
    "سجل في بروفايلي", "سجل في البروفايل", "سجل في الذاكره", "خليك فاكر",
    "انسى موضوع", "امسح من بروفايلي", "شيل من بروفايلي",
    "حدث بروفايلي", "عدل بروفايلي", "ضيف لبروفايلي", "ضيف في بروفايلي",
)
_SOFT_MEMORY_PHRASES = (
    "افتكر دايما", "دايما خلي", "دايما اعمل", "من هنا ورايح", "اعتمد نهائي", "اعتمدنا نهائي",
)

# عبارات مخاطبة البوت المباشرة (في أول أو آخر 25 كلمة)
_ASK_BOT_PHRASES = (
    "يا بوت", "يابوت", "يا مساعد", "يا تليجرام", "يا شريك",
    "قولي رايك", "قول لي رايك", "ايه رايك", "رايك ايه", "تنصحني بايه", "تنصحني ب",
    "فكرني ب", "فكرني ايه", "تعرف ايه عن", "عارف ايه عن", "رد عليا", "جاوبني",
    "اشرحلي", "اشرح لي", "لخصلي", "لخص لي", "قارنلي", "اعمل لي مقارنه", "ساعدني يا بوت",
    "ابحث عن", "ابحثلي", "ابحث لي", "دور على", "دورلي", "هاتلي من جوجل", "شوف على النت",
    "معرفش دي ايه", "معرفش ايه الدنيا", "ظهرت لي رساله", "ظهرتلي رساله",
)

# فلتر حماية أسلوب الإملاء (اللازمات البلاغية وتوجيهات الوكلاء الخارجيين لا تفعل ask_bot وحدها)
_EXTERNAL_DICTATION_PHRASES = (
    "خش على ملف", "افتح ملف", "شغل pytest", "اعمل كوميت", "ارفع على جيت",
    "ابعت للوكيل", "اكتب برومبت", "قول للعميل", "ابعت للعميل",
)
_RHETORICAL_FILLERS = ("فاهم قصدي", "فاهمني", "معايا", "تمام كده", "صح كده", "وصلت")


def _state_path():
    return getattr(Config, "AUTOTHREAD_FILE", os.path.join(Config.SESSIONS_DIR, "auto_threads.json"))


def reset_cache():
    global _cache, _cache_path
    with _lock:
        _cache = None
        _cache_path = None
        _idf_cache["sig"] = None
        _idf_cache["idf"] = {}
        _idf_cache["doc_count"] = 0


def _default_state():
    return {"schema_version": SCHEMA_VERSION, "chats": {}}


def _load_state():
    global _cache, _cache_path
    path = _state_path()
    if _cache is not None and _cache_path == path:
        return _cache
    data = store.load_json_tolerant(path, default=_default_state(), schema_version=SCHEMA_VERSION)
    if not isinstance(data, dict) or not isinstance(data.get("chats"), dict):
        data = _default_state()
    _cache, _cache_path = data, path
    return data


def _save_state(data=None):
    data = data if data is not None else _cache
    if data is None:
        return
    try:
        store.atomic_write_json(_state_path(), data, schema_version=SCHEMA_VERSION)
    except Exception as e:  # pragma: no cover
        print(f"⚠️ autothread: تعذر الحفظ ({e})")


def _normalize_ar(text: str) -> str:
    clean = _AR_DIACRITICS_RE.sub("", str(text or ""))
    clean = clean.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    clean = clean.replace("ى", "ي").replace("ة", "ه")
    return clean


def _norm_phrases(items):
    return tuple(_normalize_ar(p).lower() for p in items)


_AR_STOP_WORDS = frozenset(_normalize_ar(w) for w in _AR_STOP_WORDS)
_DISCOURSE_LEAD_WORDS = frozenset(_normalize_ar(w) for w in _DISCOURSE_LEAD_WORDS)
_DISCOURSE_PREFIX_PHRASES = _norm_phrases(_DISCOURSE_PREFIX_PHRASES)
_STRICT_MEMORY_PHRASES = _norm_phrases(_STRICT_MEMORY_PHRASES)
_SOFT_MEMORY_PHRASES = _norm_phrases(_SOFT_MEMORY_PHRASES)
_ASK_BOT_PHRASES = _norm_phrases(_ASK_BOT_PHRASES)
_EXTERNAL_DICTATION_PHRASES = _norm_phrases(_EXTERNAL_DICTATION_PHRASES)
_RHETORICAL_FILLERS = _norm_phrases(_RHETORICAL_FILLERS)


def _strip_al(word: str) -> str:
    if len(word) >= 5 and word.startswith("ال"):
        return word[2:]
    return word


def extract_tokens(text: str, max_tokens: int = MAX_TOKENS) -> List[str]:
    """يستخرج التوكنات المميزة (عربية مطبعة + لاتينية تقنية) مع سقف O(n)."""
    if not text:
        return []
    norm = _normalize_ar(text)
    out: List[str] = []
    seen = set()

    for w in _AR_WORD_RE.findall(norm):
        if w in _AR_STOP_WORDS:
            continue
        stem = _strip_al(w)
        if stem in _AR_STOP_WORDS:
            continue
        if stem not in seen:
            seen.add(stem)
            out.append(stem)
            if len(out) >= max_tokens:
                return out

    for w in _LATIN_WORD_RE.findall(text):
        lw = w.lower()
        if lw in _LATIN_STOP_WORDS or lw in seen:
            continue
        seen.add(lw)
        out.append(lw)
        if len(out) >= max_tokens:
            return out

    return out


def jaccard_similarity(tokens_a: List[str], tokens_b: List[str]) -> float:
    sa, sb = set(tokens_a or ()), set(tokens_b or ())
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    if inter == 0:
        return 0.0
    union = len(sa | sb)
    return inter / union if union else 0.0


def _get_dynamic_idf() -> Dict[str, float]:
    """يبني جدول أوزان IDF كسولاً في الذاكرة من آخر مدخلات ALL.md (بلا أي قوائم كلمات ثابتة)."""
    all_md = os.path.join(getattr(Config, "TRANSCRIPTS_DIR", os.path.join(Config.DATA_DIR, "transcripts")), "ALL.md")
    try:
        st = os.stat(all_md)
        sig = (os.path.abspath(all_md), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _idf_cache.get("sig") == sig:
        return _idf_cache["idf"]

    df: Dict[str, int] = {}
    doc_count = 0
    try:
        with open(all_md, "rb") as f:
            tail_bytes = 40960
            if st.st_size > tail_bytes:
                f.seek(st.st_size - tail_bytes)
            chunk = f.read().decode("utf-8", errors="ignore")
        blocks = re.split(r"(?m)^## 🎙️ ", chunk)[-100:]
        for blk in blocks:
            raw_m = re.search(r"### الخام\s*\n(.*?)(?:\n### |\Z)", blk, re.S)
            text = raw_m.group(1) if raw_m else blk
            toks = set(extract_tokens(text, max_tokens=120))
            if not toks:
                continue
            doc_count += 1
            for t in toks:
                df[t] = df.get(t, 0) + 1
    except OSError:
        return {}

    idf: Dict[str, float] = {}
    if doc_count >= 3:
        for t, freq in df.items():
            idf[t] = math.log((doc_count + 1.0) / (freq + 1.0)) + 0.5
    _idf_cache["sig"] = sig
    _idf_cache["idf"] = idf
    _idf_cache["doc_count"] = doc_count
    return idf


def _is_salient_entity(tok: str, idf: Dict[str, float]) -> bool:
    if not tok:
        return False
    # الكلمات الإنجليزية التقنية أو الأسماء العربية الطويلة المميزة
    is_latin = ("a" <= tok[0] <= "z") or ("0" <= tok[0] <= "9")
    if is_latin and len(tok) >= 2:
        w = idf.get(tok, 1.4)
        return w >= 0.85
    if len(tok) >= 4:
        w = idf.get(tok, 1.1)
        return w >= 0.85
    return False


def _has_salient_topic_shift(cand_tokens: List[str], new_tokens: List[str], idf: Dict[str, float]) -> bool:
    """يرصد تحولاً موضوعياً حقيقياً ديناميكياً عند ظهور كيانات جديدة واضحة بلا أي تقاطع مع الخيط."""
    sal_a = {t for t in (cand_tokens or ()) if _is_salient_entity(t, idf)}
    sal_b = {t for t in (new_tokens or ()) if _is_salient_entity(t, idf)}
    if len(sal_a) < 2 or len(sal_b) < 2:
        return False
    if sal_a & sal_b:
        return False
    # تشديد بسيط: يشترط على الأقل 3 كيانات جديدة أو كيان لاتيني صريح لتجنب كسر فويسات الضمائر
    has_latin_b = any("a" <= t[0] <= "z" for t in sal_b)
    return len(sal_b) >= 3 or (has_latin_b and len(sal_b) >= 2)


def _has_discourse_continuation(raw_text: str) -> bool:
    norm = _normalize_ar(raw_text).lower()
    words = re.sub(r"[^\w\s]", " ", norm).split()[:15]
    if not words:
        return False
    head_str = " ".join(words)
    if words[0] in _DISCOURSE_LEAD_WORDS:
        return True
    if any(w in _DISCOURSE_LEAD_WORDS for w in words[:3]):
        return True
    return any(p in head_str for p in _DISCOURSE_PREFIX_PHRASES)


def _clip_tail(raw_text: str, max_chars: int) -> str:
    txt = " ".join(str(raw_text or "").split()).strip()
    if len(txt) <= max_chars:
        return txt
    tail = txt[-max_chars:]
    if " " in tail:
        first_sp = tail.find(" ")
        if 0 <= first_sp < len(tail) - 10:
            tail = tail[first_sp + 1 :]
    return tail.strip()


def _owns_message(cand: dict, reply_to_msg_id: Any) -> bool:
    if reply_to_msg_id is None:
        return False
    target = str(reply_to_msg_id)
    if cand.get("wave_card_mid") is not None and str(cand.get("wave_card_mid")) == target:
        return True
    for e in cand.get("entries") or ():
        for k in ("msg_id", "raw_msg_id", "polished_msg_id", "smart_msg_id"):
            if e.get(k) is not None and str(e.get(k)) == target:
                return True
    return False


def _retire_into_recent(chat_box: dict, cand: Optional[dict]) -> None:
    if not cand:
        return
    recent = [c for c in (chat_box.get("recent") or []) if c.get("id") != cand.get("id")]
    recent.insert(0, cand)
    chat_box["recent"] = recent[:RECENT_MAX]


def _merge_tokens(anchor: List[str], existing: List[str], new_tokens: List[str]) -> List[str]:
    merged: List[str] = []
    seen = set()
    # نبقي نواة الفويس الأول + أحدث توكنات السلسلة تحت سقف 400
    tail_budget = MAX_TOKENS - min(len(anchor), 120)
    recent_pool = list(new_tokens) + list(existing)
    for tok in recent_pool:
        if tok not in seen:
            seen.add(tok)
            merged.append(tok)
            if len(merged) >= tail_budget:
                break
    for tok in anchor[:120]:
        if tok not in seen:
            seen.add(tok)
            merged.append(tok)
            if len(merged) >= MAX_TOKENS:
                break
    return merged


def _sim_score(tokens: List[str], cand: dict) -> float:
    sim_recent = jaccard_similarity(tokens, cand.get("tokens") or [])
    sim_anchor = jaccard_similarity(tokens, cand.get("anchor_tokens") or [])
    return max(sim_recent, sim_anchor)


def _new_thread(now_ts: float, seq: Any, tokens: List[str], tail: str, domain: Optional[str],
                topic: Optional[str], entry_rec: Optional[dict]) -> dict:
    return {
        "id": f"th_{uuid.uuid4().hex[:8]}",
        "status": "auto",
        "created_ts": now_ts,
        "last_ts": now_ts,
        "last_seq": seq,
        "count": 1 if entry_rec is not None else 0,
        "anchor_tokens": list(tokens[:MAX_TOKENS]),
        "tokens": list(tokens[:MAX_TOKENS]),
        "tail": tail,
        "topic": topic if (topic and topic != "notes") else None,
        "domain": None,
        "entries": [entry_rec] if entry_rec is not None else [],
        "pastes": [],
        "wave_card_mid": None,
        "wave_last_count": 0,
    }


def observe(
    chat_id: Any,
    raw_text: str,
    *,
    entry_id: Optional[str] = None,
    msg_id: Any = None,
    msg_ts: Optional[float] = None,
    duration_sec: float = 0.0,
    reply_to_msg_id: Any = None,
    seq: Optional[int] = None,
    topic: Optional[str] = None,
) -> Dict[str, Any]:
    """
    يسجل ملاحظة فويس جديدة على حالة الدردشة ويحسم قرار الربط التلقائي محلياً بدون LLM.
    يرجع قاموس القرار متضمناً prev tail قبل تحديث الخيط بالنص الحالي منعاً للصدى الذاتي.
    """
    cid = str(chat_id if chat_id is not None else "default")
    now_ts = float(msg_ts if msg_ts is not None else time.time())
    dur = max(0.0, float(duration_sec or 0.0))
    voice_start_ts = max(0.0, now_ts - dur)

    gap_sec = float(getattr(Config, "THREAD_GAP_SEC", 900))
    disc_gap = float(getattr(Config, "THREAD_DISCOURSE_GAP_SEC", 300))
    max_voices = int(getattr(Config, "THREAD_MAX_VOICES", 5))
    tail_chars = int(getattr(Config, "THREAD_TAIL_CHARS", 280))
    join_min = float(getattr(Config, "THREAD_JOIN_MIN", 0.18))
    split_max = float(getattr(Config, "THREAD_SPLIT_MAX", 0.08))
    sticky_margin = float(getattr(Config, "STICKY_MARGIN", 0.06))
    pending_ttl = float(getattr(Config, "THREAD_PENDING_TTL_SEC", 1800))

    idf = _get_dynamic_idf()
    tokens = extract_tokens(raw_text)
    has_disc = _has_discourse_continuation(raw_text)
    new_tail = _clip_tail(raw_text, tail_chars)
    entry_rec = {
        "entry_id": entry_id,
        "msg_id": msg_id,
        "raw_msg_id": None,
        "polished_msg_id": None,
        "raw_preview": " ".join(str(raw_text or "").split())[:400],
        "polished_preview": "",
        "ts": now_ts,
        "duration_sec": dur,
    }

    with _lock:
        data = _load_state()
        chat_box = data["chats"].setdefault(cid, {"active": None, "recent": []})
        active = chat_box.get("active")
        recent = list(chat_box.get("recent") or [])

        # 1) أولوية Reply الصريح (يفحص active + recent حتى لو سبقت موجة أو انقطع السياق)
        reply_target = None
        if reply_to_msg_id is not None:
            if active and _owns_message(active, reply_to_msg_id):
                reply_target = ("active", active)
            else:
                for idx_r, rc in enumerate(recent):
                    if _owns_message(rc, reply_to_msg_id):
                        reply_target = (f"recent:{idx_r}", rc)
                        break

        retired_for_split = False
        chosen = None
        action = "fresh"
        reason = "no_active"
        reattached = False
        real_gap = 0.0

        if reply_target is not None:
            src_kind, cand = reply_target
            real_gap = max(0.0, voice_start_ts - float(cand.get("last_ts") or 0.0))
            if int(cand.get("count") or 0) < max_voices:
                if src_kind != "active":
                    chat_box["recent"] = [c for c in recent if c.get("id") != cand.get("id")]
                    if active:
                        _retire_into_recent(chat_box, active)
                    recent = list(chat_box.get("recent") or [])
                    reattached = True
                chosen = cand
                action = "join"
                reason = "reply"
            else:
                retired_for_split = True
                _retire_into_recent(chat_box, active)
                active = None
                recent = list(chat_box.get("recent") or [])
                reason = "max_voices"

        # 2) تقييم الخيط النشط إذا لم يحسم Reply القرار
        if chosen is None and active is not None:
            real_gap = max(0.0, voice_start_ts - float(active.get("last_ts") or 0.0))
            seq_backwards = seq is not None and active.get("last_seq") is not None and seq < active["last_seq"]
            if real_gap > pending_ttl:
                _retire_into_recent(chat_box, active)
                chat_box["active"] = None
                active = None
                recent = list(chat_box.get("recent") or [])
                reason = "pending_ttl_expired"
            elif int(active.get("count") or 0) == 0:
                # حاوية لصق صامت فقط بلا فويس بعد -> أول فويس يرث الملصوقات ويبدأ 1
                chosen = active
                action = "fresh"
                reason = "attach_to_paste_container"
            elif seq_backwards:
                retired_for_split = True
                _retire_into_recent(chat_box, active)
                chat_box["active"] = None
                active = None
                recent = list(chat_box.get("recent") or [])
                reason = "seq_regression"
            elif int(active.get("count") or 0) >= max_voices:
                retired_for_split = True
                _retire_into_recent(chat_box, active)
                chat_box["active"] = None
                active = None
                recent = list(chat_box.get("recent") or [])
                reason = "max_voices"
            else:
                sim_recent = jaccard_similarity(tokens, active.get("tokens") or [])
                sim_anchor = jaccard_similarity(tokens, active.get("anchor_tokens") or [])
                sim = max(sim_recent, sim_anchor)
                topic_shift = _has_salient_topic_shift(
                    active.get("tokens") or active.get("anchor_tokens") or [], tokens, idf
                )
                drift_block = (
                    int(active.get("count") or 0) >= 2
                    and sim_anchor == 0.0
                    and sim_recent < join_min
                    and not (real_gap <= disc_gap and has_disc)
                )

                join_ok = False
                if topic_shift:
                    reason = "topic_shift"
                elif drift_block:
                    reason = "anchor_drift"
                elif real_gap <= disc_gap and has_disc:
                    join_ok = True
                    reason = "discourse_continuation"
                elif sim <= split_max:
                    reason = "lexical_split"
                elif real_gap <= gap_sec:
                    if sim >= join_min:
                        join_ok = True
                        reason = "lexical_gap"
                    elif real_gap <= disc_gap and (
                        sim >= max(0.0, join_min - sticky_margin)
                        or (topic and topic != "notes" and topic == active.get("topic"))
                    ):
                        join_ok = True
                        reason = "grey_sticky"
                    else:
                        reason = "grey_split"
                elif sim >= (join_min + sticky_margin):
                    join_ok = True
                    reason = "strong_lexical"
                else:
                    reason = "gap_split"

                if join_ok:
                    chosen = active
                    action = "join"
                else:
                    retired_for_split = True
                    _retire_into_recent(chat_box, active)
                    chat_box["active"] = None
                    active = None
                    recent = list(chat_box.get("recent") or [])

        # 3) فحص قائمة recent للعودة بعد فويس عابر (A1 -> A2 -> B -> A3)
        if chosen is None and active is None and reply_target is None:
            for idx_r, rc in enumerate(recent):
                if int(rc.get("count") or 0) == 0 or int(rc.get("count") or 0) >= max_voices:
                    continue
                rc_gap = max(0.0, voice_start_ts - float(rc.get("last_ts") or 0.0))
                if rc_gap > pending_ttl:
                    continue
                if _has_salient_topic_shift(rc.get("tokens") or rc.get("anchor_tokens") or [], tokens, idf):
                    continue
                if _sim_score(tokens, rc) >= join_min:
                    chosen = rc
                    recent = [c for j, c in enumerate(recent) if j != idx_r]
                    chat_box["recent"] = recent[:RECENT_MAX]
                    action = "join"
                    reason = "reattach_recent"
                    reattached = True
                    real_gap = rc_gap
                    break

        # 4) تطبيق القرار وحفظ الحالة ذرياً
        prev_tail = (chosen.get("tail") or "") if (chosen is not None and action == "join") else ""
        if chosen is not None:
            chosen["count"] = int(chosen.get("count") or 0) + 1
            chosen["last_ts"] = max(float(chosen.get("last_ts") or 0.0), now_ts)
            if seq is not None:
                chosen["last_seq"] = seq
            if action == "fresh" and not chosen.get("anchor_tokens"):
                chosen["anchor_tokens"] = list(tokens[:MAX_TOKENS])
            chosen["tokens"] = _merge_tokens(chosen.get("anchor_tokens") or [], chosen.get("tokens") or [], tokens)
            chosen["tail"] = new_tail
            if topic and topic != "notes":
                chosen["topic"] = topic
            chosen.setdefault("entries", []).append(entry_rec)
            chat_box["active"] = chosen
            chat_box["recent"] = recent[:RECENT_MAX]
            out_th = chosen
        else:
            action = "split" if retired_for_split else "fresh"
            if reason == "no_active" and action == "split":
                reason = "split_new"
            fresh_th = _new_thread(now_ts, seq, tokens, new_tail, None, topic, entry_rec)
            chat_box["active"] = fresh_th
            chat_box["recent"] = recent[:RECENT_MAX]
            out_th = fresh_th

        _save_state(data)
        return {
            "thread_id": out_th["id"],
            "action": action,
            "reason": reason,
            "count": int(out_th.get("count") or 1),
            "promoted": int(out_th.get("count") or 1) >= 2,
            "status": "auto",
            "tail": prev_tail,
            "real_gap": round(real_gap, 3),
            "reattached": reattached,
            "topic": out_th.get("topic"),
            "domain": out_th.get("domain"),
            "pastes": list(out_th.get("pastes") or []),
            "entries_count": len(out_th.get("entries") or []),
        }


def tail_for_polish(chat_id: Any) -> str:
    """يرجع ذيل الخيط النشط (لطبقة B فقط) متى كان الخيط مُرقّى (`count >= 2`)، وإلا سلسلة فارغة."""
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        active = (data.get("chats", {}).get(cid) or {}).get("active")
        if not active or int(active.get("count") or 0) < 2:
            return ""
        return str(active.get("tail") or "")


def record_message_ids(
    chat_id: Any,
    entry_id: Optional[str] = None,
    *,
    raw_msg_id: Any = None,
    polished_msg_id: Any = None,
    smart_msg_id: Any = None,
    thread_id: Optional[str] = None,
    wave_card_mid: Any = None,
) -> bool:
    """يربط معرفات رسائل تليجرام الخارجة بأصحابها داخل الخيط لالتقاط Reply المستخدم لاحقاً."""
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        chat_box = data.get("chats", {}).get(cid)
        if not chat_box:
            return False
        candidates = []
        if chat_box.get("active"):
            candidates.append(chat_box["active"])
        candidates.extend(chat_box.get("recent") or [])
        updated = False
        for th in candidates:
            if thread_id and th.get("id") != thread_id:
                continue
            if wave_card_mid is not None and thread_id and th.get("id") == thread_id:
                th["wave_card_mid"] = wave_card_mid
                updated = True
            if entry_id:
                for ent in reversed(th.get("entries") or []):
                    if ent.get("entry_id") == entry_id:
                        if raw_msg_id is not None:
                            ent["raw_msg_id"] = raw_msg_id
                        if polished_msg_id is not None:
                            ent["polished_msg_id"] = polished_msg_id
                        if smart_msg_id is not None:
                            ent["smart_msg_id"] = smart_msg_id
                        updated = True
                        break
            if updated:
                break
        if updated:
            _save_state(data)
        return updated


def update_entry_result(
    chat_id: Any,
    thread_id: Optional[str],
    entry_id: Optional[str],
    *,
    polished_preview: Optional[str] = None,
    topic: Optional[str] = None,
) -> bool:
    """يحدّث معاينة المنظم والموضوع المعتمد بعد عبور الحراس."""
    if not thread_id:
        return False
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        chat_box = data.get("chats", {}).get(cid)
        if not chat_box:
            return False
        candidates = []
        if chat_box.get("active"):
            candidates.append(chat_box["active"])
        candidates.extend(chat_box.get("recent") or [])
        for th in candidates:
            if th.get("id") != thread_id:
                continue
            changed = False
            if topic and topic != "notes":
                th["topic"] = topic
                changed = True
            if polished_preview and entry_id:
                snippet = " ".join(str(polished_preview).split())[:500]
                for ent in reversed(th.get("entries") or []):
                    if ent.get("entry_id") == entry_id:
                        ent["polished_preview"] = snippet
                        changed = True
                        break
            if changed:
                _save_state(data)
            return changed
    return False


def retire_chat(chat_id: Any = None) -> None:
    """يُنهي الخيط النشط (عند /new_session أو /resume) حتى لا يتداخل مع الجلسة اليدوية."""
    with _lock:
        data = _load_state()
        chats = data.get("chats") or {}
        targets = [str(chat_id)] if chat_id is not None else list(chats.keys())
        changed = False
        for cid in targets:
            box = chats.get(cid)
            if box and box.get("active"):
                _retire_into_recent(box, box.get("active"))
                box["active"] = None
                changed = True
        if changed:
            _save_state(data)


def get_chat_state(chat_id: Any) -> Dict[str, Any]:
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        box = (data.get("chats") or {}).get(cid) or {"active": None, "recent": []}
        return {
            "active": dict(box["active"]) if box.get("active") else None,
            "recent": [dict(r) for r in (box.get("recent") or [])],
        }


def get_thread(chat_id: Any, thread_id: str) -> Optional[Dict[str, Any]]:
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        box = (data.get("chats") or {}).get(cid) or {}
        if box.get("active") and box["active"].get("id") == thread_id:
            return dict(box["active"])
        for r in box.get("recent") or []:
            if r.get("id") == thread_id:
                return dict(r)
        return None


def classify_turn_detail(raw_text: str, is_reply_to_bot: bool = False) -> Dict[str, str]:
    """
    مصنف نية محلي حتمي 100% (بلا LLM):
    - memory_update: طلب حفظ/تعديل صريح في NOTES.md.
    - ask_bot: Reply على رسالة البوت أو نداء/استشارة صريحة للبوت في أول/آخر 25 كلمة.
    - dictate: إملاء خارجي افتراضياً (محمي بفلتر اللازمات الكلامية «فاهم قصدي؟» وأوامر البرمجة).
    """
    norm = _normalize_ar(raw_text).lower()
    words = re.sub(r"[^\w\s]", " ", norm).split()
    edge_text = " ".join(words[:25] + (words[-25:] if len(words) > 25 else []))
    full_head = " ".join(words[:35])
    has_external_veto = any(p in norm for p in _EXTERNAL_DICTATION_PHRASES)

    for phrase in _STRICT_MEMORY_PHRASES:
        if phrase in edge_text or phrase in full_head:
            return {"intent": "memory_update", "reason": "explicit_memory_directive"}

    for phrase in _SOFT_MEMORY_PHRASES:
        if (phrase in edge_text or phrase in full_head) and (is_reply_to_bot or not has_external_veto):
            return {"intent": "memory_update", "reason": "soft_memory_directive"}

    if is_reply_to_bot:
        return {"intent": "ask_bot", "reason": "reply_to_bot"}

    for phrase in _ASK_BOT_PHRASES:
        if phrase in edge_text:
            return {"intent": "ask_bot", "reason": f"explicit_address:{phrase}"}

    if has_external_veto or any(p in norm for p in _RHETORICAL_FILLERS):
        return {"intent": "dictate", "reason": "dictation_veto"}

    return {"intent": "dictate", "reason": "default_dictate"}


def classify_turn_local(raw_text: str, is_reply_to_bot: bool = False) -> str:
    """واجهة مختصرة ترجع التصنيف مباشرة: 'dictate' | 'ask_bot' | 'memory_update'."""
    return classify_turn_detail(raw_text, is_reply_to_bot=is_reply_to_bot)["intent"]


# ======================================================================
# P4-03 / P4-04 — النصوص الملصوقة، سياق الموجة، وبطاقة التعديل في المكان
# ======================================================================
def append_paste(chat_id: Any, text: str, msg_id: Any = None, msg_ts: Optional[float] = None) -> Dict[str, Any]:
    """
    يحفظ نصاً ملصوقاً أو محوّلاً داخل الخيط النشط (بصفر LLM).
    لو وصلت رسالتان ملصوقتان خلال <= 3 ثوانٍ (تقسيم رسالة طويلة)، يدمجهما في نفس المدخل ويرجع ack_mid للتعديل.
    """
    cid = str(chat_id if chat_id is not None else "default")
    now_ts = float(msg_ts if msg_ts is not None else time.time())
    clean = str(text or "").strip()
    pending_ttl = float(getattr(Config, "THREAD_PENDING_TTL_SEC", 1800))

    with _lock:
        data = _load_state()
        chat_box = data["chats"].setdefault(cid, {"active": None, "recent": []})
        active = chat_box.get("active")
        if active is not None:
            gap = max(0.0, now_ts - float(active.get("last_ts") or 0.0))
            if gap > pending_ttl:
                _retire_into_recent(chat_box, active)
                chat_box["active"] = None
                active = None

        if active is None:
            toks = extract_tokens(clean)
            active = _new_thread(now_ts, None, toks, _clip_tail(clean, 280), None, None, None)
            chat_box["active"] = active

        pastes = active.setdefault("pastes", [])
        merged = False
        merge_ack_mid = None
        if pastes and abs(now_ts - float(pastes[-1].get("ts") or 0.0)) <= PASTE_MERGE_GAP_SEC:
            prev = pastes[-1]
            combined = (prev.get("text") or "") + "\n" + clean
            prev["text"] = combined[:PASTE_MAX_CHARS]
            prev["ts"] = now_ts
            if msg_id is not None:
                prev.setdefault("msg_ids", []).append(msg_id)
            merged = True
            merge_ack_mid = prev.get("ack_mid")
            out_paste = prev
        else:
            rec = {
                "paste_id": f"p_{uuid.uuid4().hex[:6]}",
                "text": clean[:PASTE_MAX_CHARS],
                "ts": now_ts,
                "msg_id": msg_id,
                "msg_ids": [msg_id] if msg_id is not None else [],
                "ack_mid": None,
            }
            pastes.append(rec)
            if len(pastes) > 5:
                del pastes[:-5]
            out_paste = rec

        active["last_ts"] = max(float(active.get("last_ts") or 0.0), now_ts)
        _save_state(data)
        return {
            "thread_id": active["id"],
            "paste_id": out_paste["paste_id"],
            "merged": merged,
            "merge_ack_mid": merge_ack_mid,
            "chars": len(out_paste["text"]),
            "total_pastes": len(pastes),
        }


def set_paste_ack_mid(chat_id: Any, thread_id: str, paste_id: str, ack_mid: Any) -> bool:
    if ack_mid is None:
        return False
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        box = (data.get("chats") or {}).get(cid) or {}
        th = box.get("active")
        if not th or th.get("id") != thread_id:
            return False
        for p in reversed(th.get("pastes") or []):
            if p.get("paste_id") == paste_id:
                p["ack_mid"] = ack_mid
                _save_state(data)
                return True
        return False


def set_wave_card_mid(chat_id: Any, thread_id: str, wave_mid: Any, entry_count: Optional[int] = None) -> bool:
    if not thread_id or wave_mid is None:
        return False
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        box = (data.get("chats") or {}).get(cid) or {}
        candidates = ([box["active"]] if box.get("active") else []) + list(box.get("recent") or [])
        for th in candidates:
            if th.get("id") == thread_id:
                th["wave_card_mid"] = wave_mid
                if entry_count is not None:
                    th["wave_last_count"] = int(entry_count)
                _save_state(data)
                return True
        return False


def get_recent_context_block(chat_id: Any, thread_id: Optional[str] = None, max_chars: int = 8000) -> str:
    """يبني كتلة سياق مرتبة زمنياً من الخيط النشط (أو المحدد) شاملة الفويسات والملصوقات."""
    cid = str(chat_id if chat_id is not None else "default")
    with _lock:
        data = _load_state()
        box = (data.get("chats") or {}).get(cid) or {}
        th = None
        if thread_id:
            th = get_thread(cid, thread_id)
        elif box.get("active"):
            th = box["active"]
        elif box.get("recent"):
            th = box["recent"][0]
        if not th:
            return ""
        parts: List[str] = []
        for idx, p in enumerate(th.get("pastes") or [], 1):
            txt = (p.get("text") or "").strip()
            if txt:
                parts.append(f"[📎 نص ملصوق {idx}]\n{txt[:2500]}")
        for idx, e in enumerate(th.get("entries") or [], 1):
            body = (e.get("polished_preview") or e.get("raw_preview") or "").strip()
            if body:
                parts.append(f"[🎙️ فويس {idx}]\n{body}")
        joined = "\n\n".join(parts)
        return joined[-max_chars:] if len(joined) > max_chars else joined


def active_terms_hint(chat_id: Any = None, max_chars: int = 160) -> str:
    """تلميح مصطلحات مرقّى (فقط للخيوط >= 2 فويس) لحقنه اختيارياً دون تلويث الفويس الأول."""
    if chat_id is None:
        return ""
    cid = str(chat_id)
    with _lock:
        data = _load_state()
        active = ((data.get("chats") or {}).get(cid) or {}).get("active")
        if not active or int(active.get("count") or 0) < 2:
            return ""
        toks = [t for t in (active.get("tokens") or []) if len(t) >= 3][:12]
        if not toks:
            return ""
        line = "مصطلحات الخيط الجاري: " + ", ".join(toks)
        return line[:max_chars]
