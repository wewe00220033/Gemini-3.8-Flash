# -*- coding: utf-8 -*-
"""
tasks_inbox.py — مهام المالك من الفويس أو النص: memory/tasks.ndjson (Append-Only + fsync).

- الفويس: نداء الرسالة التالتة نفسه يحدد بداية المهمة ونهايتها عبر <task> (بلا نداء إضافي)، والـ Regex هنا
  شبكة أمان: يحفظ مسودة معلّقة قبل أي إرسال، ويُعتمد وحده فقط لو فشلت الرسالة التالتة.
- النص المكتوب الذي يبدأ بالأمر: يُحفظ فوراً كاملاً بلا LLM.
- الكمبيوتر يسحب الملف عبر tools/active_context_watcher.py، ولا يمسح منه شيئاً أبداً.
- الـ Regex يقبل الأمر في أول الجملة فقط، حتى لا يتحول الكلام *عن* الميزة إلى مهام.
"""
import hashlib
import json
import os
import re
import threading
import time

import glossary
import store

MAX_CHARS = 4000
_LOCK = threading.RLock()
_STARTED = time.time()

_D = "[\u064b-\u0652\u0640]*"                      # تشكيل وتطويل اختياري بعد أي حرف


def _w(word):
    out = ""
    for ch in word:
        out += {"ا": "[اأإآ]", "ه": "[هة]"}.get(ch, ch) + _D
    return out


def _any(*words):
    return "(?:" + "|".join(_w(w) for w in words) + ")"


_FILLER = _any("طيب", "بص", "بقولك", "معلش", "كمان", "برضه", "وبعدين", "بعدين", "صديقي", "يا صديقي", "لو سمحت", "من فضلك")
_VERB = _any("سجل", "سجلي", "سجللي", "ضيف", "ضيفلي", "اضف", "احفظ", "احفظلي", "اكتب", "اكتبلي")
_FOR_ME = _any("لي", "ليا", "عندك")
_NEW = _any("جديده", "دي", "تانيه", "كمان")
_END = r"(?![\w\u0621-\u0652])"
_SEP = r"\s*[:：،,\-–—.]*\s*"

_CMD_RE = re.compile(
    r"(?:\A|(?<=[\n.!?؟؛…،,]))[\s*•\-]*"
    + rf"(?:{_FILLER}{_END}[\s،,]*){{0,3}}"
    + rf"(?:و{_D}\s*)?{_VERB}{_END}(?:\s+{_FOR_ME}{_END})?\s+"
    + "(?:"
    + rf"(?:{_w('مهمه')}|تاسك|task){_END}(?!\s+{_any('جدا', 'اوي', 'قوي')}{_END})(?:\s+{_NEW}{_END})?{_SEP}"
    + rf"|(?:{_w('المهمه')}|{_w('التاسك')}){_END}(?!\s+{_any('دي', 'ده', 'في', 'عند', 'عندك', 'على', 'جوه', 'اللي', 'كده', 'بس')}{_END}){_SEP}"
    + rf"|(?:{_w('مهام')}|{_w('المهمه')}\s+{_w('دي')}|{_w('المهام')}\s+{_w('دي')}){_END}\s*[:：،,]\s*"
    + ")",
    re.I,
)


_VERBISH = r"(?:سجل|سجيل|ضيف|اضف|حفظ|اكتب|دون|حط)\w*"
_TASKISH = r"(?:مهمه|مهمت|مهام|تاسك|task)"
_MAYBE_RE = re.compile(rf"{_VERBISH}(?:\W+\w+){{0,6}}?\W+\w*{_TASKISH}|{_TASKISH}\w*(?:\W+\w+){{0,6}}?\W+\w*{_VERBISH}", re.I)


def maybe(text):
    """بوابة واسعة ورخيصة: هل ذُكر تسجيل مهمة أصلاً؟ لو لا، لا يتغير برومبت الرسالة التالتة حرفاً واحداً."""
    return bool(_MAYBE_RE.search(glossary.normalize(text or "")))


def parse(text):
    """يعيد قائمة نصوص المهام. نص المهمة يمتد حتى الأمر التالي أو نهاية الكلام، فلا يضيع باقي الشرح."""
    text = str(text or "")
    # بعد فاصلة (وسط الجملة) لا يُقبل إلا بنقطتين صريحتين: «...، سجل مهمة: كذا»
    marks = [m for m in _CMD_RE.finditer(text)
             if m.start() == 0 or text[m.start() - 1] not in "،," or m.group().rstrip()[-1] in ":："]
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end():end].strip(" \t\r\n،,:-")
        if re.search(r"\w", body):
            out.append(body[:MAX_CHARS])
    return out


def starts_with_command(text):
    """للنص المكتوب: الرسالة نفسها أمر، وليست مادة ملصوقة فيها العبارة."""
    m = _CMD_RE.match(str(text or ""))
    return bool(m and parse(text))


def path():
    from config import Config      # وقت التشغيل: DATA_DIR قد يُعاد توجيهه
    return os.path.join(Config.MEMORY_DIR, "tasks.ndjson")


def _close_torn_line(p):
    """سطر مبتور من انقطاع سابق ➔ ننهيه، حتى لا تلتصق به المهمة الجديدة وتضيع معه."""
    try:
        with open(p, "rb") as f:
            f.seek(-1, os.SEEK_END)
            torn = f.read(1) != b"\n"
    except OSError:            # الملف غير موجود أو فارغ
        return
    if torn:
        store.append_line(p, "")


def _task(body, source, via, ts):
    tid = "V-" + hashlib.sha256(f"{source}\n{body}".encode("utf-8")).hexdigest()[:8]
    return {"id": tid, "text": body, "ts": int(ts), "source": source, "via": via}


def _records():
    return [r for r in store.read_json_lines(path()) if isinstance(r, dict)]


def _append(records):
    """كل السجلات في كتابة واحدة: إما تُحفظ معاً أو لا يُحفظ شيء."""
    _close_torn_line(path())
    store.append_line(path(), "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records))


def _save(bodies, source, via, ts=None):
    """يحفظ ما ليس محفوظاً من نفس المصدر، ويعيد كل السجلات. يرفع OSError لو فشلت الكتابة."""
    ts = time.time() if ts is None else ts
    known = {r.get("id") for r in _records()}
    recs = list({r["id"]: r for r in (_task(b, str(source), via, ts) for b in bodies)}.values())
    fresh = [r for r in recs if r["id"] not in known]
    if fresh:
        _append(fresh)
    return recs


def capture(text, source, via="text", ts=None):
    """النص المكتوب: الرسالة كلها هي المهمة، فتُحفظ فوراً كما هي."""
    bodies = parse(text)
    with _LOCK:
        return _save(bodies, source, via, ts) if bodies else []


# ---------- الفويس: مسودة معلّقة فوراً، ثم الحدود النهائية من الرسالة التالتة ----------
def hold(text, source, ts=None):
    """
    أمر صريح في فويس ➔ سطر «معلّق» قبل أي إرسال. لا يُعد مهمة (بلا id، والكمبيوتر يتجاهله)،
    ووظيفته ألا تضيع المهمة لو توقف البوت قبل اكتمال الرسالة التالتة: recover() يعتمده عند الإقلاع.
    """
    bodies = parse(text)
    if not bodies:
        return False
    with _LOCK:
        if not any(r.get("source") == str(source) for r in _records()):
            _append([{"source": str(source), "ts": int(time.time() if ts is None else ts), "pending": bodies}])
    return True


def settle(text, source, found=None, doubtful=False):
    """
    يغلق مهام فويس واحد مرة واحدة فقط، ويعيد (رسالة التأكيد، ملاحظة لذيل الرسالة التالتة).
    - found=None: الرسالة التالتة لم تنجح ➔ الأمر الصريح يُحفظ كاملاً كاحتياطي.
    - found=[...]: ما حدده الموديل. doubtful: رُفض بعض ما كتبه لأنه ليس من كلام المالك.
    """
    source = str(source)
    explicit = parse(text)
    if not (explicit or found or doubtful):
        lost = found is None and maybe(text)
        return "", "ℹ️ ذكرت تسجيل مهمة، بس الموديل ماردش فماقدرتش أحددها. لو قصدك مهمة ابعتها تاني" if lost else ""
    with _LOCK:
        if any(r.get("source") == source and (r.get("id") or r.get("closed")) for r in _records()):
            return "", ""
        if explicit and (found is None or doubtful):
            return ack(_save(explicit, source, "voice")) + "\nℹ️ ماقدرتش أحدد آخرها، فممكن يكون فيها كلام زيادة.", ""
        if found:
            note = "⚠️ فيه مهمة تانية محتملة ماسجلتهاش: صياغتها ماطلعتش مطابقة لكلامك" if doubtful else ""
            return ack(_save([b[:MAX_CHARS] for b in found], source, "voice")), note
        if doubtful:
            return "", "⚠️ فيه مهمة محتملة ماسجلتهاش: صياغتها ماطلعتش مطابقة لكلامك"
        _append([{"source": source, "closed": "not_a_task", "ts": int(time.time())}])
    return "", "📝 ذكرت تسجيل مهمة، بس فهمته كلام عابر فماسجلتش حاجة"


def recover():
    """عند الإقلاع فقط: مسودات أقدم من هذا التشغيل بقيت معلّقة لأن البوت توقف ➔ تُعتمد مهاماً. يعيد ما حُفظ."""
    saved = []
    with _LOCK:
        records = _records()
        closed = {r.get("source") for r in records if r.get("id") or r.get("closed")}
        for r in records:
            if isinstance(r.get("pending"), list) and r.get("source") not in closed and int(r.get("ts") or 0) < int(_STARTED):
                saved += _save([str(b) for b in r["pending"]], r["source"], "voice", r.get("ts"))
                closed.add(r["source"])
    return saved


def ack(saved):
    """رسالة التأكيد (نص عادي): تعرض ما حُفظ بالضبط ليظهر أي خطأ فوراً."""
    n = len(saved)
    head = {1: "📝 اتسجلت المهمة", 2: "📝 اتسجلت مهمتين"}.get(n, f"📝 اتسجلت {n} مهام")
    lines = [f"{head} ✅"]
    for r in saved[:10]:
        one = " ".join(r["text"].split())
        lines.append(f"• {one[:200]}{'…' if len(one) > 200 else ''}")
    if n > 10:
        lines.append(f"… و{n - 10} كمان")
    return "\n".join(lines)
