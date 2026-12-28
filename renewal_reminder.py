# -*- coding: utf-8 -*-
"""
renewal_reminder.py — تذكير تجديد استضافة Bot-Hosting المجانية بزراير (T-214).

- الخطة المجانية بتخلص بعد 4 أيام من آخر تجديد. بعدها 3 أيام سماح والبوت واقف، وبعدهم الاستضافة بتمسح البوت بملفاته.
- التجديد من متصفح المالك بس: الموقع رافض أي تجديد آلي، والـ API الرسمي مابيرجّعش تاريخ الانتهاء (اتفحص 2026-12-28).
  فالبوت بيسأل، والمالك بيجاوب، ومفيش هنا أي نداء للاستضافة.
- السؤال بييجي بعد RENEWAL_EVERY_MIN من آخر تجديد، وبيتكرر كل ساعة لحد «أيوة جدّدت». السؤال الجديد بيمسح القديم عشان الشات مايتمليش.
- الحالة في state/renewal_reminder.json، فالـ Restart مابيضيّعش حاجة. لو الملف ضاع، بيسأل بدل ما يسكت.
"""
import datetime
import logging
import os
import threading
import time

import store
from config import Config

logger = logging.getLogger("alsami.renewal")

URL = "https://bot-hosting.net/dash/billings"
PLAN_S = 4 * 86400
GRACE_S = 3 * 86400
AGAIN_S = 3600                          # بيكرر السؤال كل ساعة
RETRY_S = 300                           # الإرسال وقع: محاولة تانية بعد 5 دقايق
DOUBLE_TAP_S = 3600                     # «جدّدت» مرتين ورا بعض = تجديد واحد. الموقع نفسه مابيسمحش بتجديدين في أقل من يوم
FIRST = 1798363020                      # 2026-12-27 11:17 القاهرة: آخر تجديد المالك أكّده قبل ما التذكير يتعمل
_DAYS = ("الاتنين", "التلات", "الأربع", "الخميس", "الجمعة", "السبت", "الأحد")
_lock = threading.RLock()


def enabled() -> bool:
    return bool(getattr(Config, "RENEWAL_REMINDER", True))


def _path() -> str:
    return os.path.join(Config.DATA_DIR, "state", "renewal_reminder.json")


def _load() -> dict:
    d = store.load_json_tolerant(_path(), {})
    num = lambda k, default: d[k] if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) else default
    return {"last": num("last", FIRST), "ask_at": num("ask_at", 0), "mid": d.get("mid"), "asked": int(num("asked", 0))}


def _save(d: dict):
    store.atomic_write_json(_path(), d)


def every_s() -> int:
    return int(getattr(Config, "RENEWAL_EVERY_MIN", 1500) or 1500) * 60


def due_at(d: dict = None) -> float:
    """ميعاد السؤال الجاي. تغيير المدة من اللوحة بيمشي على طول، والتأجيل بيتحسب من وقته."""
    d = d or _load()
    return max(d["last"] + every_s(), d["ask_at"])


def _clock(ts: float) -> str:
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(str(getattr(Config, "DISPLAY_TZ", "") or "Africa/Cairo"))
    except Exception:
        tz = datetime.timezone(datetime.timedelta(hours=2))
    t = datetime.datetime.fromtimestamp(ts, tz)
    return f"{_DAYS[t.weekday()]} {t.day}/{t.month} الساعة {t.hour % 12 or 12}:{t.minute:02d} {'م' if t.hour >= 12 else 'ص'}"


def _span(seconds: float) -> str:
    """«2 يوم و5 ساعة». أقل من ساعة بالدقايق."""
    m = max(0, int(seconds // 60))
    days, hours = m // 1440, m % 1440 // 60
    if not days and not hours:
        return f"{m} دقيقة"
    return " و".join(x for x in (f"{days} يوم" if days else "", f"{hours} ساعة" if hours else "") if x)


def left_line(d: dict, now: float) -> str:
    end = d["last"] + PLAN_S
    if now < end:
        return f"{'⚠️' if end - now < 86400 else '⏳'} فاضل {_span(end - now)}، لحد {_clock(end)}."
    if now < end + GRACE_S:
        return f"🚨 الـ4 أيام خلصوا {_clock(end)}. فاضل {_span(end + GRACE_S - now)} سماح، وبعدها الاستضافة بتمسح البوت بملفاته."
    return "🚨 حسب آخر تجديد متسجل عندي، فترة السماح كمان خلصت. افتح الصفحة وبص بنفسك."


def question(d: dict, now: float) -> str:
    return f"🔄 جدّدت استضافة البوت؟\n\nآخر تجديد متسجل: {_clock(d['last'])}.\n{left_line(d, now)}\n\nافتح الصفحة، دوس «Renew for 4 days»، وارجع جاوبني هنا."


def buttons(again: bool = True) -> dict:
    rows = [[{"text": "🔗 افتح صفحة التجديد", "url": URL}], [{"text": "✅ أيوة جدّدت دلوقتي", "callback_data": "rn:yes"}]]
    if again:
        rows.append([{"text": "❌ لسه، فكّرني بعد ساعة", "callback_data": "rn:no"}])
    return {"inline_keyboard": rows}


def tick(send, delete=None, now: float = None) -> bool:
    """بيتنادى كل نص دقيقة. send(text, markup) بترجّع رقم الرسالة أو None. True لو سأل."""
    now = now or time.time()
    if not enabled():
        return False
    with _lock:
        d = _load()
        if now < due_at(d):
            return False
        d["ask_at"] = now + RETRY_S                             # قبل الإرسال: لو وقع في النص مايفضلش يبعت كل نص دقيقة
        _save(d)
        text = question(d, now)
    mid = send(text, buttons())
    if not mid:
        logger.warning("⚠️ renewal: السؤال ماوصلش، محاولة تانية بعد 5 دقايق")
        return False
    with _lock:
        cur = _load()
        if cur["last"] != d["last"]:                            # جاوب من اللوحة والسؤال في الطريق
            old = mid
        else:
            old, cur["mid"], cur["asked"], cur["ask_at"] = cur["mid"], mid, cur["asked"] + 1, now + AGAIN_S
            _save(cur)
    if old and delete is not None:
        delete(old)
    logger.info("🔄 renewal: سألت المالك (مرة %d من آخر تجديد)", cur["asked"])
    return True


def renewed(now: float = None) -> tuple:
    """المالك أكد إنه جدّد. (النص، اتسجل تجديد جديد؟)"""
    now = now or time.time()
    with _lock:
        d = _load()
        fresh = now - d["last"] >= DOUBLE_TAP_S
        if fresh:
            d = {"last": now, "ask_at": 0, "mid": None, "asked": 0}
            _save(d)
    return f"✅ {'اتسجّل التجديد' if fresh else 'متسجّل بالفعل'}: {_clock(d['last'])}.\n{left_line(d, now)}\nهسألك تاني {_clock(due_at(d))}.", fresh


def later(now: float = None) -> str:
    """«لسه»: سؤال تاني بعد ساعة من الدوسة. ضغطة على رسالة قديمة بعد ما جدّد مابتغيّرش حاجة."""
    now = now or time.time()
    with _lock:
        d = _load()
        if now >= d["last"] + every_s():
            d["ask_at"] = now + AGAIN_S
            _save(d)
    return f"تمام، هسألك تاني {_clock(due_at(d))}.\n{left_line(d, now)}"


def screen(now: float = None) -> tuple:
    """شاشة اللوحة: الحالة، وتسجيل تجديد بدري، والمدة."""
    import panel
    now, d = now or time.time(), _load()
    on, every = enabled(), every_s() // 60
    ask = f"السؤال الجاي: {_clock(max(due_at(d), now))}." if on else "التذكير مقفول."
    text = (f"🔄 تجديد الاستضافة\n\nآخر تجديد متسجل: {_clock(d['last'])}.\n{left_line(d, now)}\n{ask}\n"
            f"بسألك بعد {every // 60} ساعة{f' و{every % 60} دقيقة' if every % 60 else ''} من كل تجديد، وبكرر كل ساعة لحد ما تأكد.\n\nصفحة التجديد: {URL}\n(/renewal)")
    pick = lambda m, label: panel.btn(("◉ " if every == m else "○ ") + label, f"rn:every:{m}")
    return text, panel.kb([[panel.btn("✅ جدّدت دلوقتي", "rn:early")],
                           [pick(1450, "24س+10د"), pick(1500, "25 ساعة"), pick(1560, "26 ساعة")],
                           [panel.btn("✏️ مدة تانية", "S:e:renewal_every_min"), panel.btn("🔕 اقفل" if on else "🔔 شغّل", f"rn:{'off' if on else 'on'}")],
                           [panel.btn("🏠", "p:home")]])
