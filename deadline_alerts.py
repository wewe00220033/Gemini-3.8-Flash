# -*- coding: utf-8 -*-
"""
deadline_alerts.py — تنبيه المواعيد الحرجة اللي بتيجي جوه الاقتراحات (T-242 / B-4).

- الاقتراح يبقى حرج لو فيه كلمة خطر (تجربة مجانية بتنتهي، تجديد اشتراك، فاتورة، خصم، آخر موعد) ومعاها وقت.
- الموعد بيتحسب من الكلام نفسه: «يوم 27 ديسمبر الساعة 10:23 مساءً ... خلال 3 أيام» = 30 ديسمبر 10:23 م. من غير تاريخ في الكلام، المدة من وقت الفويس.
- موعد غامض («قربت تنتهي»، «يوم أو يومين»): بيسأل المالك، ومابيخمّنش تاريخ.
- الإرسال: فوراً، وبعدها قبل الموعد بـ24 ساعة وبـ6 ساعات. زرار «تم» بيوقف الباقي. من غير موديل ومن غير شبكة هنا.
- الحالة في state/deadline_alerts.json، فالـ Restart مابيكررش ومابيضيّعش. suggestions.md بيتقري بس.
"""
import datetime
import hashlib
import logging
import os
import re
import threading
import time

import store
from config import Config

logger = logging.getLogger("alsami.deadlines")

H = 3600
BEFORE_S = (24 * H, 6 * H)                                       # التذكير قبل الموعد
RETRY_S = 300                                                    # الإرسال وقع: محاولة تانية بعد 5 دقايق
HISTORY_DAYS = 14                                                # أول تشغيل: رسالة واحدة مجمّعة من آخر 14 يوم
VAGUE_S = 3 * 86400                                              # الغامض الأقدم من كده مابيتسألش عنه
KEEP_S = 30 * 86400
_lock = threading.RLock()

_MONTHS = {m: i for i, names in enumerate((("يناير",), ("فبراير",), ("مارس",), ("ابريل",), ("مايو",), ("يونيو", "يونيه"), ("يوليو", "يوليه"), ("اغسطس",),
                                           ("سبتمبر",), ("اكتوبر",), ("نوفمبر",), ("ديسمبر",)), 1) for m in names}
_NUM = {"واحد": 1, "اتنين": 2, "اثنين": 2, "تلات": 3, "تلاته": 3, "ثلاث": 3, "ثلاثه": 3, "اربع": 4, "اربعه": 4, "خمس": 5, "خمسه": 5, "ست": 6, "سته": 6,
        "سبع": 7, "سبعه": 7, "تمن": 8, "تمانيه": 8, "ثماني": 8, "ثمانيه": 8, "تسع": 9, "تسعه": 9, "عشر": 10, "عشره": 10}
_UNIT = {"ساعه": H, "ساعات": H, "ساعتين": 2 * H, "يوم": 86400, "ايام": 86400, "يومين": 2 * 86400, "اسبوع": 7 * 86400, "اسابيع": 7 * 86400, "اسبوعين": 14 * 86400}
_N = r"(?:\d{1,3}|" + "|".join(sorted(_NUM, key=len, reverse=True)) + ")"
_U = "|".join(sorted(_UNIT, key=len, reverse=True))

# الكلام بيتطبّع الأول (_norm)، فالأنماط هنا من غير همزات ومن غير تاء مربوطة
_ENDS = r"(?:(?:ه|ب|س)?(?:ت|ي)?نتهي|انتهاء\w*|الانتهاء|(?:ه|ب)(?:ت|ي)خلص|expir\w*)"
_THING = r"(?:تجرب\w*\s+(?:ال)?مجاني\w*|(?:ال)?فتره\s+(?:ال)?تجريبي\w*|trial|اشتراك\w*|باقت?\w*|صلاحيه|دومين|(?:ال)?استضافه|(?:ال)?عرض|ترخيص|licen[sc]e)"
_DANGER = re.compile(
    rf"{_ENDS}.{{0,45}}?(?<!\w)(?:ال|لل|بال)?{_THING}|(?<!\w)(?:ال|لل|بال)?{_THING}.{{0,60}}?(?<!\w){_ENDS}"
    r"|(?:تجديد|(?:ه|ب|س)?(?:ي|ت)تجدد)\s+(?:ال)?(?:اشتراك\w*|باقه|دومين|استضافه)|(?<!\w)(?:ال)?فاتوره(?!\w)|(?:ه|س)(?:ي|ت)(?:ت?خصم)(?!\w)"
    rf"|الايام\s+المتبقيه.{{0,60}}?{_ENDS}"
    r"|(?:اخر|اقصي)\s+(?:موعد|ميعاد|معاد)|(?:موعد|ميعاد)\s+(?:نهائي|(?:ال)?(?:دفع|سداد|استحقاق))|deadline", re.I)
_GONE = re.compile(r"(?<!\w)(?:لغيت|لغينا|الغيت|الغي|الغينا|اتلغت|اتلغي)(?!\w)|تم\s+(?:الغاء|التجديد|الدفع|السداد)")
_IDLE = re.compile(r"(?<!\w)(?:سيناريو|افتراضي\w*|(?:ال)?نموذج\s+(?:ال)?تجاري|مثال\w*|مقترح\w*|دراسه|مقارنه)(?!\w)")          # كلام عن فكرة، مش موعد عند المالك
_VAGUE = re.compile(rf"(?<!\w)(?:قارب\w*|قرب\w*|قريب\w*|اوشك\w*|وشك|الايام\s+المتبقيه)(?!\w)|(?<!\w)(?:{_N}\s+)?(?:{_U})\s+او\s+(?:{_N}|{_U}|اقل|اكتر)(?!\w)")
_REL = re.compile(rf"(?<!\w)(?:خلال|بعد|فاضل|باقي|متبقي|كمان|(?:ال)?مده|لمده)\s+(?:(?:حوالي|تقريبا)\s+)?(?:({_N})\s+)?({_U})(?!\w)")
_SOMEDAY = re.compile(r"(?<!\w)(?:يوم\s+(?:ال)?(?:جمعه|سبت|احد|حد|اثنين|اتنين|ثلاثاء|تلات|اربعاء|اربع|خميس)|(?:اول|اخر|نص|نهايه)\s+(?:الشهر|الاسبوع|السنه)"
                      r"|(?:الشهر|الاسبوع)\s+(?:الجاي|القادم)|(?:بعد|خلال|كمان)\s+(?:شهر|شهرين|\d+\s+شهور)|النهارده|اليوم|الليله)(?!\w)")
_TOMORROW = re.compile(r"(?<!\w)(بعد\s+)?(?:بكره|بكرا|غدا)(?!\w)")
_DATE = re.compile(r"(?<!\d)(\d{1,2})\s+(" + "|".join(_MONTHS) + r")(?:\s+(\d{4}))?|(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)|(?:يوم|بتاريخ|موعد|لحد)\s+(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?!\d)")
_TIME = re.compile(r"الساعه\s+(\d{1,2})(?::(\d{2}))?\s*(صباح\w*|مساء\w*|ص|م|الضهر|بالليل)?(?!\w)")


def _norm(s: str) -> str:
    s = str(s or "").translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    s = re.sub(r"[\u064B-\u0652\u0640]", "", s)
    return re.sub(r"\s+", " ", re.sub("[أإآ]", "ا", s).replace("ة", "ه").replace("ى", "ي"))


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(str(getattr(Config, "DISPLAY_TZ", "") or "Africa/Cairo"))
    except Exception:
        return datetime.timezone(datetime.timedelta(hours=2))


def _explicit(t: str, at: float):
    """أول تاريخ مكتوب: (وقته، مكتوب معاه ساعة؟) أو None. من غير سنة = أقرب سنة لوقت الفويس."""
    m = _DATE.search(t)
    if not m:
        return None
    base = datetime.datetime.fromtimestamp(at, _tz())
    if m[1]:
        d, mo, y = int(m[1]), _MONTHS[m[2]], m[3]
    elif m[4]:
        y, mo, d = m[4], int(m[5]), int(m[6])
    else:
        d, mo, y = int(m[7]), int(m[8]), m[9]
    hh, mm, c = 23, 59, _TIME.search(t, m.end())
    if c and int(c[1]) <= 23 and int(c[2] or 0) <= 59:
        hh, mm = int(c[1]), int(c[2] or 0)
        if hh < 12 and (c[3] or "")[:1] in ("م", "ب"):
            hh += 12
        elif hh == 12 and (c[3] or "").startswith("ص"):
            hh = 0
    out = []
    for yy in ([int(y)] if y else [base.year - 1, base.year, base.year + 1]):
        try:
            out.append(datetime.datetime(yy, mo, d, hh, mm, tzinfo=_tz()).timestamp())
        except ValueError:
            pass
    return (min(out, key=lambda x: abs(x - at)), bool(c)) if out else None


def detect(text: str, at: float):
    """None = مش موعد حرج. {"due": وقت} = موعد مفهوم. {"due": None} = خطر وموعده غامض، يتسأل عنه."""
    t = _norm(text)
    if not _DANGER.search(t) or _GONE.search(t) or _IDLE.search(t):
        return None
    date, rel, tom = _explicit(t, at), _REL.search(t), _TOMORROW.search(t)
    if date and date[0] > at + 86400:                            # تاريخ جاي مكتوب = هو الموعد، وأي مدة جنبه وصف
        return {"due": date[0]}
    if _VAGUE.search(t):
        return {"due": None}
    if rel:
        n = _NUM.get(rel[1]) or int(rel[1]) if rel[1] else 1
        span = n * _UNIT[rel[2]]
        return {"due": (date[0] if date else at) + span}
    if date:
        return {"due": date[0]} if date[0] >= at - 86400 else None      # تاريخ قديم = حكاية، مش موعد جاي
    if tom:
        return {"due": at + (2 if tom[1] else 1) * 86400}
    return {"due": None} if _SOMEDAY.search(t) else None         # «آخر موعد يوم الخميس»: مفهوم للمالك، بس أنهي خميس؟ يتسأل


def voice_time(date_s: str, now: float = None) -> float:
    """وقت الفويس للحساب: النهارده = دلوقتي، ويوم قديم = نص اليوم ده (الأرشيف فيه اليوم بس)."""
    now = now or time.time()
    try:
        noon = datetime.datetime.strptime(str(date_s)[:10], "%Y-%m-%d").replace(hour=12, tzinfo=_tz())
    except ValueError:
        return now
    return now if noon.date() >= datetime.datetime.fromtimestamp(now, _tz()).date() else noon.timestamp()


# ---------- الحالة ----------
def enabled() -> bool:
    return bool(getattr(Config, "DEADLINE_ALERTS", True))


def _path() -> str:
    return os.path.join(Config.DATA_DIR, "state", "deadline_alerts.json")


def _load() -> dict:
    d = store.load_json_tolerant(_path(), {})
    d["items"] = {k: v for k, v in (d.get("items") or {}).items() if isinstance(v, dict) and v.get("text")} if isinstance(d.get("items"), dict) else {}
    return d


def _save(d: dict):
    store.atomic_write_json(_path(), d)


def _key(text: str) -> str:
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:10]


def _row(text, due, at, src, **kw):
    return {"text": " ".join(str(text).split())[:300], "due": due, "at": at, "src": src, "sent": [], "done": False, **kw}


def note(texts, at: float = None, source: str = "", now: float = None) -> int:
    """بيتنادى أول ما الاقتراحات تتكتب. بيسجّل الحرج بس، والإرسال في tick. لو نفس الفويس فيه موعد مفهوم، الغامض اللي معاه مابيتسألش عنه."""
    if not enabled():
        return 0
    now = now or time.time()
    at = at or now
    found = [(t, r) for t in texts for r in [detect(t, at)] if r]
    if any(r["due"] for _, r in found):
        found = [(t, r) for t, r in found if r["due"]]
    n, dues = 0, set()
    with _lock:
        d = _load()
        for t, r in found:
            old = r["due"] <= now if r["due"] else at < now - VAGUE_S        # فويس من الأرشيف وموعده عدّى
            if old or _key(t) in d["items"] or (r["due"] and r["due"] in dues):
                continue
            if r["due"]:
                dues.add(r["due"])
            d["items"][_key(t)] = _row(t, r["due"], at, str(source)[:40])
            n += 1
        if n:
            _save(d)
    return n


_ROW = re.compile(r"^- ([0-9a-f]+) \| (\d{4}-\d\d-\d\d) \| (\w+) \| (\w+) \| (.*?)(?: <!-- key:.*?-->)?\s*$")


def scan_history(path: str, now: float, days: int = HISTORY_DAYS) -> list:
    """[(النص، الموعد أو None، وقت التسجيل)] من الاقتراحات القديمة: اللي لسه موعده قدام، والغامض من آخر 3 أيام بس. قراية بس."""
    out, since, seen = [], now - days * 86400, {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = _ROW.match(line)
                if not m or m[3] != "pending":
                    continue
                at = voice_time(m[2], now)                       # السطر فيه اليوم بس
                if at < since:
                    continue
                r = detect(m[5], at)
                if r and (r["due"] > now if r["due"] else at > now - VAGUE_S) and r["due"] not in seen.setdefault(m[2], set()):
                    if r["due"]:
                        seen[m[2]].add(r["due"])
                    out.append((m[5], r["due"], at))
    except OSError:
        return []
    return out


# ---------- الرسايل ----------
def _when(d: dict, now: float) -> str:
    import renewal_reminder as rr
    if not d["due"]:
        return "❔ الموعد مش واضح في الكلام، ومش هخمّنه."
    left = d["due"] - now
    return f"⏳ {rr._clock(d['due'])} تقريباً، " + (f"فاضل {rr._span(left)}." if left > 0 else "الموعد عدّى.")


def message(key: str, d: dict, now: float) -> tuple:
    """(النص، الزراير)."""
    b = lambda text, act: {"text": text, "callback_data": f"da:{act}:{key}"}
    if d["due"]:
        return f"⏰ موعد محتاج تلحقه\n\n«{d['text']}»\n{_when(d, now)}", {"inline_keyboard": [[b("✅ تم، بطّل تذكير", "done")]]}
    return (f"⏰ كلام فيه موعد مهم ومحتاج تأكيد\n\n«{d['text']}»\n{_when(d, now)}\nينتهي إمتى؟",
            {"inline_keyboard": [[b("بكرة", "1"), b("بعد 3 أيام", "3"), b("بعد أسبوع", "7")], [b("✅ خلص أو مش مهم", "done")]]})


def _stage(d: dict, now: float):
    """المرحلة اللي وقتها جه ولسه ماتبعتتش: now · 24 · 6. مرحلتين فاتوا مع بعض = رسالة واحدة."""
    if d["done"] or (d["due"] and now >= d["due"] and "now" in d["sent"]):
        return []
    due = ["now"] if "now" not in d["sent"] else []
    if d["due"]:
        due += [str(s // H) for s in BEFORE_S if now >= d["due"] - s and str(s // H) not in d["sent"]]
    return due


def tick(send, now: float = None) -> int:
    """بيتنادى كل نص دقيقة. send(text, markup) بترجّع رقم الرسالة أو None. يرجّع عدد الرسايل اللي وصلت."""
    now = now or time.time()
    if not enabled():
        return 0
    n = 0
    with _lock:
        d = _load()
        if not d.get("history_done"):
            import memory
            for text, due, at in scan_history(memory.suggestions_path(), now):
                d["items"].setdefault(_key(text), _row(text, due, at, "history", batch=True))
            d["history_done"] = now
            _save(d)
        if now < d.get("retry_at", 0):
            return 0
        old = [k for k, v in d["items"].items() if (v["due"] or v["at"]) < now - KEEP_S]
        ready = [(k, v, s) for k, v in d["items"].items() for s in [_stage(v, now)] if s and k not in old]
        if old:
            for k in old:
                del d["items"][k]
            _save(d)
    batch = [r for r in ready if r[1].get("batch") and "now" in r[2]]
    if len(batch) > 1:                                           # القديم كله في رسالة واحدة، والتذكير بعد كده لكل موعد لوحده
        lines = [f"{i}. «{v['text']}»\n{_when(v, now)}" for i, (_, v, _s) in enumerate(batch, 1)]
        jobs = [(batch, f"⏰ مواعيد لقيتها في كلام آخر {HISTORY_DAYS} يوم\n\n" + "\n\n".join(lines),
                 {"inline_keyboard": [[{"text": f"✅ {i} تم", "callback_data": f"da:done1:{k}"}] for i, (k, _v, _s) in enumerate(batch[:8], 1)]})]
        jobs += [([r], *message(r[0], r[1], now)) for r in ready if r not in batch]
    else:
        jobs = [([r], *message(r[0], r[1], now)) for r in ready]
    for rows, text, markup in jobs:
        ok = send(text, markup)
        with _lock:
            cur = _load()
            for k, _v, stages in rows:
                if ok and k in cur["items"]:
                    cur["items"][k]["sent"] = list(dict.fromkeys(cur["items"][k]["sent"] + stages))
            cur["retry_at"] = 0 if ok else now + RETRY_S
            _save(cur)
        if not ok:
            logger.warning("⚠️ deadline: الرسالة ماوصلتش، محاولة تانية بعد 5 دقايق")
            break
        n += 1
        logger.info("⏰ deadline: اتبعت (%s)", "، ".join(k for k, _v, _s in rows))
    return n


def answer(act: str, key: str, now: float = None) -> str:
    """ضغطة زرار: done يوقف التذكير، ورقم = المالك حدد بعد كام يوم."""
    now = now or time.time()
    with _lock:
        d = _load()
        v = d["items"].get(key)
        if not v:
            return "الموعد ده مش متسجل عندي"
        if act.startswith("done"):
            v["done"] = True
            text = f"✅ تمام، مش هفكّرك بده تاني.\n\n«{v['text']}»"
        elif act.isdigit() and 1 <= int(act) <= 60:
            v.update(due=now + int(act) * 86400, sent=["now"], done=False)
            v["sent"] += [str(s // H) for s in BEFORE_S if now >= v["due"] - s]
            text = f"✅ اتسجّل.\n\n«{v['text']}»\n{_when(v, now)} هفكّرك قبلها."
        else:
            return "اختيار مش معروف"
        _save(d)
    return text


def open_count(now: float = None) -> int:
    now = now or time.time()
    return sum(1 for v in _load()["items"].values() if not v["done"] and (not v["due"] or v["due"] > now))
