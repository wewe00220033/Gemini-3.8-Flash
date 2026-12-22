# -*- coding: utf-8 -*-
"""
active_context — عقد «بطاقة السياق الحي» (الكمبيوتر ➔ البوت) وقارئها الآمن.

- تلميح مؤقت غير موثوق: ليس ذاكرة ولا أوامر. ممنوع استدعاؤه من memory.py أو memory_index.py.
- العقد (build/validate/scrub) مشترك بين الـ watcher على الكمبيوتر والقارئ على السيرفر، فلا يختلفان.
- العمر = (ساعة السيرفر − mtime الملف) + idle_s، وidle_s مدة خمول محسوبة بالكامل بساعة الكمبيوتر:
  فلا يؤثر فرق الساعتين، ولا يبدو شات قديم «حياً» لمجرد أن ملفه رُفع للتو.
- أي فشل ➔ قائمة فارغة أو آخر نسخة سليمة؛ لا يرفع استثناءً في مسار الفويس أبداً.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time

logger = logging.getLogger("alsami.active_context")

SCHEMA = "active_context/v2"
MAX_BYTES = 8192
MAX_CHATS = 3
MAX_TERMS = 20
TITLE_MAX = 120
PROJECT_MAX = 60
TERM_MAX = 32

_SECRET_RES = tuple(re.compile(p) for p in (
    r"AIza[0-9A-Za-z_\-]{20,}",
    r"AQ\.[0-9A-Za-z_\-]{10,}",
    r"(?i)\b(?:bhk|sk|pk|rk|ghp|gho|ghs|ghu|github_pat|glpat|xox[abprs])[_\-][A-Za-z0-9_\-]{8,}",
    r"\beyJ[A-Za-z0-9_\-]{8,}",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}",
    r"\d{6,}:[A-Za-z0-9_\-]{20,}",
    r"(?i)\bBearer\s+\S{8,}",
    r"-----BEGIN ",
    r"(?i)(?:password|passwd|pwd|secret|token|api[ _\-]?key|باسورد|كلمة السر|كلمة المرور)\s*[:=]\s*\S+",
    r"[\w.+\-]+@[\w\-]+\.[\w.\-]+",          # بريد
    r"(?:\d[ \-]?){9,}",                       # هاتف / بطاقة / رقم هوية
    r"(?i)\b[0-9a-f]{32,}\b",
))
_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")
_ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9]{20,}")


def looks_secret(text):
    """هل في النص ما يشبه سراً أو بيانات تعريف؟ (Fail-Closed: الشك = سر)."""
    s = str(text or "")
    if any(rx.search(s) for rx in _SECRET_RES):
        return True
    for tok in _LONG_TOKEN_RE.findall(s):
        if re.search(r"[a-z]", tok) and re.search(r"[A-Z]", tok) and re.search(r"\d", tok):
            return True
    return any(re.search(r"\d", r) and re.search(r"[A-Za-z]", r) for r in _ALNUM_RUN_RE.findall(s))


def scrub_field(text, max_len):
    """يعيد نصاً آمناً من سطر واحد، أو "" لو اشتُبه في سر (يُحذف الحقل كله لا جزء منه)."""
    s = " ".join(str(text or "").split())
    if looks_secret(s):
        return ""
    s = re.sub(r"(?i)\b(?:https?|file|ftp)://\S+", " ", s)
    s = re.sub(r"[<>`{}\[\]|]", " ", s)          # لا وسوم ولا markdown يكسر التغليف
    return " ".join(s.split())[:max_len].strip()


def _digest(payload):
    body = {k: v for k, v in payload.items() if k != "sha256"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_payload(chats):
    """يبني الحمولة من قائمة شاتات (الأحدث أولاً) بحقول مسموحة فقط، وكلها مُنقّاة."""
    out = []
    for c in list(chats or [])[:MAX_CHATS]:
        terms = []
        for t in c.get("terms") or []:
            t = scrub_field(t, TERM_MAX)
            if t and t not in terms:
                terms.append(t)
        out.append({
            "source": scrub_field(c.get("source"), 20),
            "id_hash": hashlib.sha256(str(c.get("id") or "").encode("utf-8")).hexdigest()[:16],
            "project": scrub_field(c.get("project"), PROJECT_MAX),
            "title": scrub_field(c.get("title"), TITLE_MAX),
            "terms": terms[:MAX_TERMS],
            "idle_s": max(0, int(c.get("idle_s") or 0)),
        })
    payload = {"schema": SCHEMA, "chats": out}
    payload["sha256"] = _digest(payload)
    return payload


def topic_key(payload):
    """هوية المواضيع وترتيبها فقط — المصطلحات تتغير مع كل رد للوكيل فلا تُعد تغيير موضوع."""
    return [(c["id_hash"], c["project"], c["title"]) for c in payload["chats"]]


def parse_payload(raw):
    """bytes ➔ حمولة سليمة، أو ValueError لأي مخالفة للعقد (مبتور/كبير/حقل غريب/بصمة خاطئة)."""
    if len(raw) > MAX_BYTES:
        raise ValueError("too_large")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("schema")
    if set(data) != {"schema", "chats", "sha256"} or data["sha256"] != _digest(data):
        raise ValueError("sha256")
    chats = data["chats"]
    if not isinstance(chats, list) or len(chats) > MAX_CHATS:
        raise ValueError("chats")
    for c in chats:
        if not isinstance(c, dict) or set(c) != {"source", "id_hash", "project", "title", "terms", "idle_s"}:
            raise ValueError("chat_fields")
        if type(c["idle_s"]) is not int or c["idle_s"] < 0:
            raise ValueError("idle_s")
        if not all(isinstance(c[k], str) for k in ("source", "id_hash", "project", "title")):
            raise ValueError("chat_types")
        if len(c["title"]) > TITLE_MAX or len(c["project"]) > PROJECT_MAX:
            raise ValueError("chat_len")
        if not isinstance(c["terms"], list) or len(c["terms"]) > MAX_TERMS or not all(
                isinstance(t, str) and len(t) <= TERM_MAX for t in c["terms"]):
            raise ValueError("terms")
        if any(looks_secret(v) for v in (c["project"], c["title"], *c["terms"])):
            raise ValueError("secret")
    return data


def tier_for_age(age_s, active_s, warm_s):
    """active = السياق كامل · warm = مصطلحات فقط · none = لا شيء."""
    if age_s <= active_s:
        return "active"
    return "warm" if age_s <= warm_s else "none"


_lock = threading.Lock()
_bad_sig = None
_chats = []
_received_at = 0.0


def reset_cache():
    """للاختبارات."""
    global _chats, _received_at, _bad_sig
    with _lock:
        _chats, _received_at, _bad_sig = [], 0.0, None


def load(now=None):
    """
    الشاتات الصالحة الآن (الأحدث أولاً)، ولكل منها `tier` و`age_s`. شات warm يفقد عنوانه ومشروعه.
    الوضع off أو ملف غائب ➔ []. ملف تالف ➔ آخر نسخة سليمة بعمرها الحقيقي.
    """
    global _chats, _received_at, _bad_sig
    from config import Config
    if getattr(Config, "ACTIVE_CONTEXT_MODE", "off") == "off":
        return []
    path = Config.ACTIVE_CONTEXT_FILE
    with _lock:
        sig = None
        try:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                sig = (st.st_mtime_ns, st.st_size)
                data = parse_payload(f.read(MAX_BYTES + 1))
            _chats, _received_at = data["chats"], st.st_mtime
        except FileNotFoundError:
            _chats, _received_at = [], 0.0
        except Exception as e:
            if sig is None or sig != _bad_sig:      # تحذير واحد لكل نسخة تالفة
                _bad_sig = sig
                logger.warning("⚠️ active_context: ملف مرفوض (%s) — نكمل بآخر نسخة سليمة", type(e).__name__)
        chats, received = _chats, _received_at
    now = time.time() if now is None else now
    out = []
    for c in chats:
        age = max(0.0, now - received) + c["idle_s"]
        tier = tier_for_age(age, Config.ACTIVE_CONTEXT_ACTIVE_MIN * 60, Config.ACTIVE_CONTEXT_WARM_MIN * 60)
        if tier == "none":
            continue
        item = dict(c, tier=tier, age_s=int(age))
        if tier == "warm":
            item["title"] = item["project"] = ""
        out.append(item)
    return sorted(out, key=lambda c: c["age_s"])


def shadow_summary(text):
    """سطر قياس لوضع shadow: درجة كل شات وعمره وعدد مصطلحاته الواردة في الفويس — بلا أي نص أو اسم."""
    low = str(text or "").casefold()
    parts = [f"{c['tier']}/{c['age_s']}s/terms={sum(t.casefold() in low for t in c['terms'])}" for c in load()]
    return " · ".join(parts) or "empty"
