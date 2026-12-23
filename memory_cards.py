# -*- coding: utf-8 -*-
"""
بطاقات ثابتة تقراها الرسالة التالتة (T-59):
- memory/OWNER_CARD.md: صاحب البوت (حياته وأسرته وشغله وطريقته).
- memory/projects/<اسم>.md: ملف لكل مشروع. فتح مشروع تاني مابيلمسوش، فيفضل موجود بعد أسبوع أو شهر.

شكل ملف المشروع: `# الاسم`، وسطر `- بينطقه: اسم، اسم تاني`، وبعدهم أي أقسام. آخر قسم `## السجل` بيتزوّد
سطر كل ما صاحبه يتكلم عن المشروع (إضافة بس). التعديل بالإيد في أي وقت، ومافيش حاجة هنا بتمسح أو تعيد كتابة.
المراجعة الدورية (memory_council.py) بتعلّم على السطر القديم «مُستبدَل … بـ» وبتسيبه في الملف، والموديل مابيشوفوش.
"""

import logging
import os
import re
import threading

import store
from config import Config

logger = logging.getLogger(__name__)
LOG_HEADER = "## السجل"
_ALIASES = re.compile(r"^- *بينطقه *: *(.+)$", re.M)
_ONE_PREFIX = r"(?:و|ف)?(?:بال|كال|لل|ال|ب|ل|ك)?"
_PATH_LINE = re.compile(r"^- *المسار *:.*\n?", re.M)           # محفوظ في الملف، ومابيتبعتش للموديل (T-71)
_FRAME = re.compile(r"\[نسخة ذهبية[^\]]*\]|[📌🔹]")          # زينة النسخة المسبوكة، مابتفيدش الموديل
SUPERSEDED = re.compile(r"^- [^\n]*«مُستبدَل [^\n]*\n?", re.M)
_lock = threading.Lock()


def enabled() -> bool:
    return getattr(Config, "MEMORY_CARDS_MODE", "off") == "on"


def _dir() -> str:
    return getattr(Config, "MEMORY_DIR", os.path.join(Config.DATA_DIR, "memory"))


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8-sig", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _clip(text: str, cap: int) -> str:
    """قص على آخر سطر كامل، عشان مايوصلش نص معلومة."""
    return text if len(text) <= cap else text[:cap].rsplit("\n", 1)[0].rstrip()


def _norm(text: str) -> str:
    import memory_index
    return " " + re.sub(r"[^\w.]+", " ", memory_index._norm_arabic(text)) + " "


def known_paths() -> list:
    """المسارات المكتوبة في البطاقات، عشان الحارس يعرفها حتى لو فيها مسافات."""
    try:
        return [p for c in projects() for ln in _PATH_LINE.findall(c["body"]) for p in re.findall(r"`([^`]+)`", ln)]
    except Exception as e:                  # البطاقات عمرها ما توقف الرسالة. الحارس بيمسح الشكل المعتاد من غيرها
        logger.warning("⚠️ memory_cards: %s", type(e).__name__)
        return []


def owner_card(cap: int = 3000) -> str:
    return _clip(SUPERSEDED.sub("", _read(os.path.join(_dir(), "OWNER_CARD.md"))).strip(), cap)


def projects() -> list:
    """[{path, name, aliases, body, log}] لكل ملف مشروع سليم."""
    folder, out = os.path.join(_dir(), "projects"), []
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".md"))
    except OSError:
        return out
    for n in names:
        text = _read(os.path.join(folder, n))
        title = re.match(r"# +(.+)", text)
        if not title:
            continue
        said = _ALIASES.search(text)
        body, _, log = text.partition(LOG_HEADER)
        out.append({"path": os.path.join(folder, n), "name": title.group(1).strip(), "body": SUPERSEDED.sub("", body).strip(),
                    "aliases": [title.group(1).strip()] + [a.strip() for a in re.split("[،,]", said.group(1) if said else "") if a.strip()],
                    "log": [x for x in log.splitlines() if x.startswith("- ")]})
    return out


def _hits(card: dict, norm_text: str) -> int:
    keys = {k for a in card["aliases"] if len(k := _norm(a).strip()) >= 3}
    return sum(len(re.findall(rf"(?<=\s){_ONE_PREFIX}{re.escape(k)}(?=\s)", norm_text)) for k in keys)


def pick(text: str, recent=(), limit: int = 2) -> list:
    """
    المشاريع اللي الفويس بيتكلم عنها، الأكتر ذكراً الأول. لو ماذكرش اسم مشروع («كمّل اللي كنا فيه») فالمشروع
    من آخر رسالة ذكرت واحد، ومعاه sure=False. مافيش ده ولا ده: قايمة فاضية.
    """
    cards = projects()
    now = _norm(text)
    found = sorted(((n, c) for c in cards if (n := _hits(c, now))), key=lambda x: -x[0])
    if found:
        return [{**c, "sure": True} for _, c in found[:limit]]
    for old in recent:                                   # الأحدث الأول
        found = sorted(((n, c) for c in cards if (n := _hits(c, _norm(old)))), key=lambda x: -x[0])
        if found:
            return [{**found[0][1], "sure": False}]
    return []


def label(cards: list, text: str) -> str:
    """اسم المشروع لأول الرسالة. التخمين بيتكتب بس لو الفويس نفسه بيقول «كمّل» أو «اللي كنا فيه»."""
    follows = bool(re.search(r" (?:ن|و|ف)?كمل| وقفنا | كنا ", _norm(text)))
    return "، ".join(c["name"] if c["sure"] else f"غالباً {c['name']}" for c in cards if c["sure"] or follows)


def show(card: dict, cap: int = 1700) -> str:
    log = "\n".join(re.sub(r" *<!--.*?-->", "", x) for x in card["log"][-3:])
    head = "" if card["sure"] else "(غالباً ده المشروع، من آخر رسالة مش من الفويس ده)\n"
    return head + _clip(_PATH_LINE.sub("", card["body"]), cap - len(log)) + (f"\nآخر كلام عنه:\n{log}" if log else "")


def recent_messages(skip_entry_id: str = "", limit: int = 4, cap: int = 260) -> list:
    """آخر رسايل قبل الفويس الحالي، الأحدث الأول: [(الوقت، العنوان، النص)]."""
    import archive
    out = []
    try:
        for e in reversed(archive.last_entries(limit + 1)):          # الأرشيف بيرجّع الأقدم الأول
            body = " ".join(_FRAME.sub(" ", str(e.get("polished") or e.get("raw") or "")).split())
            if not body or (skip_entry_id and e.get("entry_id") == skip_entry_id):
                continue
            out.append((str(e.get("meta") or "")[:16], str(e.get("title") or "").strip(), body[:cap]))
    except Exception as e:
        logger.warning("⚠️ memory_cards: تعذّرت قراءة آخر الرسايل: %s", type(e).__name__)
    return out[:limit]


def note(cards: list, line: str, entry_id: str, when: str) -> int:
    """سطر جديد في سجل كل مشروع اتذكر بالاسم. نفس الفويس مايتكتبش مرتين. يعيد عدد الملفات اللي اتكتب فيها."""
    line, n = " ".join(str(line or "").split())[:220], 0
    if not line or not entry_id:
        return 0
    for c in cards:
        if not c.get("sure"):
            continue
        with _lock:
            try:
                text = _read(c["path"])
                if f"<!--{entry_id}-->" in text:
                    continue
                store.append_line(c["path"], ("" if LOG_HEADER in text else f"\n\n{LOG_HEADER}") + f"\n- [{when}] {line} <!--{entry_id}-->")
                n += 1
            except OSError as e:
                logger.warning("⚠️ memory_cards: تعذّرت الكتابة في %s: %s", os.path.basename(c["path"]), type(e).__name__)
    return n
