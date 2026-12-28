# -*- coding: utf-8 -*-
"""
state_guard.py — بيكشف لو ملف بيانات اختفى أو صغر فجأة، بدل ما البوت يكمّل بملف فاضي من غير ما حد يعرف (T-242 / B-2).

- آخر حجم معروف في .state_sizes.json في أصل DATA_DIR، برّه state/ عن قصد: لو state/ كله ضاع، المقارنة تفضل موجودة.
- الملفات اللي بتزيد بس (ndjson وmd) لو صغرت = مشكلة. والملفات اللي بيتغير حجمها طبيعي (jobs بيتضغط، وchecklists بيبدأ ملف جديد لما يكبر، وsettings) لو اختفت بس.
- عدادات القاموس وعدد كلماته أرقام، والمقارنة عليهم هم (حادثة 2026-12-28: العدادات رجعت من 265 لـ 164 بعد Restart).
- المقاس القديم مابيتغيرش طول ما المشكلة قايمة. «/doctor_ok» = المالك عارف، ابدأ من الوضع الحالي.
"""
import json
import logging
import os
import threading
import time

import store
from config import Config

logger = logging.getLogger("alsami.state_guard")

GROWS = ("memory/events.ndjson", "memory/suggestions.md", "memory/glossary_candidates.md", "memory/digest_log.ndjson")
EXISTS = ("state/jobs.ndjson", "state/checklists.ndjson", "state/glossary_hits.json", "state/backup_state.json", "state/renewal_reminder.json", "state/deadline_alerts.json", "settings.json", "glossary.json")
_lock = threading.Lock()


def _path() -> str:
    return os.path.join(Config.DATA_DIR, ".state_sizes.json")


def _read(rel):
    try:
        with open(os.path.join(Config.DATA_DIR, *rel.split("/")), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def measure() -> dict:
    """المقاسات الحالية. ملف مش موجود = مش في النتيجة."""
    out = {}
    for rel in GROWS + EXISTS:
        try:
            out[rel] = os.path.getsize(os.path.join(Config.DATA_DIR, *rel.split("/")))
        except OSError:
            pass
    hits = _read("state/glossary_hits.json")
    if isinstance(hits, dict) and isinstance(hits.get("hits"), dict):
        out["#hits"] = sum(v for v in hits["hits"].values() if isinstance(v, int))
    words = _read("glossary.json")
    if isinstance(words, dict) and isinstance(words.get("entries"), list):
        out["#words"] = len(words["entries"])
    return out


_NAMES = {"#hits": "مجموع عدادات القاموس", "#words": "عدد كلمات القاموس"}


def problems(base: dict, cur: dict) -> dict:
    """{الاسم: الوصف} لكل حاجة نقصت عن آخر مقاس معروف."""
    out = {}
    for k, old in base.items():
        new = cur.get(k)
        if new is None:
            if not k.startswith("#"):
                out[k] = f"{k} اختفى"
            elif base.get("state/glossary_hits.json" if k == "#hits" else "glossary.json") and cur.get("state/glossary_hits.json" if k == "#hits" else "glossary.json"):
                out[k] = f"{_NAMES[k]}: الملف موجود بس مش مقروء"
        elif new < old and (k in GROWS or k in _NAMES):
            out[k] = f"{_NAMES.get(k, k)} نقص من {old:,} لـ {new:,}"
    return out


def check(now: float = None) -> dict:
    """يقارن ويحفظ الزيادة. المشاكل بتفضل ظاهرة لحد ما الملف يرجع أو المالك يقول /doctor_ok."""
    with _lock:
        saved = store.load_json_tolerant(_path(), {})
        base = {k: v for k, v in (saved.get("sizes") or {}).items() if isinstance(v, int)} if isinstance(saved.get("sizes"), dict) else {}
        cur = measure()
        bad = problems(base, cur)
        new = {**base, **{k: v for k, v in cur.items() if k not in bad}}
        if new != base:
            store.atomic_write_json(_path(), {"sizes": new, "at": now or time.time()})
        return bad


def expect(name: str, value: int):
    """نقص متعمّد من جوه البوت (المالك شال كلمة من القاموس): المقاس ينزل معاه من غير تحذير."""
    with _lock:
        saved = store.load_json_tolerant(_path(), {})
        if isinstance(saved.get("sizes"), dict) and saved["sizes"].get(name, 0) > value:
            saved["sizes"][name] = value
            store.atomic_write_json(_path(), saved)


def accept(now: float = None) -> dict:
    """المالك عارف بالنقص: ابدأ القياس من الوضع الحالي. يرجّع اللي كان عليه تحذير."""
    with _lock:
        saved = store.load_json_tolerant(_path(), {})
        base = {k: v for k, v in (saved.get("sizes") or {}).items() if isinstance(v, int)} if isinstance(saved.get("sizes"), dict) else {}
        cur = measure()
        store.atomic_write_json(_path(), {"sizes": cur, "at": now or time.time()})
        return problems(base, cur)
