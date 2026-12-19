# -*- coding: utf-8 -*-
"""
model_watcher.py — مراقبة موديلات Gemini الجديدة (Google AI Studio فقط) وإشعارات Telegram.

- يفحص قائمة الموديلات الرسمية من:
    GET https://generativelanguage.googleapis.com/v1beta/models?pageSize=200
  باستخدام المفاتيح الشغّالة في key_manager (لا يستهلك أي كوتا توليد).
- أول تشغيل صامت: يحفظ كل الموديلات الحالية كـ status="seen" بدون إرسال أي إشعار.
- بعد كده، كل MODEL_WATCHER_INTERVAL_MIN دقيقة (الافتراضي 30):
  - أي موديل جديد يظهر يُسجّل كـ status="new".
  - يبعت إشعاراً فورياً على تليجرام (اسم الموديل كنص عادي + تفاصيله + رابط رسمي + زر «✅ شوفته»).
  - يعيد التذكير كل ساعة (MODEL_WATCHER_REMIND_SECONDS) لمدة 72 ساعة (MODEL_WATCHER_MAX_HOURS)
    حتى يضغط المالك «✅ شوفته» ثم «نعم، شوفته» (أو يكتب /seen).
- تخزين ذري في DATA_DIR/state/model_watcher.json عبر store.py.
"""

import hashlib
import time
from datetime import datetime

import requests

from config import Config
from key_manager import key_manager
import store

OFFICIAL_MODELS_URL = "https://ai.google.dev/gemini-api/docs/models"
OFFICIAL_CHANGELOG_URL = "https://ai.google.dev/gemini-api/docs/changelog"
API_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"


def _state_path():
    return getattr(Config, "MODEL_WATCHER_STATE_FILE", None) or (
        f"{Config.DATA_DIR}/state/model_watcher.json"
    )


def _short_id(model_id):
    return hashlib.sha1(str(model_id).encode("utf-8")).hexdigest()[:10]


def _default_state():
    return {
        "schema_version": 1,
        "seeded": False,
        "last_check_ts": 0.0,
        "last_error": None,
        "models": {},
    }


def load_state():
    return store.load_json_tolerant(_state_path(), _default_state(), schema_version=1)


def save_state(state):
    store.atomic_write_json(_state_path(), state, schema_version=1, mode=0o600)


def _extract_model_record(raw_m, now, status="seen"):
    name = str(raw_m.get("name") or "").replace("models/", "").strip()
    if not name:
        return None
    desc = str(raw_m.get("description") or "").strip()
    if len(desc) > 260:
        desc = desc[:257].rstrip() + "…"
    return {
        "id": name,
        "short_id": _short_id(name),
        "display_name": str(raw_m.get("displayName") or name).strip(),
        "description": desc,
        "input_limit": raw_m.get("inputTokenLimit"),
        "output_limit": raw_m.get("outputTokenLimit"),
        "thinking": bool(raw_m.get("thinking")),
        "url": OFFICIAL_MODELS_URL,
        "changelog_url": OFFICIAL_CHANGELOG_URL,
        "status": status,
        "first_seen_ts": float(now),
        "last_notified_ts": 0.0,
        "reminders_sent": 0,
        "ack_at": 0.0 if status != "seen" else float(now),
    }


def fetch_gemini_models(keys=None, timeout=(10, 20)):
    """يسحب قائمة موديلات Google AI Studio بمفاتيحنا النشطة (0 كوتا توليد). يرجع (models_list, err)."""
    active = list(keys) if keys is not None else key_manager.get_active_keys()
    if not active:
        return None, "لا توجد مفاتيح Gemini نشطة للفحص"
    last_err = "فشل غير معروف"
    for ke in active[:3]:
        k_str = ke.get("key") if isinstance(ke, dict) else str(ke)
        if not k_str:
            continue
        try:
            r = requests.get(
                API_MODELS_URL,
                headers={"x-goog-api-key": k_str},
                timeout=timeout,
            )
            if r.status_code == 200:
                data = r.json()
                models = data.get("models") if isinstance(data, dict) else None
                if isinstance(models, list):
                    return models, None
                last_err = "صيغة رد غير متوقعة من Google"
            else:
                last_err = f"HTTP {r.status_code}"
        except Exception as e:
            last_err = f"{type(e).__name__}: {str(e)[:100]}"
    return None, last_err


def seen_button_markup(short_id):
    return {
        "inline_keyboard": [
            [{"text": "✅ شوفته", "callback_data": f"mw:a:{short_id}", "style": "primary"}]
        ]
    }


def ask_confirm_markup(short_id):
    return {
        "inline_keyboard": [
            [
                {"text": "نعم، شوفته", "callback_data": f"mw:y:{short_id}", "style": "success"},
                {"text": "لا، لسه", "callback_data": f"mw:n:{short_id}", "style": "danger"},
            ]
        ]
    }


def format_model_alert(rec, is_reminder=False):
    header = "⏰ تذكير بموديل Gemini جديد" if is_reminder else "🆕 موديل Gemini جديد!"
    lines = [
        header,
        f"الاسم: {rec.get('id', '-')}",
    ]
    disp = rec.get("display_name")
    if disp and disp != rec.get("id"):
        lines.append(f"الاسم المعروض: {disp}")
    desc = rec.get("description")
    if desc:
        lines.append(f"الوصف: {desc}")
    in_lim = rec.get("input_limit")
    out_lim = rec.get("output_limit")
    if in_lim or out_lim:
        in_s = f"{int(in_lim):,}" if isinstance(in_lim, (int, float)) else "-"
        out_s = f"{int(out_lim):,}" if isinstance(out_lim, (int, float)) else "-"
        lines.append(f"الحدود: دخول {in_s} · خروج {out_s} توكن")
    lines.append(f"التفكير: {'مدعوم' if rec.get('thinking') else 'غير مدعوم'}")
    lines.append(f"الرابط الرسمي: {rec.get('url') or OFFICIAL_MODELS_URL}")
    lines.append(f"سجل التحديثات: {rec.get('changelog_url') or OFFICIAL_CHANGELOG_URL}")
    fs = rec.get("first_seen_ts")
    if fs:
        lines.append(f"أول ظهور: {datetime.fromtimestamp(float(fs)).strftime('%Y-%m-%d %H:%M')}")
    if is_reminder:
        lines.append(f"رقم التذكير: {int(rec.get('reminders_sent', 0)) + 1}")
    return "\n".join(lines)


def check_once(send_fn=None, now=None, keys=None):
    """
    ينفذ جولة فحص واحدة:
    - أول مرة: يبني خط الأساس (seeded=True) بصمت بدون إرسال أي إشعار.
    - بعد ذلك: يضيف الموديلات الجديدة (new) ويرسل إشعاراً فورياً وتذكيراً كل ساعة لمدة 72 ساعة.
    """
    ts = float(time.time() if now is None else now)
    state = load_state()
    models_map = state.get("models")
    if not isinstance(models_map, dict):
        models_map = {}
        state["models"] = models_map

    raw_models, err = fetch_gemini_models(keys=keys)
    state["last_check_ts"] = ts
    if err:
        state["last_error"] = err
        save_state(state)
        print(f"⚠️ [model_watcher] تعذر فحص Gemini ({err}) — هنحاول في الدورة الجاية.")
        return {"ok": False, "error": err, "seeded": bool(state.get("seeded")), "new": 0, "reminded": 0}

    state["last_error"] = None
    if not state.get("seeded"):
        for raw_m in raw_models:
            rec = _extract_model_record(raw_m, ts, status="seen")
            if rec:
                models_map[rec["id"]] = rec
        state["seeded"] = True
        save_state(state)
        print(f"👀 [model_watcher] أول تشغيل صامت: تم حفظ {len(models_map)} موديل قديم (بدون إزعاج).")
        return {"ok": True, "seeded": True, "count": len(models_map), "new": 0, "reminded": 0}

    new_added = 0
    for raw_m in raw_models:
        rec = _extract_model_record(raw_m, ts, status="new")
        if rec and rec["id"] not in models_map:
            models_map[rec["id"]] = rec
            new_added += 1

    remind_s = float(getattr(Config, "MODEL_WATCHER_REMIND_SECONDS", 3600) or 3600)
    max_s = float(getattr(Config, "MODEL_WATCHER_MAX_HOURS", 72) or 72) * 3600.0
    reminded = 0
    if send_fn is not None:
        for rec in models_map.values():
            if not isinstance(rec, dict) or rec.get("status") != "new":
                continue
            first_seen = float(rec.get("first_seen_ts") or ts)
            if (ts - first_seen) >= max_s:
                rec["status"] = "expired"
                continue
            last_sent = float(rec.get("last_notified_ts") or 0.0)
            is_first = (last_sent <= 0.0)
            if is_first or (ts - last_sent) >= remind_s:
                msg_text = format_model_alert(rec, is_reminder=(not is_first))
                markup = seen_button_markup(rec["short_id"])
                try:
                    ok_send = send_fn(msg_text, markup)
                except Exception as e:
                    print(f"⚠️ [model_watcher] فشل إرسال إشعار {rec.get('id')}: {e}")
                    ok_send = False
                if ok_send is not False:
                    rec["last_notified_ts"] = ts
                    rec["reminders_sent"] = int(rec.get("reminders_sent") or 0) + 1
                    reminded += 1

    save_state(state)
    return {"ok": True, "seeded": False, "new": new_added, "reminded": reminded, "count": len(models_map)}


def mark_seen(target, now=None):
    """يعلّم موديلاً واحداً (بـ short_id أو model_id) بأنه شوهد ويوقف التذكير عليه نهائياً."""
    ts = float(time.time() if now is None else now)
    t = str(target or "").strip()
    if not t:
        return False, None
    state = load_state()
    models_map = state.get("models") or {}
    for mid, rec in models_map.items():
        if not isinstance(rec, dict):
            continue
        if mid == t or rec.get("short_id") == t or mid.lower() == t.lower():
            rec["status"] = "seen"
            rec["ack_at"] = ts
            save_state(state)
            return True, mid
    return False, None


def mark_all_seen(now=None):
    ts = float(time.time() if now is None else now)
    state = load_state()
    models_map = state.get("models") or {}
    n = 0
    for rec in models_map.values():
        if isinstance(rec, dict) and rec.get("status") == "new":
            rec["status"] = "seen"
            rec["ack_at"] = ts
            n += 1
    if n:
        save_state(state)
    return n


def pending_summary_text():
    state = load_state()
    models_map = state.get("models") or {}
    pending = [r for r in models_map.values() if isinstance(r, dict) and r.get("status") == "new"]
    last_ts = float(state.get("last_check_ts") or 0.0)
    last_str = datetime.fromtimestamp(last_ts).strftime("%Y-%m-%d %H:%M") if last_ts else "لم يتم الفحص بعد"
    err = state.get("last_error")
    lines = [
        f"👀 مراقب نماذج Gemini — آخر فحص: {last_str}",
        f"• الإجمالي المحفوظ: {len(models_map)} · الجديدة المعلقة: {len(pending)}",
    ]
    if err:
        lines.append(f"• آخر خطأ: {err}")
    if not pending:
        lines.append("لا توجد موديلات جديدة معلقة حالياً.")
        return "\n".join(lines)
    lines.append("")
    for rec in pending[:10]:
        lines.append(f"• {rec.get('id')} ({rec.get('display_name')}) — {rec.get('url') or OFFICIAL_MODELS_URL}")
    lines.append("لتأكيد المشاهدة للكل: /seen all")
    return "\n".join(lines)
