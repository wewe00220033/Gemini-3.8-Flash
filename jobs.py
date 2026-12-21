# -*- coding: utf-8 -*-
"""
jobs — سجل المهام على القرص `state/jobs.ndjson` (03 §3، 22 U1): سطر لكل حدث، fsync، بلا قاعدة بيانات.

الأحداث: received → downloaded → transcribed → sent | failed | skipped
كل سطر: {"ts", "job_id", "event", ...حقول}. المهمة = آخر حالة لها.

يوفر:
- `record(job_id, event, **fields)`   — كتابة حدث (append + fsync عبر store).
- `load_state()`                      — إعادة بناء {job_id: job} من الملف (الأحدث يغلب).
- `pending_jobs(max_age_h)`           — المهام التي لم تصل إلى sent/failed/skipped → تُستأنف بعد restart (P0).
- `find_recent_result(file_unique_id, hours)` — idempotency: نفس الملف خلال 24ساعة → النص المحفوظ.
- `compact_if_needed()`               — يضغط الملف لآخر N مهمة كي لا ينمو بلا حد.

لا يستورد سوى Config وstore (قابل للاختبار بمسار مؤقت).
"""
import json
import os
import threading
import time

from config import Config
import store

TERMINAL = ("sent", "failed", "skipped")
_HEAVY_FIELDS = ("text", "polished_text")
_lock = threading.RLock()
_seq = 0   # ترتيب الكتابة داخل العملية — ts قد يتساوى بين سطرين متتاليين
_state_cache = {"sig": None, "jobs": None, "order": 0}


def _invalidate_cache():
    _state_cache["sig"] = None
    _state_cache["jobs"] = None
    _state_cache["order"] = 0


def _file_sig(path):
    try:
        st = os.stat(path)
        return (os.path.abspath(path), int(getattr(st, "st_ino", 0) or 0), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _apply_row_to_jobs(jobs, row, order, offset=None, strip_heavy=True):
    jid = row.get("job_id")
    ev = row.get("event")
    if not jid or not ev:
        return order
    j = jobs.get(jid)
    if j is None:
        j = {"job_id": jid, "events": [], "first_ts": row.get("ts"), "order": order}
        jobs[jid] = j
        order += 1
    was_terminal = j.get("state") in TERMINAL
    j["events"].append(ev)
    if was_terminal and ev not in TERMINAL:
        return order
    for k, v in row.items():
        if k in ("event", "ts", "job_id", "seq"):
            continue
        if strip_heavy and k in _HEAVY_FIELDS:
            if v:
                j[f"_has_{k}"] = True
                if offset is not None:
                    j[f"_off_{k}"] = offset
            continue
        j[k] = v
    j["state"] = ev
    j["last_ts"] = row.get("ts")
    return order


def _iter_json_lines_with_offset(path, on_bad_line=None):
    """قراءة streaming لملف ndjson سطر بسطر مع إزاحة البايت (O(1) RAM)."""
    if not os.path.exists(path):
        return
    with open(path, "rb") as f:
        lineno = 0
        while True:
            off = f.tell()
            raw = f.readline()
            if not raw:
                break
            lineno += 1
            s = raw.decode("utf-8", errors="replace").strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception as e:
                if on_bad_line:
                    try:
                        on_bad_line(lineno, s, e)
                    except Exception:
                        pass
                continue
            if isinstance(obj, dict):
                yield off, obj


def _read_job_heavy_fields(path, jid, offset_hint=None):
    """يقرأ حقول text/polished_text لمهمة واحدة فقط بدون تحميل ملف jobs.ndjson كاملاً."""
    out = {}
    if not os.path.exists(path):
        return out
    jid_b = jid.encode("utf-8")
    try:
        with open(path, "rb") as f:
            if offset_hint is not None and offset_hint >= 0:
                f.seek(offset_hint)
                for raw in f:
                    if jid_b not in raw:
                        continue
                    try:
                        row = json.loads(raw.decode("utf-8", errors="replace"))
                    except Exception:
                        continue
                    if isinstance(row, dict) and row.get("job_id") == jid:
                        for hk in _HEAVY_FIELDS:
                            if row.get(hk):
                                out[hk] = row[hk]
            if not out.get("text"):
                f.seek(0)
                for raw in f:
                    if jid_b not in raw:
                        continue
                    try:
                        row = json.loads(raw.decode("utf-8", errors="replace"))
                    except Exception:
                        continue
                    if isinstance(row, dict) and row.get("job_id") == jid:
                        for hk in _HEAVY_FIELDS:
                            if row.get(hk):
                                out[hk] = row[hk]
    except OSError:
        pass
    return out


def _path():
    return Config.JOBS_FILE


def _ensure_dir():
    d = os.path.dirname(_path())
    if d:
        os.makedirs(d, exist_ok=True)


def record(job_id, event, **fields):
    """يكتب حدثاً (fsync) ويحدّث الكاش الخفيف تزايدياً تحت RLock. لا يرفع استثناء للمنادي."""
    global _seq
    row = {"ts": round(time.time(), 3), "job_id": job_id, "event": event}
    row.update({k: v for k, v in fields.items() if v is not None})
    path = _path()
    try:
        with _lock:
            _seq += 1
            row["seq"] = _seq
            _ensure_dir()
            sig_before = _file_sig(path)
            off = sig_before[3] if sig_before is not None else 0
            # ضمان سطر جديد قبل الإلحاق بعد أي قتل مفاجئ (torn line guard)
            if sig_before is not None and sig_before[3] > 0:
                try:
                    with open(path, "rb") as _rf:
                        _rf.seek(-1, os.SEEK_END)
                        if _rf.read(1) != b"\n":
                            store.append_line(path, "", fsync=False)
                            off += 1
                except OSError:
                    pass
            store.append_json_line(path, row)
            sig_after = _file_sig(path)
            if (
                sig_before is not None
                and sig_after is not None
                and _state_cache.get("sig") == sig_before
                and _state_cache.get("jobs") is not None
            ):
                _state_cache["order"] = _apply_row_to_jobs(
                    _state_cache["jobs"], row, _state_cache.get("order", 0), offset=off, strip_heavy=True
                )
                _state_cache["sig"] = sig_after
            else:
                _invalidate_cache()
        return True
    except Exception as e:
        print(f"⚠️ jobs: تعذر تسجيل {event} لـ {job_id}: {type(e).__name__}: {e}")
        return False


def _load_state_internal(strip_heavy=True):
    path = _path()
    with _lock:
        if not os.path.exists(path):
            _invalidate_cache()
            return {}
        sig = _file_sig(path)
        if strip_heavy and sig and _state_cache.get("sig") == sig and _state_cache.get("jobs") is not None:
            return {k: dict(v, events=list(v["events"])) for k, v in _state_cache["jobs"].items()}
        bad = []
        jobs = {}
        order = 0
        for off, row in _iter_json_lines_with_offset(path, on_bad_line=lambda ln, text, err: bad.append(ln)):
            order = _apply_row_to_jobs(jobs, row, order, offset=off, strip_heavy=strip_heavy)
        if bad:
            print(f"⚠️ jobs: {len(bad)} سطر تالف في jobs.ndjson تم تجاهله")
        if strip_heavy and sig:
            sig2 = _file_sig(path)
            if sig2 == sig:
                _state_cache["sig"] = sig
                _state_cache["jobs"] = jobs
                _state_cache["order"] = order
        return {k: dict(v, events=list(v["events"])) for k, v in jobs.items()}


def load_state_meta():
    """{job_id: {..آخر الحقول الخفيفة بدون text/polished_text..}} — كاش RAM خفيف ومحدّث تزايدياً."""
    return _load_state_internal(strip_heavy=True)


def load_state():
    """{job_id: {..آخر الحقول المتراكمة شاملة النصوص..}} — يقرأ بـ streaming دون تخزين النصوص في الكاش الدائم."""
    return _load_state_internal(strip_heavy=False)


def events_of(job_id):
    """كل صفوف مهمة واحدة بترتيبها (streaming بلا تحميل الملف كاملاً). [] لو غير موجودة."""
    jid = str(job_id or "").strip()
    if not jid:
        return []
    path = _path()
    with _lock:
        exact = []
        prefix_rows = []
        for _off, r in _iter_json_lines_with_offset(path):
            r_jid = str(r.get("job_id") or "")
            if r_jid == jid:
                exact.append(r)
            elif len(jid) >= 6 and r_jid.startswith(jid):
                prefix_rows.append(r)
    if exact or len(jid) < 6:
        return exact
    ids = {str(r.get("job_id") or "") for r in prefix_rows}
    if len(ids) != 1:
        return []
    only = ids.pop()
    return [r for r in prefix_rows if str(r.get("job_id") or "") == only]


def find_by_message(chat_id, message_id):
    """معرّف المهمة لفويس بعينه (streaming بلا تحميل الملف كاملاً). None لو لا شيء."""
    target_chat = str(chat_id)
    found = None
    with _lock:
        for _off, r in _iter_json_lines_with_offset(_path()):
            if str(r.get("chat_id")) == target_chat and r.get("message_id") == message_id and r.get("job_id"):
                found = r["job_id"]
    return found


def pending_jobs(max_age_h=None, now=None):
    """المهام غير المكتملة (received/downloaded/transcribed) الأحدث من max_age_h، بترتيب الاستلام."""
    max_age_h = Config.JOBS_RESUME_MAX_AGE_H if max_age_h is None else max_age_h
    now = now or time.time()
    out = []
    for j in load_state_meta().values():
        if j.get("state") in TERMINAL:
            continue
        if j.get("first_ts") is None or now - j["first_ts"] > max_age_h * 3600:
            continue
        if not j.get("file_id"):
            continue
        out.append(j)
    out.sort(key=lambda j: j.get("order", 0))      # ترتيب أول ظهور في الملف = ترتيب الاستلام
    return out


def find_recent_result(file_unique_id, hours=None, now=None):
    """نص محفوظ لنفس file_unique_id خلال hours (idempotency) أو None — يقرأ النص لمهمة واحدة فقط."""
    if not file_unique_id:
        return None
    hours = Config.JOBS_DEDUP_HOURS if hours is None else hours
    now = now or time.time()
    best = None
    for j in load_state_meta().values():
        if j.get("file_unique_id") != file_unique_id or j.get("state") != "sent" or not j.get("_has_text"):
            continue
        if now - (j.get("last_ts") or 0) > hours * 3600:
            continue
        if best is None or (j.get("last_ts") or 0) > (best.get("last_ts") or 0):
            best = j
    if best is None:
        return None
    with _lock:
        heavy = _read_job_heavy_fields(_path(), best["job_id"], offset_hint=best.get("_off_text"))
    if not heavy.get("text"):
        return None
    res = {k: v for k, v in best.items() if not k.startswith("_")}
    res.update(heavy)
    return res


def count_by_state():
    c = {}
    for j in load_state_meta().values():
        c[j.get("state")] = c.get(j.get("state"), 0) + 1
    return c


def compact_if_needed(keep=None):
    """لو عدد المهام > 2×keep: يعيد كتابة الملف بآخر keep مهمة (كل أحداثها مضغوطة في سطر حالة واحد)."""
    keep = Config.JOBS_COMPACT_KEEP if keep is None else keep
    with _lock:
        jobs = _load_state_internal(strip_heavy=False)
        if len(jobs) <= 2 * keep:
            return False
        recent = sorted(jobs.values(), key=lambda j: j.get("order", 0))[-keep:]
        lines = []
        for j in recent:
            row = {k: v for k, v in j.items() if k not in ("events", "state", "first_ts", "last_ts", "order") and not k.startswith("_")}
            row.update({"ts": j.get("last_ts"), "event": j.get("state"), "compacted": True})
            lines.append(json.dumps(row, ensure_ascii=False))
        store.atomic_write_text(_path(), "\n".join(lines) + "\n")
        _invalidate_cache()
        return True
