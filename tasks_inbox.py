# -*- coding: utf-8 -*-
"""
tasks_inbox.py — التقاط «سجل مهمة: ...» من الفويس أو النص، بلا LLM وبلا شبكة.

- السيرفر يضيف سطراً واحداً لكل مهمة إلى memory/tasks.ndjson (Append-Only + fsync) لحظة الأرشفة وقبل أي إرسال.
- الكمبيوتر يسحب الملف عبر tools/active_context_watcher.py، ولا يمسح منه شيئاً أبداً.
- الأمر يُقبل في أول الجملة فقط، حتى لا يتحول الكلام *عن* الميزة إلى مهام.
"""
import hashlib
import os
import re
import time

import store

MAX_CHARS = 4000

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
    + rf"|(?:{_w('مهام')}|{_w('المهمه')}\s+{_w('دي')}|{_w('المهام')}\s+{_w('دي')}){_END}\s*[:：،,]\s*"
    + ")",
    re.I,
)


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


def capture(text, source_id, via="voice", ts=None):
    """يحفظ المهام الموجودة في النص ويعيد السجلات المحفوظة فعلاً. نفس المصدر لا يتكرر. يرفع OSError لو فشلت الكتابة."""
    bodies = parse(text)
    if not bodies:
        return []
    known = {r.get("id") for r in store.read_json_lines(path()) if isinstance(r, dict)}
    _close_torn_line(path())
    ts = time.time() if ts is None else ts
    saved = []
    for body in bodies:
        tid = "V-" + hashlib.sha256(f"{source_id}\n{body}".encode("utf-8")).hexdigest()[:8]
        rec = {"id": tid, "text": body, "ts": int(ts), "source": str(source_id), "via": via}
        if tid not in known:
            store.append_json_line(path(), rec)
            known.add(tid)
        saved.append(rec)
    return saved


def ack(saved):
    """رسالة التأكيد (نص عادي): تعرض ما حُفظ ليظهر أي خطأ سمع فوراً."""
    head = "📝 اتسجلت المهمة" if len(saved) == 1 else f"📝 اتسجلت {len(saved)} مهام"
    lines = [f"{head} ✅"]
    for r in saved[:10]:
        one = " ".join(r["text"].split())
        lines.append(f"• {one[:200]}{'…' if len(one) > 200 else ''}")
    if len(saved) > 10:
        lines.append(f"… و{len(saved) - 10} كمان")
    return "\n".join(lines)
