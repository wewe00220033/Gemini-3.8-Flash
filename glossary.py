# -*- coding: utf-8 -*-
"""
القاموس المخصص (Glossary) — مواصفة 05 (المرحلة 3a).

الهدف: تحويل ألقاب المالك وكلماته المنطوقة إلى المصطلح الصحيح **بأمان**، بلا "بحث واستبدال أعمى".

- نوعان: `spelling` (تصحيح إملائي — يُطبَّق على الخام والمنظم) و`alias` (لقب/كناية — المنظم فقط افتراضياً؛
  الخام يبقى كما نُطق = أمانة النص).
- `scope` لكل مدخل: both / polished_only / raw_only.
- مطابقة بحدود الكلمة مع السوابق العربية (و/ف/ب/ل/ال/وال/بال/لل)، متصلة أو بمسافة واحدة؛ قبل بديل لاتيني: وصلة «ـ » للسوابق المتصلة ومسافة لـ و/ف، والعربية بلا تغيير.
- تطبيع الهمزات/الياء/التاء المربوطة في **المطابقة فقط** لا في النص الناتج.
- `context_rules`: {"if_near_any": [...], "then": "skip" | "apply"} ضمن ±5 كلمات (أوبس قرب "ستوديو" = OBS لا Opus).
  و`where` اختياري: "anywhere" = النص كله · "next"/"prev" = الكلمة اللي بعده/قبله بالظبط (كلمة كاملة). و`no_al`: true = القاعدة للفظ من غير «ال»
  («ماوس» بتاع Meta بتتقال من غير ال، و«الماوس» غالباً ماوس الكمبيوتر).
- الأنماط الأطول أولاً (منع "فلاش" من أكل "فلاش لايت").
- `hits` يزداد عند كل استبدال؛ `status`: confirmed / pending (المعلَّق لا يُطبَّق حتى يؤكده المالك).
- تعديلات البوت (/add_word و/confirm_word و/del_word) في `state/glossary_local.json` برّه Git، وبتتركّب فوق `glossary.json` عند التحميل (T-245).
- ملف تالف → الافتراضي يُحمَّل ويُبلَّغ (on_corrupt) ولا انهيار. Thread-safe (RLock) وكتابة ذرية.
"""

import copy
import logging
import os
import re
import json
import threading
from datetime import datetime, timezone

from config import Config
from hot_reload import FileStampWatcher
import store

logger = logging.getLogger("alsami.glossary")


def _audit(action, **fields):
    """09 §2 قناة audit: لا تكسر العملية أبداً لو فشل التسجيل."""
    try:
        import audit
        audit.record(action, **fields)
    except Exception:
        pass

SCHEMA_VERSION = 1
PREFIXES = ("وبال", "فبال", "وكال", "فكال", "ولل", "فلل", "وال", "بال", "لل", "كال", "ال", "و", "ف", "ب", "ل")
_PREFIX_RE = "(?:" + "|".join(sorted(PREFIXES, key=len, reverse=True)) + ")"
# حدود الكلمة: حروف عربية (الأحرف فقط — لا علامات الترقيم العربية مثل ، ؛ ؟) + \w
_AR_LETTER = r"\u0621-\u064A\u066E-\u06D3"
_WB_L = r"(?<![\w" + _AR_LETTER + r"])"
_WB_R = r"(?![\w" + _AR_LETTER + r"])"
_NEAR_WORDS = 5

# القيم الافتراضية: المؤكد فقط (05 §1)؛ غير المؤكد pending ليؤكده المالك من البوت
DEFAULT_ENTRIES = [
    {"id": "g_001", "patterns": ["شلبي", "شلباي", "شلبى"], "replacement": "ChatGPT",
     "kind": "alias", "scope": "polished_only", "status": "confirmed", "context_rules": []},
    {"id": "g_002", "patterns": ["جرافيك", "انتي جرافيتي", "أنتي جرافيتي", "AntiGrafitti", "Antigrafitti"],
     "replacement": "Antigravity", "kind": "spelling", "scope": "both", "status": "confirmed",
     "context_rules": [{"if_near_any": ["جرافيكس", "تصميم", "ديزاين", "كارت"], "then": "skip"}]},
    {"id": "g_003", "patterns": ["فلاش"], "replacement": "Gemini Flash",
     "kind": "alias", "scope": "polished_only", "status": "confirmed",
     "context_rules": [{"if_near_any": ["فلاشة", "يو اس بي", "USB", "ميموري", "لايت"], "then": "skip"}]},
    {"id": "g_004", "patterns": ["سانتا"], "replacement": "Sonnet",
     "kind": "alias", "scope": "polished_only", "status": "confirmed",
     "context_rules": [{"if_near_any": ["كلوز", "كريسماس", "بابا نويل"], "then": "skip"}]},
    {"id": "g_005", "patterns": ["أوبس", "اوبس", "أوبوس", "اوبوس"], "replacement": "Opus",
     "kind": "alias", "scope": "polished_only", "status": "confirmed",
     "context_rules": [{"if_near_any": ["ستوديو", "تسجيل الشاشة", "بث", "استريم"], "then": "skip"}]},
    # غير مؤكد المقصود (05 §1) — معلَّق حتى يؤكده المالك (/glossary يعرضه بعلامة ⏳)
    {"id": "g_006", "patterns": ["فابل", "فافل"], "replacement": "?", "kind": "alias", "scope": "polished_only",
     "status": "pending", "context_rules": [], "note": "المالك: «تبع كلود — ف أ ب ل». المقصود غير مؤكد (Claude Code؟)"},
    {"id": "g_007", "patterns": ["أسترا", "استرا", "أسترال", "استرال"], "replacement": "?", "kind": "alias", "scope": "polished_only",
     "status": "pending", "context_rules": [], "note": "المالك: «تبع ChatGPT». المقصود غير مؤكد"},
    {"id": "g_008", "patterns": ["موديل"], "replacement": "Model", "kind": "spelling",
     "scope": "both", "status": "confirmed",
     "context_rules": [{"if_near_any": ["عربية", "عربيه", "سيارة", "سياره", "موتوسيكل", "فستان", "ماركة"], "then": "skip"}]},
    {"id": "g_009", "patterns": ["موديلين", "موديلات", "موديلز"], "replacement": "Models", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_010", "patterns": ["أوتبوت", "اوتبوت", "أوت بوت", "اوت بوت"], "replacement": "Output", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_011", "patterns": ["اي بي كي", "ايه بي كي", "إي بي كي", "اي بي كيه"], "replacement": "API Key", "kind": "spelling",
     "scope": "both", "status": "confirmed",
     "context_rules": [{"if_near_any": ["تطبيق", "أندرويد", "تثبيت", "apk"], "then": "skip"}]},
    {"id": "g_012", "patterns": ["توكن", "توكين"], "replacement": "Token", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_013", "patterns": ["توكنات", "توكينات", "توكنز", "توكينز"], "replacement": "Tokens", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_014", "patterns": ["سكريبت", "اسكربت", "سكربت", "اسكريبت"], "replacement": "Script", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_015", "patterns": ["بروكسي", "بروكسى"], "replacement": "Proxy", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_016", "patterns": ["تيمب", "تمب"], "replacement": "Temp", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
    {"id": "g_017", "patterns": ["جيسون", "جايسون", "چيسون"], "replacement": "JSON", "kind": "spelling",
     "scope": "both", "status": "confirmed", "context_rules": []},
]

_NORM_TABLE = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"})
_DIACRITICS = re.compile(r"[\u064B-\u0652\u0640]")


def normalize(s):
    """تطبيع للمطابقة فقط: أ/إ/آ → ا، ى → ي، ة → ه، إزالة التشكيل والتطويل، حروف صغيرة."""
    return _DIACRITICS.sub("", str(s)).translate(_NORM_TABLE).lower()


def normalize_keep_len(text):
    """تطبيع حرف-بحرف يحافظ على الطول (للمطابقة بمواضع صحيحة على النص الأصلي). التشكيل → مسافة."""
    return _DIACRITICS.sub(" ", text.translate(_NORM_TABLE).lower())


def _normalize_with_map(text):
    """تطبيع يحذف التشكيل والتطويل ويعيد (norm_str, norm_to_text_idx) للمطابقة الدقيقة رغم التشكيل."""
    norm_chars = []
    idx_map = []
    for i, ch in enumerate(text):
        if _DIACRITICS.match(ch):
            continue
        norm_chars.append(ch.translate(_NORM_TABLE).lower())
        idx_map.append(i)
    return "".join(norm_chars), idx_map


def _raw_span(text, idx_map, ns, ne):
    """يحوّل نطاق مطابقة على النص المطبّع [ns, ne) إلى [rs, re) في النص الأصلي شاملاً أي تشكيل بنهايته."""
    if ns >= ne or not idx_map:
        return 0, 0
    rs = idx_map[ns]
    re_idx = idx_map[ne - 1] + 1
    while re_idx < len(text) and _DIACRITICS.match(text[re_idx]):
        re_idx += 1
    return rs, re_idx


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_doc():
    now = _now()
    entries = []
    for e in DEFAULT_ENTRIES:
        ne = copy.deepcopy(e)
        ne["hits"] = 0
        ne["created"] = now
        entries.append(ne)
    return {"schema_version": SCHEMA_VERSION, "entries": entries, "tombstones": []}


def _matched_default_id(entry):
    """يرجع معرّف المدخل الافتراضي الأصلي (مثل g_008) إن كان entry يمثّله، أو None للمدخلات المخصصة."""
    if not isinstance(entry, dict):
        return None
    rep_low = str(entry.get("replacement") or "").strip().lower()
    kind = entry.get("kind")
    e_pats = {normalize(p) for p in (entry.get("patterns") or []) if p}
    for def_e in DEFAULT_ENTRIES:
        def_rep = str(def_e.get("replacement") or "").strip().lower()
        if rep_low and rep_low != "?" and rep_low == def_rep and kind == def_e.get("kind"):
            return def_e["id"]
        def_pats = {normalize(p) for p in (def_e.get("patterns") or []) if p}
        if e_pats and (e_pats & def_pats) and (def_rep == "?" or rep_low == def_rep):
            return def_e["id"]
    return None


def _present_default_ids_in(doc):
    return {d_id for e in (doc.get("entries") or []) if (d_id := _matched_default_id(e))}


def _prune_resurrected_tombstones(doc):
    """يزيل تلقائياً أي tombstone لمدخل افتراضي عاد موجوداً في entries (سواء بـ Ctrl+Z يدوياً أو بـ add)."""
    raw_tombs = doc.get("tombstones")
    if not isinstance(raw_tombs, list) or not raw_tombs:
        return False
    present_ids = {d_id.lower() for d_id in _present_default_ids_in(doc)}
    present_reps = {
        str(e.get("replacement") or "").strip().lower()
        for e in (doc.get("entries") or [])
        if str(e.get("replacement") or "").strip() not in ("", "?")
    }
    cleaned = [t for t in raw_tombs if str(t).lower() not in present_ids and str(t).lower() not in present_reps]
    if len(cleaned) != len(raw_tombs):
        doc["tombstones"] = cleaned
        return True
    return False


def _sync_defaults_into_doc(doc):
    """مزامنة المداخل الافتراضية المؤكدة مع تنظيف tombstones العائدة واحترام tombstones النشطة (بالـ id أو الاسم القديم)."""
    updated = _prune_resurrected_tombstones(doc)
    tombstones = {str(t).lower() for t in (doc.get("tombstones") or [])}
    existing_patterns = {normalize(p) for e in doc.get("entries", []) for p in e.get("patterns", [])}
    existing_ids = {e.get("id") for e in doc.get("entries", [])}
    nums = [int(e["id"][2:]) for e in doc.get("entries", []) if re.fullmatch(r"g_\d+", str(e.get("id", "")))]
    next_num = (max(nums) + 1) if nums else 1
    for def_e in DEFAULT_ENTRIES:
        if def_e.get("status") != "confirmed":
            continue
        rep_low = str(def_e.get("replacement", "")).lower()
        if str(def_e.get("id", "")).lower() in tombstones or rep_low in tombstones:
            continue
        if not any(normalize(p) in existing_patterns for p in def_e.get("patterns", [])):
            new_e = copy.deepcopy(def_e)
            new_e["hits"] = 0
            new_e["created"] = _now()
            if new_e.get("id") in existing_ids:
                new_e["id"] = f"g_{next_num:03d}"
                next_num += 1
            existing_ids.add(new_e["id"])
            doc["entries"].append(new_e)
            for p in def_e.get("patterns", []):
                existing_patterns.add(normalize(p))
            updated = True
        elif def_e.get("context_rules"):
            for cur_e in doc.get("entries", []):
                if str(cur_e.get("replacement", "")).lower() == rep_low and not cur_e.get("context_rules"):
                    cur_e["context_rules"] = copy.deepcopy(def_e["context_rules"])
                    updated = True
    return updated


class NotSaved(ValueError):
    """التعديل ماتحفظش على القرص، فالقاموس فضل زي ما كان."""


def _word_key(e):
    return str(e.get("replacement") or "").strip().lower(), e.get("kind")


def _norm_patterns(e):
    return {normalize(p) for p in e.get("patterns") or []}


def _by_key(entries, key):
    return next((e for e in entries if _word_key(e) == key), None)


def _by_id(entries, eid):
    return next((e for e in entries if e.get("id") == eid), None)


def _empty_local():
    return {"schema_version": 1, "next": 1, "added": [], "confirmed": [], "removed": [], "moved": []}


def _apply_local(base, loc):
    """
    نسخة Git ومعاها تعديلات المالك من البوت. يرجع (القاموس كامل، التعديلات اللي لسه شغالة).
    تعديل بقى موجود في Git، أو Git غيّر المدخل نفسه بعده = يتنقل لـ moved ومابيتطبقش تاني، عشان مايكتبش فوق مراجعة أحدث منه.
    """
    doc, live = copy.deepcopy(base), {**copy.deepcopy(loc), "added": [], "confirmed": [], "removed": []}
    ents = doc["entries"]
    gone = lambda what, rec: live["moved"].append({"what": what, **rec, "moved_at": _now()})
    for r in loc["removed"]:
        e = _by_id(ents, r["id"])
        if e is None or str(e.get("replacement", "")) != r["replacement"]:
            gone("removed", r)
            continue
        def_id = _matched_default_id(e)
        ents.remove(e)
        if def_id and def_id.lower() not in {str(x).lower() for x in doc.setdefault("tombstones", [])}:
            doc["tombstones"].append(def_id)
        live["removed"].append(r)
    for c in loc["confirmed"]:
        e = _by_id(ents, c["id"])
        if e is None or str(e.get("replacement", "")) != c["from"] or (e.get("status") == "confirmed" and c["from"] == c["replacement"]):
            gone("confirmed", c)
            continue
        e.update(replacement=c["replacement"], status="confirmed")
        e.pop("note", None)
        live["confirmed"].append(c)
    for a in loc["added"]:
        e = _by_key(ents, _word_key(a))
        if e is None:
            ents.append(copy.deepcopy(a))
        else:
            new = [p for p in a["patterns"] if normalize(p) not in _norm_patterns(e)]
            if not new and e.get("status") == a["status"]:
                gone("added", a)
                continue
            e["patterns"] = list(e.get("patterns") or []) + new
            e["status"] = a["status"]
        live["added"].append(a)
    _prune_resurrected_tombstones(doc)
    return doc, live


class Glossary:
    def __init__(self, path=None, on_corrupt=None):
        self._lock = threading.RLock()
        self.path = path or Config.GLOSSARY_FILE
        self._on_corrupt = on_corrupt
        self.corrupt_notice = None
        self.doc = {"schema_version": SCHEMA_VERSION, "entries": []}     # اللي بيتطبق: نسخة Git + تعديلات البوت
        self._base = self.doc                                           # glossary.json زي ما هو
        self._local = _empty_local()                                    # state/glossary_local.json (T-245)
        self._compiled = []     # [(entry, regex)] الأطول أولاً
        self._present_default_ids = set()
        self._watcher = FileStampWatcher()
        self.reload()

    # ------------------------------------------------------------------
    # التحميل / الحفظ / التحديث الحي الكسول
    # ------------------------------------------------------------------
    def reload(self):
        with self._lock:
            def _corrupt(path, dest, err):   # توقيع store.load_json_tolerant: (path, dest, err)
                self.corrupt_notice = f"⚠️ glossary.json تالف ({err}) — حُمِّل القاموس الافتراضي (النسخة التالفة محفوظة بجانبه)."
                print(self.corrupt_notice)
                if self._on_corrupt:
                    try:
                        self._on_corrupt(self.corrupt_notice)
                    except Exception:
                        pass
            doc = store.load_json_tolerant(self.path, default=None, on_corrupt=_corrupt)
            healthy = isinstance(doc, dict) and isinstance(doc.get("entries"), list)
            if not healthy:
                doc = _default_doc()
                self._write(doc)
            else:
                if _sync_defaults_into_doc(doc):
                    self._write(doc)
                else:
                    self._watcher.mark_loaded(self.path)
            self._local = self._read_local() or self._local
            self._use(doc, settle=healthy)

    def maybe_reload(self, force=False):
        """
        فحص كسول لـ `glossary.json` داخل `self._lock` دائماً:
        - لو الملف تالف أثناء التحديث الحي: يُبقي النسخة الصالحة في الذاكرة دون المساس بملف المالك على القرص.
        - لو اختفى مدخل افتراضي بين تحميلين: يسجّل معرّفه الافتراضي في `tombstones` تلقائياً.
        - لو عاد مدخل محذوف للملف (Ctrl+Z): يُزال معرّفه من `tombstones` تلقائياً عبر `_sync_defaults_into_doc`.
        """
        with self._lock:
            state, sig = self._watcher.check(self.path, force=force)
            if state in ("throttled", "unchanged"):
                return False
            if state == "missing":
                if self._watcher.mark_bad(("missing", 0)):
                    logger.warning("⚠️ ملف glossary.json غير موجود على القرص أثناء التحديث الحي — الإبقاء على النسخة الصالحة في الذاكرة")
                return False
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    doc = json.load(f)
                if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
                    raise ValueError("بنية glossary.json تفتقد قائمة entries")
            except Exception as e:
                if self._watcher.mark_bad(sig):
                    logger.warning("⚠️ تعذر التحديث الحي لـ glossary.json (%s: %s) — الإبقاء على النسخة الصالحة في الذاكرة",
                                   type(e).__name__, e)
                return False

            now_def_ids = _present_default_ids_in(doc)
            manually_deleted = sorted(self._present_default_ids - now_def_ids)
            updated = False
            if manually_deleted:
                tombs = doc.setdefault("tombstones", [])
                existing_tombs = {str(t).lower() for t in tombs}
                for d_id in manually_deleted:
                    if d_id.lower() not in existing_tombs:
                        tombs.append(d_id)
                        existing_tombs.add(d_id.lower())
                        updated = True

            if _sync_defaults_into_doc(doc):
                updated = True

            if updated:
                self._write(doc)
            else:
                self._watcher.mark_loaded(self.path, sig=sig)
            self._local = self._read_local() or self._local
            self._use(doc)
            return True

    # ------------------------------------------------------------------
    # تعديلات المالك من البوت (T-245): برّه Git، لأن كل Restart بيسحب glossary.json من Git فوق اللي على القرص
    # ------------------------------------------------------------------
    def _use(self, base, settle=True):
        """يبني القاموس الشغال. settle=False لما نسخة Git تالفة والافتراضي مكانها: مفيش تعديل يتنقل لـ moved على أساس نسخة ناقصة."""
        self._base = base
        self.doc, live = _apply_local(base, self._local)
        if settle and len(live["moved"]) != len(self._local["moved"]):
            try:
                self._save_local(live)
                logger.info("📖 القاموس: %d تعديل من البوت بقى في Git أو Git غيّره بعده", len(live["moved"]) - len(self._local["moved"]))
                self._local = live
            except NotSaved as e:
                logger.warning("⚠️ %s", e)
        self._merge_hits_into(self.doc)
        self._present_default_ids = _present_default_ids_in(base)
        self._compile()

    def _local_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(self.path)), "state", "glossary_local.json")

    def _read_local(self):
        """التعديلات من القرص. None = مش موجود أو تالف أو مش مقروء، واللي في الذاكرة يفضل شغال."""
        path = self._local_path()
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            need = {"added": ("id", "patterns", "replacement", "kind", "status"), "confirmed": ("id", "from", "replacement"), "removed": ("id", "replacement"), "moved": ()}
            if not isinstance(d, dict) or not isinstance(d.get("next"), int) or any(
                    not isinstance(d.get(k), list) or any(not isinstance(r, dict) or any(x not in r for x in keys) for r in d[k]) for k, keys in need.items()):
                raise ValueError("بنية غير معروفة")
            return d
        except ValueError as e:
            kept = store.quarantine_corrupt(path)
            self.corrupt_notice = f"⚠️ كلمات القاموس اللي ضفتها من البوت: الملف تالف ({e}). نسخة منه محفوظة: {os.path.basename(kept or path)}"
            logger.warning("%s", self.corrupt_notice)
            if self._on_corrupt:
                try:
                    self._on_corrupt(self.corrupt_notice)
                except Exception:
                    pass
        except OSError as e:
            logger.warning("⚠️ glossary_local.json: تعذّرت القراءة (%s)", type(e).__name__)
        return None

    def _save_local(self, loc):
        path = self._local_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            store.atomic_write_json(path, loc)
        except OSError as e:
            raise NotSaved(f"القاموس ماتحفظش على القرص ({type(e).__name__})، والتعديل ماتعملش. جرّب تاني.") from e

    def _edit_local(self, edit):
        """تعديل واحد: يتكتب على القرص الأول، وبعدها يشتغل. لو الكتابة وقعت مفيش حاجة بتتغير."""
        disk = self._read_local()
        if disk is None and os.path.exists(self._local_path()):
            raise NotSaved("ملف كلمات البوت مش مقروء دلوقتي، والتعديل ماتعملش. جرّب تاني.")
        loc = copy.deepcopy(self._local if disk is None else disk)
        edit(loc)
        self._save_local(loc)
        self._local = loc
        self._use(self._base)

    def _hits_path(self):
        base_dir = os.path.dirname(os.path.abspath(self.path))
        return os.path.join(base_dir, "state", "glossary_hits.json")

    def _load_hits_map(self):
        path = self._hits_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.warning("⚠️ تعذر قراءة عدّادات القاموس %s (%s: %s) — الاستمرار بدونها", path, type(e).__name__, e)
            if isinstance(e, ValueError):                       # نسخة التالف تفضل جنبه، والحفظ الجاي مايمسحهاش (T-242)
                store.quarantine_corrupt(path)
            return {}
        raw = data.get("hits") if isinstance(data, dict) and isinstance(data.get("hits"), dict) else data
        if not isinstance(raw, dict):
            return {}
        out = {}
        for eid, val in raw.items():
            if isinstance(val, bool):
                continue
            try:
                n = int(val)
            except (TypeError, ValueError):
                continue
            if n > 0:
                out[str(eid)] = n
        return out

    def _save_hits_map(self, doc=None):
        target_doc = doc if doc is not None else self.doc
        path = self._hits_path()
        merged = self._load_hits_map()
        for e in (target_doc or {}).get("entries", []):
            eid = str(e.get("id") or "")
            if not eid:
                continue
            try:
                h = int(e.get("hits", 0) or 0)
            except (TypeError, ValueError):
                h = 0
            if h > merged.get(eid, 0):
                merged[eid] = h
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            store.atomic_write_json(path, {"schema_version": 1, "hits": merged})
        except Exception as e:  # pragma: no cover
            logger.warning("⚠️ glossary_hits.json: تعذّر الحفظ (%s)", e)

    def _merge_hits_into(self, doc):
        if not isinstance(doc, dict):
            return
        side = self._load_hits_map()
        needs_migrate = False
        for e in doc.get("entries", []):
            eid = str(e.get("id") or "")
            if not eid:
                continue
            try:
                cur_h = int(e.get("hits", 0) or 0)
            except (TypeError, ValueError):
                cur_h = 0
            side_h = side.get(eid, 0)
            merged_h = max(cur_h, side_h)
            e["hits"] = merged_h
            if merged_h > side_h:
                needs_migrate = True
        if needs_migrate:
            self._save_hits_map(doc)

    def _write(self, base):
        """glossary.json نفسه: مزامنة الافتراضي بس. تعديلات البوت مابتتكتبش هنا أبداً."""
        try:
            store.atomic_write_json(self.path, base)
            self._watcher.mark_loaded(self.path)
        except Exception as e:  # pragma: no cover
            print(f"⚠️ glossary.json: تعذّر الحفظ ({e})")

    def save(self):
        with self._lock:
            self._write(self._base)
            self._save_hits_map()

    def _compile(self):
        compiled = []
        for e in self.doc.get("entries", []):
            pats = [str(p).strip() for p in (e.get("patterns") or []) if p and str(p).strip()]
            if not pats or not e.get("replacement"):
                continue
            alts = sorted({normalize(p) for p in pats}, key=len, reverse=True)
            rx = re.compile(_WB_L + "(?:(" + _PREFIX_RE + r")(\s?))?(" + "|".join(re.escape(a) for a in alts) + ")" + _WB_R,
                            re.IGNORECASE)
            compiled.append((e, rx, max(len(a) for a in alts)))
        compiled.sort(key=lambda t: t[2], reverse=True)     # الأنماط الأطول أولاً (05 §3 قاعدة 4)
        self._compiled = [(e, rx) for e, rx, _ in compiled]

    # ------------------------------------------------------------------
    # التطبيق
    # ------------------------------------------------------------------
    @staticmethod
    def _scope_of(entry):
        return entry.get("scope") or ("polished_only" if entry.get("kind") == "alias" else "both")

    def apply(self, text, target="polished", count_hits=True):
        """
        يطبّق القاموس على النص. target: "raw" أو "polished".
        يرجع (النص الجديد، عدد الاستبدالات). المعلَّق (pending) لا يُطبَّق.
        """
        if not text:
            return text, 0
        with self._lock:
            self.maybe_reload()
            compiled = list(self._compiled)
        total = 0
        hit_entries = []
        orig_norm, _ = _normalize_with_map(text)
        pos_map = []
        norm_idx = 0
        for ch in text:
            if _DIACRITICS.match(ch):
                pos_map.append(max(0, norm_idx - 1))
            else:
                pos_map.append(norm_idx)
                norm_idx += 1
        for entry, rx in compiled:
            if entry.get("status", "confirmed") != "confirmed":
                continue
            scope = self._scope_of(entry)
            if (scope == "polished_only" and target != "polished") or (scope == "raw_only" and target != "raw"):
                continue
            text, n, pos_map = self._apply_entry_mapped(
                text, entry, rx, orig_norm=orig_norm, pos_map=pos_map
            )
            if n:
                total += n
                hit_entries.append((entry, n))
        if hit_entries and count_hits:
            with self._lock:
                for entry, n in hit_entries:
                    entry["hits"] = int(entry.get("hits", 0) or 0) + n
                self._save_hits_map()
        return text, total

    def _apply_entry(self, text, entry, rx):
        """نطابق على النسخة المطبَّعة (مع خريطة فهارس النص الأصلي) ونستبدل مع حفظ السابقة والتشكيل."""
        new_text, n, _ = self._apply_entry_mapped(text, entry, rx)
        return new_text, n

    def _apply_entry_mapped(self, text, entry, rx, *, orig_norm=None, pos_map=None):
        """تطبيق مدخل واحد مع تتبع مواضع النص الأصلي لحماية التشكيل وسياق القواعد اللاحقة دون تسرب."""
        norm, idx_map = _normalize_with_map(text)
        if pos_map is not None and len(text) != len(pos_map):
            pos_map = None
        rules = entry.get("context_rules") or []
        replacement = entry.get("replacement") or ""
        rep_norm = normalize(replacement)
        rep_parts = replacement.split()
        prev_word_norm = normalize(rep_parts[0]) if len(rep_parts) > 1 else None
        is_latin_rep = bool(re.match(r"[A-Za-z]", replacement))

        out, new_map, last, n = [], ([] if pos_map is not None else None), 0, 0
        for m in rx.finditer(norm):
            rs, re_idx = _raw_span(text, idx_map, m.start(), m.end())
            o_start = o_end = None
            if orig_norm is not None and pos_map is not None and re_idx > rs and re_idx <= len(pos_map):
                o_start = pos_map[rs]
                o_end = max(o_start, pos_map[re_idx - 1] + 1)
            if rules and self._skip_by_context(
                norm, m.start(), m.end(), rules,
                orig_norm=orig_norm, orig_start=o_start, orig_end=o_end, has_al=(m.group(1) or "").endswith(("ال", "لل")),
                said={m.group(0), m.group(3)},
            ):
                continue
            # صمام 1: اللفظ متبوع أصلاً بالمصطلح بين قوسين (قاعدة الأقواس): شلبي (ChatGPT) أو سانتا (Claude Sonnet)
            after = text[re_idx:].lstrip()
            if after.startswith("(") and ")" in after:
                bracket_content = normalize(after[1:after.find(")")]).strip()
                if bracket_content and (rep_norm in bracket_content or bracket_content in rep_norm):
                    continue
            # صمام 2: اللفظ مسبوق بالبادئة الإنجليزية من المصطلح المركب: Gemini Carbon أو Claude Sonnet
            if prev_word_norm:
                before = text[:rs].rstrip()
                if normalize(before).endswith(prev_word_norm):
                    continue
            prefix = ""
            if m.group(1) is not None and m.end(1) > m.start(1):
                ps, pe = _raw_span(text, idx_map, m.start(1), m.end(1))
                prefix = _DIACRITICS.sub("", text[ps:pe])
            gap = " " if m.group(2) else ""
            # صمام 3: منع ابتلاع «ال» التعريف في الأنماط المبدوءة بـ «ال» فقط (دون همزات أل/إل/آل)
            if is_latin_rep and m.group(3) is not None and m.end(3) > m.start(3) and not prefix.endswith("ال"):
                core_start = idx_map[m.start(3)]
                core_head = _DIACRITICS.sub("", text[core_start : core_start + 5])
                # «ألفا كود» و«ألترا» الـ«ال» فيهم من الكلمة نفسها، حتى لو اتكتبت من غير همزة
                if core_head.startswith("ال") and not any(p[:2] in ("أل", "إل", "آل") and normalize(p) == m.group(3) for p in entry.get("patterns") or []):
                    prefix = prefix + "ال"
                    gap = ""
            if prefix and is_latin_rep:
                separator = " " if prefix in ("و", "ف") else "ـ "
            else:
                separator = gap
            rep_chunk = prefix + separator + replacement
            out.append(text[last:rs])
            out.append(rep_chunk)
            if new_map is not None:
                new_map.extend(pos_map[last:rs])
                if rep_chunk:
                    o_hi = max(o_start, (o_end or (o_start + 1)) - 1)
                    new_map.extend(
                        [o_start] if len(rep_chunk) == 1
                        else [o_start] * (len(rep_chunk) - 1) + [o_hi]
                    )
            last = re_idx
            n += 1
        if not n:
            return text, 0, pos_map
        out.append(text[last:])
        if new_map is not None:
            new_map.extend(pos_map[last:])
        return "".join(out), n, new_map

    @staticmethod
    def _skip_by_context(norm, start, end, rules, *, orig_norm=None, orig_start=None, orig_end=None, has_al=False, said=()):
        # only: القاعدة لألفاظ معيّنة من البند بس (باللفظ أو بالكلمة كلها بسابقتها)، وskip من غير كلمات معناها «سيبها دايماً»
        rules = [r for r in rules if not r.get("only") or {normalize(w) for w in r["only"]} & set(said)]
        if any(r.get("only") and not r.get("if_near_any") and r.get("then") == "skip" for r in rules):
            return True
        # قاعدة no_al اتشالت عشان اللفظ معاه «ال»: شرط السياق بيفضل مطلوب، مابيتلغيش
        rules = [r for r in rules if not (r.get("no_al") and has_al)] + (
            [{"if_near_any": [], "then": "apply"}] if any(r.get("no_al") and r.get("then") == "apply" for r in rules) else [])
        cur_words = norm[:start].split()[-_NEAR_WORDS:] + norm[end:].split()[:_NEAR_WORDS]
        orig_words = (
            orig_norm[:orig_start].split()[-_NEAR_WORDS:] + orig_norm[orig_end:].split()[:_NEAR_WORDS]
            if (orig_norm is not None and orig_start is not None and orig_end is not None)
            else []
        )
        all_words = cur_words + orig_words
        clean_tokens = [tok.strip("،؛؟.,!?:;()[]{}\"'«»") for tok in all_words]
        windows = [" " + " ".join(cur_words) + " "]
        if orig_words:
            windows.append(" " + " ".join(orig_words) + " ")

        def _at(r):
            """نتيجة قاعدة مكانها مش الـ ±5 كلمات (أو word: كلمة كاملة، عشان «شاي» ماتتلقطش جوه «شايف»)، أو None للقاعدة العادية."""
            where = r.get("where") or "near"
            if where == "near":
                if not r.get("word"):
                    return None
                whole = " ".join(clean_tokens)
                return any(re.search(rf"(?<!\S){_PREFIX_RE}?{re.escape(normalize(w).strip())}(?!\S)", whole)
                           for w in r.get("if_near_any") or [] if normalize(w).strip())
            words = [normalize(w).strip() for w in r.get("if_near_any") or [] if normalize(w).strip()]
            if where == "anywhere":
                whole = [" " + re.sub(r"[^\w.]+", " ", t) + " " for t in (norm, orig_norm) if t]
                return any((f" {w} " in t or f" ال{w} " in t) if len(w) <= 3 else w in t for w in words for t in whole)
            near = norm[end:].split()[:1] if where == "next" else norm[:start].split()[-1:]
            return any(tok.strip("،؛؟.,!?:;()[]{}\"'«»") in words for tok in near)

        apply_rules = [r for r in rules if r.get("then") == "apply"]
        if apply_rules:
            matched_apply = False
            for r in apply_rules:
                if _at(r) is not None:
                    matched_apply = _at(r)
                    if matched_apply:
                        break
                    continue
                for w in r.get("if_near_any") or []:
                    nw = normalize(w).strip()
                    if not nw:
                        continue
                    if len(nw) <= 3:
                        if any(tok == nw or tok == f"ال{nw}" or tok == f"و{nw}" for tok in clean_tokens):
                            matched_apply = True
                            break
                    elif any(nw in win for win in windows):
                        matched_apply = True
                        break
                if matched_apply:
                    break
            if not matched_apply:
                return True

        for r in rules:
            if (r.get("then") or "skip") != "skip":
                continue
            if _at(r) is not None:
                if _at(r):
                    return True
                continue
            for w in r.get("if_near_any") or []:
                nw = normalize(w)
                if nw and any(nw in win for win in windows):
                    return True
        return False

    def hints_for_prompt(self, limit=20):
        """تلميح إملائي قصير لطبقة A (05 §5): الأسماء الإنجليزية المؤكدة من نوع spelling مرتبة حسب الأكثر استخداماً."""
        with self._lock:
            matched = [
                e for e in self.doc.get("entries", [])
                if e.get("status") == "confirmed" and e.get("kind") == "spelling"
                and re.search(r"[A-Za-z]", e.get("replacement", ""))
            ]
        matched.sort(key=lambda e: -int(e.get("hits", 0) or 0))
        names = list(dict.fromkeys(e["replacement"] for e in matched))[:limit]
        return ("أسماء تقنية قد تُنطق بالعامية، اكتبها بالإنجليزية: " + ", ".join(names)) if names else ""

    # ------------------------------------------------------------------
    # الإدارة (أوامر البوت)
    # ------------------------------------------------------------------
    def entries(self, sort_by_hits=True):
        with self._lock:
            ents = list(self.doc.get("entries", []))
        if sort_by_hits:
            ents.sort(key=lambda e: (-int(e.get("hits", 0) or 0), e.get("id", "")))
        return ents

    def add(self, pattern, replacement, kind="alias", scope=None, status="confirmed", context_rules=None):
        """يضيف مدخلاً (أو يضيف النمط لمدخل له نفس replacement والنوع). يرجع (entry, created). NotSaved لو القرص رفض."""
        pattern = (pattern or "").strip()
        replacement = (replacement or "").strip()
        if not pattern or not replacement:
            raise ValueError("اللفظ والمقصود مطلوبان")
        kind = "spelling" if kind in ("spelling", "إملائي", "تصحيح", "s") else "alias"
        scope = scope or ("both" if kind == "spelling" else "polished_only")
        with self._lock:
            self.maybe_reload(force=True)
            key = _word_key({"replacement": replacement, "kind": kind})
            cur = _by_key(self.doc["entries"], key)
            if cur and cur.get("status") == status and normalize(pattern) in _norm_patterns(cur):
                _audit("glossary.add_pattern", id=cur["id"], pattern=pattern, replacement=replacement)
                return cur, False

            def edit(loc):
                rec = _by_key(loc["added"], key)
                if rec is None:
                    rec = {"id": f"u_{loc['next']:03d}", "patterns": [], "replacement": replacement, "kind": kind, "scope": scope,
                           "status": status, "context_rules": copy.deepcopy(list(context_rules or [])), "hits": 0, "created": _now()}
                    loc["next"] += 1
                    loc["added"].append(rec)
                if normalize(pattern) not in _norm_patterns(rec):
                    rec["patterns"].append(pattern)
                rec["status"] = status
            self._edit_local(edit)
            e = _by_key(self.doc["entries"], key)
            if cur is None:
                _audit("glossary.add", id=e["id"], pattern=pattern, replacement=replacement, kind=kind, status=status)
            else:
                _audit("glossary.add_pattern", id=e["id"], pattern=pattern, replacement=replacement)
            return e, cur is None

    def find(self, id_or_pattern):
        q = (id_or_pattern or "").strip()
        if not q:
            return None
        qn = normalize(q)
        with self._lock:
            for e in self.doc.get("entries", []):
                if e.get("id") == q or qn in {normalize(p) for p in e.get("patterns", [])} \
                        or e.get("replacement", "").lower() == q.lower():
                    return e
        return None

    def remove(self, id_or_pattern):
        with self._lock:
            self.maybe_reload(force=True)
            e = self.find(id_or_pattern)
            if e is None:
                return None
            base = _by_id(self._base["entries"], e.get("id"))

            def edit(loc):
                loc["added"] = [a for a in loc["added"] if a["id"] != e["id"] and _word_key(a) != _word_key(e)]
                loc["confirmed"] = [c for c in loc["confirmed"] if c["id"] != e["id"]]
                if base is not None:
                    loc["removed"].append({"id": base["id"], "replacement": base.get("replacement", ""), "patterns": list(base.get("patterns") or []), "at": _now()})
            self._edit_local(edit)
            _audit("glossary.remove", id=e.get("id"), replacement=e.get("replacement"))
            return e

    def confirm(self, id_or_pattern, replacement=None):
        """يؤكد مدخلاً معلَّقاً (مع تحديد المقصود إن أُعطي). يرجع None لو لا مقصود صالح."""
        with self._lock:
            self.maybe_reload(force=True)
            e = self.find(id_or_pattern)
            if e is None:
                return None
            new = (replacement or "").strip() or e.get("replacement")
            if new in ("", "?", None):
                return None
            base = _by_id(self._base["entries"], e.get("id"))

            def edit(loc):
                for a in loc["added"]:                          # كلمة من البوت، أو لفظ متضاف لنفس المدخل
                    if a["id"] == e["id"] or _word_key(a) == _word_key(e):
                        a.update(replacement=new, status="confirmed")
                if base is not None:
                    loc["confirmed"] = [c for c in loc["confirmed"] if c["id"] != e["id"]]
                    if (base.get("replacement"), base.get("status")) != (new, "confirmed"):
                        loc["confirmed"].append({"id": base["id"], "from": base.get("replacement", ""), "replacement": new, "at": _now()})
            self._edit_local(edit)
            e = _by_id(self.doc["entries"], e["id"]) or self.find(new)
            _audit("glossary.confirm", id=e.get("id"), replacement=e.get("replacement"))
            return e

    def export_bytes(self):
        with self._lock:
            return json.dumps(self.doc, ensure_ascii=False, indent=2).encode("utf-8")

    @staticmethod
    def parse_add_args(text):
        """'شلبي = ChatGPT' أو 'شلبي -> ChatGPT' أو 'شلبي: ChatGPT' → (lhs, rhs) أو None."""
        raw = text or ""
        m = re.match(r"^\s*(.+?)\s*(?:=|->|→)\s*(.+?)\s*$", raw)
        if not m:
            m = re.match(r"^\s*(.+?)\s*:\s*(.+?)\s*$", raw)
        return (m.group(1), m.group(2)) if m else None


_singleton = None
_singleton_lock = threading.Lock()


def get_glossary():
    """Singleton كسول (يُنشأ عند أول استخدام ويتبع Config.GLOSSARY_FILE — مهم للاختبارات)."""
    global _singleton
    with _singleton_lock:
        if _singleton is None or _singleton.path != Config.GLOSSARY_FILE:
            _singleton = Glossary()
        return _singleton
