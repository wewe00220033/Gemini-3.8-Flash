# -*- coding: utf-8 -*-
"""
tasks_answer.py — يرد على «عندي إيه مفتوح؟» من ملخص مهام Zizo Hub اللي الكمبيوتر بيرفعه (للقراءة بس، ومن غير موديل).

- السؤال يتعرف لو **كل** كلماته من كلمات السؤال المعروفة. كلمة واحدة غريبة تكفي نسيبه، عشان كلام المالك
  للوكلاء («كمّل اللي فاضل في المشروع») مايتفهمش غلط.
- البوت مابيكتبش في الملف ولا في Zizo Hub.
"""
import html
import json
import logging
import re

import config          # config.Config وقت التشغيل: DATA_DIR قد يُعاد توجيهه
import glossary
import guards

logger = logging.getLogger(__name__)

_ASK = set("ايه كام قول قولي قوللي وريني هات هاتلي هاتي اعرض اعرضلي اديني ابعتلي اعرف فين".split())
_MINE = set("عندي ورايا وراي عليا فاضلي ليا مهامي تاسكاتي".split())
_TASK = set("مهام المهام مهمه المهمه مهمات مهامي تاسك تاسكات التاسكات تاسكاتي task tasks".split())
_DEFERRED = set("متاجل متاجله المتاجل المتاجله مؤجله المؤجله مؤجل المؤجل".split())
_DOING = set("شغال شغاله الشغال الشغاله".split())
_OPEN = _DEFERRED | _DOING | set("مفتوح مفتوحه المفتوح المفتوحه فاضل فاضله الفاضل الفاضله فاضلي".split())
_REST = set("لي اللي لسه من في و كده بس حاجه حاجات كل كلها كلهم هي هو دي ده تاني كمان دلوقتي النهارده انهارده عايز عاوز ممكن "
            "طيب طب بص يا صديقي بوت يابوت معلش سمحت لو فضلك zizo hub زيزو هاب".split())
_KNOWN = _ASK | _MINE | _TASK | _OPEN | _REST

_SECTIONS = (("in_progress", "🔵 شغالة دلوقتي"), ("open", "⚪ لسه ما بدأتش"), ("deferred", "⏸️ متأجلة"))
_FEW = {"in_progress": 10, "open": 12, "deferred": 5}
_MISSING = "📋 ملخص المهام مش عندي دلوقتي. بيوصلني من الكمبيوتر وهو شغال، فجرّب تاني بعد شوية."


def asked(text):
    """"" لو مش سؤال عن المهام، وإلا المطلوب: all أو deferred أو in_progress."""
    text = re.sub(r"🗣\ufe0f?\s*\d+\s*:", " ", text or "")          # علامة المتكلم اللي التفريغ بيحطها
    words = set(re.findall(r"\w+", glossary.normalize(text)))
    if not getattr(config.Config, "TASKS_ANSWER_ENABLED", True) or not words or words - _KNOWN:
        return ""
    whose, what, how = words & _MINE, words & _TASK, words & _OPEN
    core = words - _REST
    if not ((words & _ASK and ((whose and how) or (what and (whose or how)))) or (what and how) or core in ({"ورايا", "ايه"}, {"عندي", "ايه"}, {"مهامي"})):
        return ""
    return "deferred" if how and how <= _DEFERRED else "in_progress" if how and how <= _DOING else "all"


def _load():
    try:
        with open(config.Config.ZIZO_HUB_STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if data["schema"] != "zizo_hub_state/v1":
            raise ValueError("schema")
        return [(str(t["id"]), str(t["title"]), t["status"], t.get("priority")) for t in data["tasks"]], int(data.get("omitted") or 0), str(data.get("generated_at") or "")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.warning("⚠️ tasks_answer: ملخص المهام مش سليم (%s)", type(e).__name__)
        return None


def _line(tid, title, priority):
    title = " ".join(guards.strip_paths(title).split())
    if len(title) > 120:
        title = title[:120].rsplit(" ", 1)[0] + "…"
    return f"• {'❗ ' if priority == 'high' else ''}{html.escape(title)} ({html.escape(tid)})"


def reply(want="all"):
    """نص الرد بصيغة HTML لتليجرام. الأهم الأول، والمتأجل مختصر إلا لو السؤال عنه هو."""
    got = _load()
    if got is None:
        return _MISSING
    tasks, omitted, when = got
    parts = []
    for key, name in _SECTIONS:
        rows = [t for t in tasks if t[2] == key]
        if want not in ("all", key) or not rows:
            continue
        few = _FEW[key] if want == "all" else len(rows)
        lines = [f"<b>{name} ({len(rows)})</b>"] + [_line(i, title, p) for i, title, _, p in rows[:few]]
        if len(rows) > few:
            lines.append(f"… و{len(rows) - few} كمان" + (". اسألني «إيه المتأجل عندي؟» أعرضهم كلهم" if key == "deferred" else ""))
        parts.append("\n".join(lines))
    if not parts:
        parts = ["مفيش حاجة هنا ✅"]
    if omitted:
        parts.append(f"وفيه {omitted} مهمة كمان ماوصلتنيش، شوفها في Zizo Hub.")
    if when:
        parts.append(f"🕒 آخر تغيير وصلني من Zizo Hub: {html.escape(when)}")
    return "📋 <b>مهامك</b>\n\n" + "\n\n".join(parts)
