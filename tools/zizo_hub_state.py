# -*- coding: utf-8 -*-
"""
tools/zizo_hub_state.py — ملخص للقراءة فقط من مهام Zizo Hub، يرفعه active_context_watcher للاستضافة.

- يقرأ tasks.json فقط، ولا يكتب في مجلد Zizo Hub ولا يستورد منه شيئاً: Zizo Hub يظل مستقلاً بلا نت ولا مفاتيح.
- يخرج منه: العدّادات، ولكل مهمة مفتوحة أو مؤجلة: id وtitle وstatus وpriority وupdated_at. لا غير.
- لا يُقرأ ملف الذاكرة أصلاً، فلا تخرج قاعدة معتمدة ولا معلّقة. والدليل والملاحظات والروابط لا تخرج.
- العنوان المشتبه في احتوائه على سر يُستبدل كله، ومسار الجهاز يُقص من بدايته (الشك = حذف).
"""
import hashlib
import json
import re

import active_context as ac

SCHEMA = "zizo_hub_state/v1"
MAX_BYTES = 64 * 1024
MAX_TASKS = 300
TITLE_MAX = 240
HIDDEN = "(عنوان مخفي)"
COUNTS = ("total", "open", "in_progress", "done", "deferred", "missed")
FIELDS = {"id", "title", "status", "priority", "updated_at"}
_STATUS = ("in_progress", "open", "deferred")            # ترتيب العرض
_PRIORITY = ("high", "medium", "low")

_ID_RE = re.compile(r"[A-Z]{1,4}-\d{1,6}")
_WHEN_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?")
# بداية مسار على الجهاز. أسماء المجلدات قد تحوي مسافات، فالقص حتى أقرب علامة إغلاق لا حتى أول مسافة.
_PATH_RE = re.compile(
    r"(?i)(?:\b[a-z]:[\\/]|\\\\\w|(?<![\w.])~[\\/]|%\w+%|\$(?:env:)?\w+[\\/]|(?<![\w./])/(?:[a-z]/|mnt/|home/|users/|root/|tmp/|etc/|var/))"
    r"(?:[^»\"'`)\]}،|\n]|[)\]}](?=[\\/]))*")


def clean_title(text):
    """عنوان آمن من سطر واحد: بلا روابط ولا مسارات جهاز، ولو اشتُبه في سر يُخفى كله."""
    s = ac.scrub_field(_PATH_RE.sub("… ", str(text or "")), TITLE_MAX)
    return s if s and "\\" not in s else HIDDEN


def _status(task):
    s = task.get("status")
    return "in_progress" if s == "open" and task.get("started_at") else s


def _digest(payload):
    body = {k: v for k, v in payload.items() if k not in ("sha256", "generated_at")}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def build(doc, generated_at=""):
    """يبني الملخص من محتوى tasks.json. البصمة لا تشمل وقت التوليد: نفس المهام = نفس البصمة."""
    tasks = [t for t in doc["tasks"] if isinstance(t, dict) and not t.get("archived_at")]      # المؤرشف مخفي عنده هناك
    states = [_status(t) for t in tasks]
    counts = {"total": len(tasks), "open": states.count("open") + states.count("in_progress"),
              **{k: states.count(k) for k in ("in_progress", "done", "deferred", "missed")}}
    rows = []
    for t, state in zip(tasks, states):
        if state not in _STATUS or not _ID_RE.fullmatch(str(t.get("id"))):
            continue
        when = str(t.get("updated_at") or t.get("created_at") or "")
        rows.append({"id": t["id"], "title": clean_title(t.get("title")), "status": state,
                     "priority": t.get("priority") if t.get("priority") in _PRIORITY else "medium",
                     "updated_at": when if _WHEN_RE.fullmatch(when) else ""})
    rows.sort(key=lambda r: (_STATUS.index(r["status"]), _PRIORITY.index(r["priority"]), int(r["id"].split("-")[1])))
    listed = len(rows)
    payload = {"schema": SCHEMA, "counts": counts, "tasks": rows[:MAX_TASKS]}
    while True:
        payload["omitted"] = listed - len(payload["tasks"])
        payload["sha256"] = _digest(payload)
        payload["generated_at"] = str(generated_at)
        if len(encode(payload)) <= MAX_BYTES:
            return payload
        payload["tasks"] = payload["tasks"][:-10]


def encode(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def check(raw):
    """البوابة الأخيرة قبل الرفع: أي حقل زائد أو نص مشتبه فيه ➔ ValueError ولا يُرفع شيء."""
    data = json.loads(raw.decode("utf-8"))
    if len(raw) > MAX_BYTES or data.get("schema") != SCHEMA or data["sha256"] != _digest(data):
        raise ValueError("contract")
    if set(data) != {"schema", "counts", "tasks", "omitted", "sha256", "generated_at"} or set(data["counts"]) != set(COUNTS):
        raise ValueError("fields")
    if not all(type(n) is int for n in (*data["counts"].values(), data["omitted"])):
        raise ValueError("counts")
    for t in data["tasks"]:
        if set(t) != FIELDS or t["status"] not in _STATUS or t["priority"] not in _PRIORITY or not _ID_RE.fullmatch(t["id"]):
            raise ValueError("task")
        if (t["updated_at"] and not _WHEN_RE.fullmatch(t["updated_at"])) or t["title"] != HIDDEN and t["title"] != clean_title(t["title"]):
            raise ValueError("private")
    return data
