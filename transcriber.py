# -*- coding: utf-8 -*-
"""
محرك التفريغ الصوتي المتعدد الوسائط (Core Multimodal Transcription Engine)

الترتيب (من Config.MODELS): 3.6 Flash (أساسي) ➔ 3.5 Transcribe (احتياطي). 3.8 معطّل. Lite ممنوع نهائياً.

بعد حادثة 01 (تأخير 127 ث): كل محاولة تُصنَّف أولاً — هل المشكلة في المفتاح، أم في الموديل،
أم في الطلب نفسه، أم في الشبكة؟ — وبناءً على التصنيف نقرر: مفتاح تاني، أم موديل تاني فوراً،
أم نوقف. موديل واقع (5xx/Timeout) يُقفل مؤقتاً على كل المفاتيح (ModelCircuit) فلا يضيّع وقت
الطلبات التالية.

Failover v2 (مرحلة 2 — مواصفة 04 §2):
- 503 على (موديل، مفتاح): قبل قفل الموديل نقفز لمفتاح من **مشروع مختلف** (project_group) حتى
  MODEL_503_KEY_HOPS قفزة — الحمل قد يكون على المشروع لا الموديل. لو الكل 503 → قفل متدرج.
- قفل متدرج لـ 5xx: 20 → 45 → 90 → 180 ثانية حسب الضربات المتتالية؛ النجاح يصفّر العداد.
- انتظار ذكي بدل backoff الأعمى: ننتظر حتى أقرب فتح قاطع فقط لو يسمح به RETRY_BUDGET_SECONDS،
  وإلا نرفع DeferredError فيؤجل الطابور المهمة ويعيدها تلقائياً — بلا /reset يدوي.
"""

import os
import re
import sys
import random
import threading
import time
import base64
import requests
import logging
from config import Config
from key_manager import key_manager
from model_state import model_circuit
import netsession

logger = logging.getLogger("transcriber")


# ======================================================================
# نتائج المحاولة (Outcome)
# ======================================================================
SUCCESS = "SUCCESS"
KEY_EXHAUSTED_DAILY = "KEY_EXHAUSTED_DAILY"   # 429 كوتا يومية → مفتاح تاني
KEY_RATE_LIMITED = "KEY_RATE_LIMITED"         # 429 بالدقيقة → مفتاح تاني
KEY_INVALID = "KEY_INVALID"                   # 400 API key / 401 / 403 → مفتاح تاني
MODEL_DOWN = "MODEL_DOWN"                     # 5xx → موديل تاني فوراً + قفل الموديل
MODEL_SLOW = "MODEL_SLOW"                     # ReadTimeout → موديل تاني فوراً + قفل الموديل
MODEL_NOT_FOUND = "MODEL_NOT_FOUND"           # 404 → موديل تاني + قفل طويل
BAD_REQUEST = "BAD_REQUEST"                   # 400 آخر → موديل تاني (مفاتيح تانية بلا فايدة)
BLOCKED = "BLOCKED"                           # 200 بدون نص (حجب/رفض) → موديل تاني
NETWORK = "NETWORK"                           # شبكة السيرفر → لا تلمس أي حالة

KEY_OUTCOMES = {KEY_EXHAUSTED_DAILY, KEY_RATE_LIMITED, KEY_INVALID}
MODEL_OUTCOMES = {MODEL_DOWN, MODEL_SLOW, MODEL_NOT_FOUND}
TRANSIENT_OUTCOMES = {MODEL_DOWN, MODEL_SLOW}   # تستحق جولة تانية بعد انتظار قصير

# 429 يومي: GenerateRequestsPerDay / generate_requests_per_day / "per day" / daily / quota_exceeded
_DAILY_RE = re.compile(r"per[\s_]*day|daily|quota_exceeded", re.IGNORECASE)
_KEY_HINTS = ("api key", "api_key", "apikey", "key not valid", "leaked", "permission_denied", "unauthenticated")

_NETWORK_MSG = "🌐 السيرفر مش قادر يوصل لـ Google (مشكلة شبكة من جهة الاستضافة). جرّب بعد دقيقة."


def _is_token_limit_error(detail):
    msg = str(detail or "").lower()
    return "token count exceeds" in msg or "tokens allowed" in msg or "too many tokens" in msg


class Attempt:
    """نتيجة محاولة واحدة (موديل × مفتاح)."""
    __slots__ = ("outcome", "text", "detail", "retry_after", "elapsed", "status")

    def __init__(self, outcome, text="", detail="", retry_after=None, elapsed=0.0, status=None):
        self.outcome = outcome
        self.text = text
        self.detail = detail
        self.retry_after = retry_after
        self.elapsed = elapsed
        self.status = status


# ======================================================================
# الواجهة العامة
# ======================================================================
_UNSET = object()


def _model_uses_ctx(model):
    return (
        (getattr(Config, "MODEL_TRANSPORT", {}) or {}).get(model, "generateContent") != "transcribe_config"
        or bool(getattr(Config, "TRANSCRIBE_1_SEND_PROMPT", False))
    )


def transcribe_audio_bytes(audio_bytes, mime_type="audio/mp4", duration_sec=None, session_id=_UNSET):
    """
    تفريغ بايتات الصوت عبر أفضل الموديلات المتاحة مع Failover سريع.
    يرجع (text, model, key_name). يرفع RuntimeError برسالة واضحة عند الفشل.
    للمعلومات الإضافية (الزمن، الموديلات المتخطاة) استخدم transcribe_audio_bytes_ex.
    """
    text, model, key_name, _info = transcribe_audio_bytes_ex(
        audio_bytes, mime_type, duration_sec=duration_sec, session_id=session_id
    )
    return text, model, key_name


def transcribe_audio_bytes_ex(audio_bytes, mime_type="audio/mp4", duration_sec=None, session_id=_UNSET):
    """نفس transcribe_audio_bytes + قاموس info: {elapsed, skipped:[...], attempts:n, hedge?}."""
    try:
        return _transcribe_ex_impl(audio_bytes, mime_type, duration_sec=duration_sec, session_id=session_id)
    except _HedgeWin as hw:
        key_manager.record_success(hw.key_str, model=hw.model)
        model_circuit.mark_success(hw.model)
        if hw.primary_model == "gemini-4-hydrogen":
            record_hydrogen_slowdown()          # الفويس الجاي يبدأ بمستوى تفكير أخف
        hw.info["elapsed"] = round(time.time() - hw.started, 1)
        hw.info["thinking_level"] = None
        hw.info["hedge"] = "won"
        _session_record_success(used_context=hw.used_ctx) if hw.session_id is _UNSET else _session_record_success(used_context=hw.used_ctx, session_id=hw.session_id)
        print(f"🏁 [hedge] {_short(hw.model)} سبق [{_short(hw.primary_model or '?')}] — {hw.info['elapsed']} ث إجمالي")
        return hw.att.text, hw.model, hw.key_name, hw.info


def _transcribe_ex_impl(audio_bytes, mime_type="audio/mp4", duration_sec=None, session_id=_UNSET):
    """التنفيذ الداخلي لـ transcribe_audio_bytes_ex مع السباق الاحتياطي."""
    if not audio_bytes:
        raise ValueError("بيانات الصوت فارغة!")
    if not key_manager.data.get("keys"):
        raise RuntimeError("لا توجد أي مفاتيح API مسجلة في المنظومة! أرسل مفتاح Gemini في الشات أو اضبط GEMINI_API_KEYS.")

    started = time.time()
    b64_data = base64.b64encode(audio_bytes).decode("utf-8")

    info = {"skipped": [], "attempts": 0, "elapsed": 0.0, "hops": 0, "waited": 0, "rounds": 0,
            "context": "off", "strikes": 0, "thinking_level": None}
    last = None              # آخر Attempt
    # المرحلة 4 (10 §2-3): L1 من الجلسة النشطة داخل طبقة A؛ الضربات بسبب السياق فقط (BLOCKED/400/فارغ/صدى)
    ctx = {"text": (_session_context_text() if session_id is _UNSET else _session_context_text(session_id)), "strikes": 0}
    info["context"] = "full" if ctx["text"] else (_session_context_mode() if session_id is _UNSET else _session_context_mode(session_id))
    strikes_limit = int(getattr(Config, "CONTEXT_STRIKES_TO_SIMPLE", 2))
    reasons = {}             # model -> سبب الفشل الأخير (للرسالة النهائية)
    network_retries = 0
    budget = max(0, float(getattr(Config, "RETRY_BUDGET_SECONDS", 45)))
    max_hops = max(0, int(getattr(Config, "MODEL_503_KEY_HOPS", 2)))
    ladder = getattr(Config, "MODEL_PAUSE_LADDER_5XX", None) or (Config.MODEL_PAUSE_ON_5XX,)
    models_snapshot = tuple(Config.MODELS)

    hedge_model = str(getattr(Config, "HEDGE_MODEL", "gemini-transcribe-1") or "")
    hs = {"call": None, "key": None, "at": None, "tried": False, "logged": False,
          "primary": None, "failed_keys": set(), "busy_groups": set()}
    use_tiered = _tiered_race_enabled()
    if (not use_tiered) and hedge_enabled() and hedge_model in models_snapshot and models_snapshot and models_snapshot[0] != hedge_model:
        hs["at"] = started + hedge_delay_sec(len(audio_bytes), duration_sec)
    wake = threading.Event()
    job_id = getattr(_current_job, "job_id", None)
    hedge_timeout = (Config.GEMINI_CONNECT_TIMEOUT, dynamic_read_timeout(len(audio_bytes), duration_sec=duration_sec))

    def _hedge_start():
        hs["tried"] = True
        if model_circuit.remaining(hedge_model):
            return
        max_dur = effective_max_audio_duration_sec(hedge_model)
        if duration_sec and max_dur and duration_sec > max_dur:
            return
        keys_h = key_manager.get_active_keys(model=hedge_model)
        if not keys_h:
            return
        busy_groups = hs.get("busy_groups") or set()
        failed_h = hs["failed_keys"]
        chosen_h = None
        if busy_groups:
            chosen_h = next(
                (k for k in keys_h if k.get("key") not in failed_h and _group_of(k) not in busy_groups),
                None,
            )
        if chosen_h is None:
            chosen_h = next((k for k in keys_h if k.get("key") not in failed_h), keys_h[0])
        k_str, k_name = chosen_h.get("key"), chosen_h.get("name", "Project")
        p_h = _build_payload(
            b64_data, mime_type, hedge_model,
            context_text=ctx["text"] if _model_uses_ctx(hedge_model) else "",
        )
        hs["key"] = (k_str, k_name)
        info["hedge"] = "fired"
        print(f"🏁 [hedge] الأساسي متأخر {int(time.time() - started)} ث — سباق موازٍ على [{_short(hedge_model)}] [{k_name}]")
        hs["call"] = _BgCall(lambda: _attempt(hedge_model, k_str, p_h, hedge_timeout), wake, job_id)

    def _apply_hedge_failure(att_h, k_str):
        out = att_h.outcome
        if out == KEY_EXHAUSTED_DAILY:
            key_manager.mark_key_exhausted(k_str, model=hedge_model, daily=True)
            hs["failed_keys"].add(k_str)
        elif out == KEY_RATE_LIMITED:
            key_manager.mark_key_exhausted(k_str, model=hedge_model, retry_after=att_h.retry_after)
            hs["failed_keys"].add(k_str)
        elif out == KEY_INVALID:
            key_manager.mark_key_invalid(k_str, reason=att_h.detail)
            hs["failed_keys"].add(k_str)
        elif out == MODEL_SLOW:
            if hedge_model == "gemini-4-hydrogen":
                record_hydrogen_slowdown()
            model_circuit.pause(hedge_model, Config.MODEL_PAUSE_ON_TIMEOUT, "timeout")
        elif out == MODEL_NOT_FOUND:
            model_circuit.pause(hedge_model, Config.MODEL_PAUSE_ON_404, "404")
        elif out == MODEL_DOWN:
            hs["failed_keys"].add(k_str)
            fast_503 = float(att_h.elapsed or 0.0) <= float(getattr(Config, "MODEL_503_FAST_HOP_SEC", 3.0))
            if not fast_503:
                model_circuit.strike_5xx(hedge_model, ladder, str(att_h.status or "5xx"))
                if hedge_model == "gemini-4-hydrogen":
                    record_hydrogen_slowdown()

    def _hedge_check():
        c = hs["call"]
        if c is None or hs["logged"] or not c.done.is_set():
            return
        hs["logged"] = True
        att_h = c.result
        k_str, k_name = hs["key"]
        info["attempts"] += 1
        model_circuit.record_attempt(hedge_model, k_name, att_h.outcome, att_h.elapsed)
        _log_attempt(hedge_model, k_name, att_h, thinking_level="HEDGE")
        h_uses_ctx = bool(ctx["text"]) and _model_uses_ctx(hedge_model)
        if att_h.outcome == SUCCESS and (att_h.text or "").strip():
            if h_uses_ctx and _is_echo(att_h.text, ctx["text"]):
                _context_strike("echo")
            else:
                raise _HedgeWin(att_h, hedge_model, k_str, k_name, info, started, h_uses_ctx, hs["primary"], session_id=session_id)
        else:
            _apply_hedge_failure(att_h, k_str)
        info["hedge"] = "lost"

    def _call(model, key_str, payload, req_timeout):
        """_attempt مع السباق الاحتياطي: الأساسي في الخلفية، ولو اتأخر يبدأ HEDGE_MODEL موازياً — والأولوية للأساسي عند التعادل."""
        _hedge_check()
        if hs["at"] is None:
            return _attempt(model, key_str, payload, req_timeout)
        if model == hedge_model:
            c = hs["call"]
            if c is not None and not c.done.is_set():
                c.done.wait(timeout=float(hedge_timeout[0]) + float(hedge_timeout[1]) + 5)
            _hedge_check()
            return _attempt(model, key_str, payload, req_timeout)
        hs["primary"] = model
        primary = _BgCall(lambda: _attempt(model, key_str, payload, req_timeout), wake, job_id)
        while True:
            if primary.done.is_set():
                pr = primary.result
                if pr.outcome == SUCCESS and not (_model_uses_ctx(model) and ctx["text"] and _is_echo(pr.text, ctx["text"])):
                    return pr
                _hedge_check()
                return pr
            _hedge_check()
            now = time.time()
            if not hs["tried"] and now >= hs["at"]:
                _hedge_start()
                continue
            w = 0.25 if hs["tried"] else max(0.05, min(0.25, hs["at"] - now))
            wake.wait(w)
            wake.clear()

    def _hedge_final_wait():
        c = hs["call"]
        if c is not None and not c.done.is_set():
            c.done.wait(timeout=float(hedge_timeout[0]) + float(hedge_timeout[1]) + 5)
        _hedge_check()

    def _done(att, model, key_str, key_name, thinking_level=None):
        key_manager.record_success(key_str, model=model)
        model_circuit.mark_success(model)          # يصفّر عداد ضربات 5xx للموديل
        if model == "gemini-4-hydrogen" and att.elapsed < 15.0:
            clear_hydrogen_slowdown(min_since=started)
        info["elapsed"] = round(time.time() - started, 1)
        info["thinking_level"] = thinking_level
        _s_used = bool(ctx["text"]) and _model_uses_ctx(model)
        _session_record_success(used_context=_s_used) if session_id is _UNSET else _session_record_success(used_context=_s_used, session_id=session_id)
        return att.text, model, key_name, info

    def _try(model, key_str, key_name, payload, req_timeout, thinking_level=None):
        att = _call(model, key_str, payload, req_timeout)
        info["attempts"] += 1
        model_circuit.record_attempt(model, key_name, att.outcome, att.elapsed)
        _log_attempt(model, key_name, att, thinking_level=thinking_level)
        return att

    def _context_strike(reason):
        """ضربة سياق (10 §3). عند بلوغ الحد → المحاولات التالية بسيطة (بلا L1؛ L0 يبقى)."""
        ctx["strikes"] += 1
        info["strikes"] = ctx["strikes"]
        _session_record_strike(reason) if session_id is _UNSET else _session_record_strike(reason, session_id=session_id)
        if ctx["strikes"] >= strikes_limit:
            ctx["text"] = ""
            info["context"] = "simple"
            print(f"⚙️ ضربتا سياق ({reason}) — الوضع البسيط: إعادة بلا سياق الجلسة")

    def _context_retry(model, key_str, key_name, att, req_timeout, thinking_level=None):
        """
        10 §3: فشل قد يسببه السياق (BLOCKED/BAD_REQUEST/صدى) بينما L1 محقون →
        ضربة، ثم إعادة فورية بنفس المفتاح (بالسياق لو ضربة واحدة، بسيطة لو بلغنا الحد).
        يرجع Attempt الأخير (قد يكون SUCCESS غير صدى → ينجح المنادي).
        """
        while ctx["text"] or att.outcome == SUCCESS:
            is_echo = att.outcome == SUCCESS and ctx["text"] and _is_echo(att.text, ctx["text"])
            if att.outcome == SUCCESS and not is_echo:
                return att
            if not ctx["text"]:
                return att
            if att.outcome not in (SUCCESS, BAD_REQUEST, BLOCKED):
                return att                                   # 503/429/… ليست ضربات
            if att.outcome == BAD_REQUEST and _is_token_limit_error(att.detail):
                return att                                   # عيب سعة في الموديل وليس سياق جلسة نصي
            _context_strike("echo" if is_echo else att.outcome)
            att = _try(
                model, key_str, key_name,
                _build_payload(b64_data, mime_type, model, context_text=ctx["text"], thinking_level=thinking_level),
                req_timeout, thinking_level=thinking_level,
            )
            last_holder[0] = att
            if att.outcome == SUCCESS and not (ctx["text"] and _is_echo(att.text, ctx["text"])):
                return att
            if not ctx["text"]:
                return att                                   # المحاولة البسيطة هي الأخيرة
        return att

    last_holder = [None]

    rounds = 1 + max(0, int(Config.TRANSIENT_RETRY_ROUNDS))   # سقف أمان؛ الميزانية الزمنية هي الحاكم الفعلي
    for rnd in range(rounds):
        saw_transient = False
        info["rounds"] = rnd + 1
        tiered_tried_models = set()

        # ---- السباق المتوازي ذو الأولويات (Helium/Hydrogen/3.6 MEDIUM+LOW + transcribe-1 معاً، و3.5 أخيراً فقط) ----
        if use_tiered and rnd == 0:
            tiered_specs = _eligible_tiered_lanes(models_snapshot, duration_sec, model_circuit)
            if tiered_specs:
                t_status, t_payload = _run_tiered_race(
                    tiered_specs, b64_data, mime_type, audio_bytes, duration_sec,
                    ctx, info, started, ladder, reasons, wake, job_id,
                    _done, _context_retry, last_holder,
                )
                if t_status == "WIN":
                    return t_payload
                t_models, t_transient, t_last = t_payload
                tiered_tried_models.update(t_models)
                saw_transient = saw_transient or t_transient
                if t_last is not None:
                    last = t_last

        for model in models_snapshot:
            if model in tiered_tried_models:
                continue
            left = model_circuit.remaining(model)
            if left:
                reason = model_circuit.reason(model) or "مقفول"
                info["skipped"].append(f"{_short(model)}: {reason} (يفتح بعد {_fmt_wait(left)})")
                reasons[model] = f"مزدحم ({reason}) — يفتح بعد {_fmt_wait(left)}"
                continue

            max_dur = effective_max_audio_duration_sec(model)
            if duration_sec and max_dur and duration_sec > max_dur:
                info["skipped"].append(f"{_short(model)}: مدة الصوت ({int(duration_sec)}ث) تتجاوز سقف الموديل ({max_dur}ث)")
                reasons[model] = f"مدة الصوت تتجاوز سقف الموديل ({max_dur // 60} دقيقة)"
                continue

            model_thinking = (
                select_hydrogen_thinking(
                    len(audio_bytes),
                    duration_sec=duration_sec,
                    has_context=bool(ctx["text"]),
                    retry_round=rnd,
                )
                if model in ("gemini-4-hydrogen", "gemini-helium")
                else (getattr(Config, "MODEL_THINKING_LEVEL", {}) or {}).get(model)
            )
            if model_thinking:
                model_thinking = str(model_thinking).upper()
            req_timeout = (
                Config.GEMINI_CONNECT_TIMEOUT,
                dynamic_read_timeout(len(audio_bytes), duration_sec=duration_sec, thinking_level=model_thinking),
            )
            payload = _build_payload(
                b64_data, mime_type, model,
                context_text=ctx["text"],
                thinking_level=model_thinking,
            )
            keys = key_manager.get_active_keys(model=model)
            if not keys:
                reasons.setdefault(model, "كل المفاتيح مقفولة/نفدت كوتاها لهذا الموديل")

            down_groups = set()      # مجموعات مشاريع رجّعت 503 على هذا الموديل في هذه الجولة
            hops_used = 0
            parallel_n = _transcribe_parallel_count()
            parallel_mode = getattr(Config, "TRANSCRIBE_PARALLEL_MODE", "random")
            eligible = [
                k for k in keys
                if not (model == hedge_model and k.get("key") in hs["failed_keys"])
            ]

            def _apply_key_outcome(k_str, att_k):
                if att_k.outcome == KEY_EXHAUSTED_DAILY:
                    key_manager.mark_key_exhausted(k_str, model=model, daily=True)
                    reasons[model] = "الكوتا اليومية خلصت"
                    return True
                if att_k.outcome == KEY_RATE_LIMITED:
                    key_manager.mark_key_exhausted(k_str, model=model, retry_after=att_k.retry_after)
                    reasons[model] = "تهدئة 429"
                    return True
                if att_k.outcome == KEY_INVALID:
                    key_manager.mark_key_invalid(k_str, reason=att_k.detail)
                    reasons[model] = "مفتاح مرفوض من Google"
                    return True
                return False

            def _classify_non_key(att_m, key_name_m, group_m, fast_503_override=None):
                nonlocal hops_used, saw_transient
                if att_m.outcome == MODEL_SLOW:
                    if model == "gemini-4-hydrogen":
                        record_hydrogen_slowdown()
                    model_circuit.pause(model, Config.MODEL_PAUSE_ON_TIMEOUT, "timeout")
                    reasons[model] = f"بطيء (Timeout بعد {int(att_m.elapsed)} ث)"
                    saw_transient = True
                    return False
                if att_m.outcome == MODEL_DOWN:
                    saw_transient = True
                    down_groups.add(group_m)
                    has_alt = any(_group_of(k) not in down_groups for k in eligible)
                    fast_503 = (
                        float(att_m.elapsed or 0.0) <= float(getattr(Config, "MODEL_503_FAST_HOP_SEC", 3.0))
                        if fast_503_override is None
                        else bool(fast_503_override)
                    )
                    if hops_used < max_hops and has_alt and fast_503:
                        hops_used += 1
                        info["hops"] += 1
                        reasons[model] = f"Google مزدحمة ({att_m.status}) — جرّبنا مشروعاً آخر"
                        print(f"↪️ [{_short(model)}] 503 على [{key_name_m}] — قفزة {hops_used}/{max_hops} لمفتاح من مشروع آخر")
                        return True
                    if has_alt and not fast_503:
                        print(f"⏭️ [{_short(model)}] 503 بطيء ({att_m.elapsed:.1f} ث) — ضغط على الموديل نفسه، بلا قفز مفاتيح")
                    if model == "gemini-4-hydrogen" and not fast_503:
                        record_hydrogen_slowdown()
                    locked = model_circuit.strike_5xx(model, ladder, str(att_m.status or "5xx"))
                    reasons[model] = f"Google مزدحمة ({att_m.status}) — مقفول {_fmt_wait(locked)}"
                    return False
                if att_m.outcome == MODEL_NOT_FOUND:
                    model_circuit.pause(model, Config.MODEL_PAUSE_ON_404, "404")
                    reasons[model] = "غير متاح لهذا المشروع (404)"
                elif att_m.outcome == BAD_REQUEST:
                    reasons[model] = f"رفض الطلب (400): {att_m.detail[:80]}"
                elif att_m.outcome == BLOCKED:
                    reasons[model] = f"رجّع رداً فارغاً/محجوباً ({att_m.detail[:60]})"
                return False

            def _network_retry_one(k_str, k_name):
                nonlocal network_retries, last
                if network_retries > 0:
                    raise RuntimeError(_NETWORK_MSG)
                network_retries += 1
                time.sleep(1)
                att_r = _call(model, k_str, payload, req_timeout)
                info["attempts"] += 1
                model_circuit.record_attempt(model, k_name, att_r.outcome, att_r.elapsed)
                _log_attempt(model, k_name, att_r, thinking_level=model_thinking)
                last = att_r
                if att_r.outcome == NETWORK:
                    raise RuntimeError(_NETWORK_MSG)
                return att_r

            while eligible:
                available = [k for k in eligible if not (down_groups and _group_of(k) in down_groups)]
                if not available:
                    break

                # ---- المسار الموازي: سباق N مفاتيح من مشاريع مختلفة (أول SUCCESS يكسب فوراً) ----
                if parallel_n >= 2 and len(available) >= 2:
                    wave = select_parallel_keys(available, min(parallel_n, len(available)), mode=parallel_mode)
                    wave_ids = {id(ke) for ke in wave}
                    eligible = [k for k in eligible if id(k) not in wave_ids]
                    wave_names = ", ".join(ke.get("name", "Project") for ke in wave)
                    print(f"🏎️ [{_short(model)}] سباق {len(wave)} مفاتيح بالتوازي ({wave_names})")

                    hs["primary"] = model
                    hs["busy_groups"] = {_group_of(ke) for ke in wave}
                    uses_ctx = bool(ctx["text"]) and _model_uses_ctx(model)

                    race_lock = threading.Lock()
                    wave_state = {"winner": None, "done_count": 0, "results": [], "closed": False}

                    def _wave_worker(k_entry):
                        set_current_job(job_id)
                        k_s = k_entry.get("key")
                        k_nm = k_entry.get("name", "Project")
                        try:
                            att_w = _attempt(model, k_s, payload, req_timeout)
                        except Exception as e:
                            att_w = Attempt(NETWORK, detail=f"bg: {e}"[:100])
                        with race_lock:
                            if wave_state["closed"]:
                                return
                            wave_state["done_count"] += 1
                            is_clean_ok = (
                                att_w.outcome == SUCCESS
                                and bool((att_w.text or "").strip())
                                and not (uses_ctx and _is_echo(att_w.text, ctx["text"]))
                            )
                            item = (k_entry, k_s, k_nm, att_w)
                            wave_state["results"].append(item)
                            if is_clean_ok and wave_state["winner"] is None:
                                wave_state["winner"] = item
                        wake.set()

                    for ke in wave:
                        threading.Thread(target=_wave_worker, args=(ke,), daemon=True, name="tx-race").start()

                    collected = []
                    win = None
                    try:
                        while True:
                            wake.clear()
                            _hedge_check()
                            with race_lock:
                                win = wave_state["winner"]
                                all_done = wave_state["done_count"] >= len(wave)
                                if win is not None or all_done:
                                    wave_state["closed"] = True
                                    collected = list(wave_state["results"])
                            if win is not None or all_done:
                                break
                            now = time.time()
                            if hs["at"] is not None and model != hedge_model and not hs["tried"] and now >= hs["at"]:
                                _hedge_start()
                                continue
                            w = (
                                0.25
                                if (hs["tried"] or hs["at"] is None or model == hedge_model)
                                else max(0.05, min(0.25, hs["at"] - now))
                            )
                            wake.wait(w)
                    finally:
                        hs["busy_groups"] = set()
                        with race_lock:
                            wave_state["closed"] = True

                    for _ke, _ks, _kn, att_w in collected:
                        info["attempts"] += 1
                        model_circuit.record_attempt(model, _kn, att_w.outcome, att_w.elapsed)
                        _log_attempt(model, _kn, att_w, thinking_level=model_thinking)
                        last = att_w
                        _apply_key_outcome(_ks, att_w)

                    if win is not None:
                        _wke, wks, wkn, watt = win
                        return _done(watt, model, wks, wkn, thinking_level=model_thinking)

                    if uses_ctx:
                        ctx_cand = next(
                            (
                                (_ke, _ks, _kn, att_w)
                                for _ke, _ks, _kn, att_w in collected
                                if att_w.outcome in (SUCCESS, BAD_REQUEST, BLOCKED)
                                and not (att_w.outcome == BAD_REQUEST and _is_token_limit_error(att_w.detail))
                            ),
                            None,
                        )
                        if ctx_cand is not None:
                            _cke, _cks, _ckn, _catt = ctx_cand
                            att_r = _context_retry(model, _cks, _ckn, _catt, req_timeout, thinking_level=model_thinking)
                            last = last_holder[0] or att_r
                            if att_r.outcome == SUCCESS:
                                return _done(att_r, model, _cks, _ckn, thinking_level=model_thinking)
                            if _apply_key_outcome(_cks, att_r):
                                continue
                            if not _classify_non_key(att_r, _ckn, _group_of(_cke)):
                                break
                            continue

                    non_key = [(ke, ks, kn, att_w) for ke, ks, kn, att_w in collected if att_w.outcome not in KEY_OUTCOMES]
                    if not non_key:
                        continue

                    if all(att_w.outcome == NETWORK for _, _, _, att_w in non_key):
                        _nke, _nks, _nkn, _ = non_key[0]
                        att_r = _network_retry_one(_nks, _nkn)
                        if uses_ctx and att_r.outcome in (SUCCESS, BAD_REQUEST, BLOCKED):
                            att_r = _context_retry(model, _nks, _nkn, att_r, req_timeout, thinking_level=model_thinking)
                            last = last_holder[0] or att_r
                        if att_r.outcome == SUCCESS:
                            return _done(att_r, model, _nks, _nkn, thinking_level=model_thinking)
                        if _apply_key_outcome(_nks, att_r):
                            continue
                        if not _classify_non_key(att_r, _nkn, _group_of(_nke)):
                            break
                        continue

                    slow_items = [x for x in non_key if x[3].outcome == MODEL_SLOW]
                    down_items = [x for x in non_key if x[3].outcome == MODEL_DOWN]
                    if slow_items:
                        _ske, _sks, _skn, _satt = max(slow_items, key=lambda x: float(x[3].elapsed or 0.0))
                        _classify_non_key(_satt, _skn, _group_of(_ske))
                        break
                    if down_items:
                        for _dke, _, _, _ in down_items:
                            down_groups.add(_group_of(_dke))
                        fast_503_ok = all(
                            float(x[3].elapsed or 0.0) <= float(getattr(Config, "MODEL_503_FAST_HOP_SEC", 3.0))
                            for x in down_items
                        )
                        _dke, _dks, _dkn, _datt = max(down_items, key=lambda x: float(x[3].elapsed or 0.0))
                        if _classify_non_key(_datt, _dkn, _group_of(_dke), fast_503_override=fast_503_ok):
                            continue
                        break
                    other_cand = next((x for x in non_key if x[3].outcome != NETWORK), non_key[0])
                    _oke, _oks, _okn, _oatt = other_cand
                    if not _classify_non_key(_oatt, _okn, _group_of(_oke)):
                        break
                    continue

                # ---- المسار المتسلسل الافتراضي (مفتاح واحد أو بقية مفاتيح أقل من 2) ----
                key_entry = available[0]
                eligible = [k for k in eligible if id(k) != id(key_entry)]
                key_str = key_entry.get("key")
                key_name = key_entry.get("name", "Project")
                group = _group_of(key_entry)

                att = _call(model, key_str, payload, req_timeout)
                info["attempts"] += 1
                model_circuit.record_attempt(model, key_name, att.outcome, att.elapsed)
                _log_attempt(model, key_name, att, thinking_level=model_thinking)
                last = att

                # ---- مشكلة شبكة من عندنا: لا تلمس أي حالة، أعد مرة واحدة ثم ارفع ----
                if att.outcome == NETWORK:
                    att = _network_retry_one(key_str, key_name)

                uses_ctx = bool(ctx["text"]) and _model_uses_ctx(model)
                if uses_ctx and att.outcome in (SUCCESS, BAD_REQUEST, BLOCKED):
                    att = _context_retry(model, key_str, key_name, att, req_timeout, thinking_level=model_thinking)
                    last = last_holder[0] or att

                if att.outcome == SUCCESS:
                    return _done(att, model, key_str, key_name, thinking_level=model_thinking)

                if _apply_key_outcome(key_str, att):
                    continue

                if not _classify_non_key(att, key_name, group):
                    break  # أي حالة نموذج/طلب غير قابلة للقفز: لا تحرق مفاتيح تانية

        # نهاية جولة: هل يستحق الأمر جولة تانية؟ (04 §2.3 — انتظار ذكي داخل الميزانية)
        if not saw_transient or rnd == rounds - 1:
            break
        wait = _smart_wait(rnd, started, budget, models=models_snapshot)
        if wait is None:
            print(f"⏳ ميزانية المحاولة ({int(budget)} ث) لا تكفي لانتظار فتح القاطع — تأجيل للطابور.")
            break
        print(f"⏳ كل الموديلات مزدحمة مؤقتاً — جولة {rnd + 2}/{rounds} بعد {wait} ث (أقرب فتح قاطع)...")
        if hs["call"] is not None and not hs["call"].done.is_set():
            hs["call"].done.wait(timeout=wait)
            _hedge_check()
        else:
            time.sleep(wait)
        info["waited"] += wait

    _hedge_final_wait()
    info["elapsed"] = round(time.time() - started, 1)
    msg = _final_message(reasons, last, tried_any=info["attempts"] > 0, models=models_snapshot)
    wait_s, kind = _deferral(reasons, tried_any=info["attempts"] > 0, models=models_snapshot)
    if wait_s:
        raise DeferredError(msg, wait_s=wait_s, kind=kind)
    raise RuntimeError(msg)


def _group_of(key_entry):
    """مجموعة مشروع المفتاح (04 §2.4) — تحمّل key_manager بدون الدالة (توافق) بأن يعتبر كل مفتاح مجموعة."""
    fn = getattr(key_manager, "group_of", None)
    if fn is None:
        return "key:" + str(key_entry.get("key"))
    return fn(key_entry)


def _transcribe_parallel_count():
    """عدد المفاتيح المتسابقَة بالتوازي لتفريغ الصوت (1 = متسلسل، معزول داخل الاختبارات)."""
    in_pytest = ("PYTEST_CURRENT_TEST" in os.environ) or ("pytest" in sys.modules)
    if in_pytest and not getattr(Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", False):
        return 1
    if str(getattr(Config, "TRANSCRIBE_RACE_MODE", "tiered") or "tiered").strip().lower() == "off":
        return 1
    return max(1, min(8, int(getattr(Config, "TRANSCRIBE_PARALLEL_KEYS", 2) or 1)))


def _tiered_race_enabled():
    """هل وضع السباق المتدرج بالأولويات (Helium/Hydrogen/3.6 MEDIUM+LOW + transcribe-1 معاً ثم 3.5 أخيراً) مفعّل؟"""
    in_pytest = ("PYTEST_CURRENT_TEST" in os.environ) or ("pytest" in sys.modules)
    if in_pytest and not getattr(Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", False):
        return False
    return str(getattr(Config, "TRANSCRIBE_RACE_MODE", "tiered") or "tiered").strip().lower() == "tiered"


def _eligible_tiered_lanes(models_snapshot, duration_sec, circuit):
    """يبني قائمة مسارات السباق المتدرج الصالحة حالياً مع استبعاد 3.5-transcribe دائماً (خط دفاع أخير)."""
    raw_lanes = getattr(Config, "TRANSCRIBE_TIERED_LANES", ()) or ()
    allowed = set(models_snapshot)
    out = []
    for item in raw_lanes:
        if len(item) < 3:
            continue
        m, lvl, rank = item[0], item[1], int(item[2])
        if m == "gemini-3.5-transcribe" or m not in allowed:
            continue
        if circuit.remaining(m):
            continue
        max_dur = effective_max_audio_duration_sec(m)
        if duration_sec and max_dur and duration_sec > max_dur:
            continue
        lvl_norm = str(lvl).upper() if lvl else None
        out.append((m, lvl_norm, rank))
    return out


def _assign_tiered_lane_keys(lane_specs, mode="random"):
    """يوزّع المفاتيح على المسارات بحيث يأخذ كل مسار مشروعاً مختلفاً قدر الإمكان."""
    used_groups = set()
    used_keys = set()
    assigned = []
    for m, lvl, rank in lane_specs:
        active = key_manager.get_active_keys(model=m)
        if not active:
            continue
        pool = list(active)
        if str(mode or "random").strip().lower() == "random":
            random.shuffle(pool)
        fresh_grp = [k for k in pool if _group_of(k) not in used_groups and k.get("key") not in used_keys]
        fresh_key = [k for k in pool if k.get("key") not in used_keys]
        chosen = fresh_grp[0] if fresh_grp else (fresh_key[0] if fresh_key else pool[0])
        used_groups.add(_group_of(chosen))
        used_keys.add(chosen.get("key"))
        assigned.append((m, lvl, rank, chosen))
    return assigned


def _run_tiered_race(
    tiered_specs, b64_data, mime_type, audio_bytes, duration_sec,
    ctx, info, started, ladder, reasons, wake, job_id,
    done_cb, ctx_retry_cb, last_holder,
):
    """
    يشغّل كل مسارات السباق المتدرج بالتوازي من اللحظة 0 (بدون 3.5-transcribe)، ويختار الفائز حسب أولوية الفئة:
    - فئة 0 (Helium/Hydrogen MEDIUM): أي رد سليم فيها يفوز فوراً.
    - فئة k > 0: يفوز فوراً إذا انتهت كل الفئات الأعلى (r < k) بفشل/Timeout،
      أو بعد انقضاء TRANSCRIBE_TIER_WAIT_SEC من جاهزية أول رد صالح في فئة أقل.
    """
    mode = getattr(Config, "TRANSCRIBE_PARALLEL_MODE", "random")
    lanes = _assign_tiered_lane_keys(tiered_specs, mode=mode)
    if not lanes:
        return "DONE_NO_WIN", (set(), False, None)

    labels = ", ".join(
        f"{_short(m)}:{lvl or 'DEF'}[{ke.get('name', 'P')}]" for m, lvl, _r, ke in lanes
    )
    print(f"🏁 [tiered] إطلاق {len(lanes)} مسارات بالتوازي ({labels})")
    info["race_mode"] = "tiered"

    wait_cap = max(0.0, float(getattr(Config, "TRANSCRIBE_TIER_WAIT_SEC", 35) or 0.0))
    race_lock = threading.Lock()
    state = {"results": [], "done_indices": set(), "closed": False, "first_win_at": None}

    def _lane_worker(idx, m, lvl, rank, ke):
        set_current_job(job_id)
        k_s = ke.get("key")
        k_nm = ke.get("name", "Project")
        uses_c = bool(ctx["text"]) and _model_uses_ctx(m)
        payload_l = _build_payload(b64_data, mime_type, m, context_text=ctx["text"], thinking_level=lvl)
        t_out = (
            Config.GEMINI_CONNECT_TIMEOUT,
            dynamic_read_timeout(len(audio_bytes), duration_sec=duration_sec, thinking_level=lvl),
        )
        try:
            att_l = _attempt(m, k_s, payload_l, t_out)
        except Exception as e:
            att_l = Attempt(NETWORK, detail=f"bg: {e}"[:100])
        is_clean_ok = (
            att_l.outcome == SUCCESS
            and bool((att_l.text or "").strip())
            and not (uses_c and _is_echo(att_l.text, ctx["text"]))
        )
        with race_lock:
            if state["closed"]:
                return
            state["done_indices"].add(idx)
            state["results"].append((idx, m, lvl, rank, ke, k_s, k_nm, att_l, is_clean_ok, t_out, uses_c))
            if is_clean_ok and state["first_win_at"] is None:
                state["first_win_at"] = time.time()
        wake.set()

    for i, (m, lvl, rank, ke) in enumerate(lanes):
        threading.Thread(
            target=_lane_worker, args=(i, m, lvl, rank, ke),
            daemon=True, name="tx-tier-race",
        ).start()

    winner = None
    collected = []
    min_rank = min(r for _, _, r, _ in lanes)
    try:
        while True:
            wake.clear()
            now = time.time()
            with race_lock:
                wins = [item for item in state["results"] if item[8]]
                all_done = len(state["done_indices"]) >= len(lanes)
                if wins:
                    best = min(wins, key=lambda item: (item[3], item[0]))
                    best_rank = best[3]
                    higher_still_running = any(
                        lanes[j][2] < best_rank and j not in state["done_indices"]
                        for j in range(len(lanes))
                    )
                    waited_enough = (
                        wait_cap > 0.0
                        and state["first_win_at"] is not None
                        and (now - state["first_win_at"]) >= wait_cap
                    )
                    if best_rank == min_rank or not higher_still_running or waited_enough or all_done:
                        winner = best
                        state["closed"] = True
                        collected = list(state["results"])
                        break
                elif all_done:
                    state["closed"] = True
                    collected = list(state["results"])
                    break
                if wins and wait_cap > 0.0 and state["first_win_at"] is not None:
                    rem = max(0.02, wait_cap - (now - state["first_win_at"]))
                    sleep_w = min(0.25, rem)
                else:
                    sleep_w = 0.25
            wake.wait(sleep_w)
    finally:
        with race_lock:
            state["closed"] = True

    last_att = None
    by_model = {}
    for _idx, m, lvl, _rank, _ke, k_s, k_nm, att_l, _ok, _tout, _uc in collected:
        info["attempts"] += 1
        model_circuit.record_attempt(m, k_nm, att_l.outcome, att_l.elapsed)
        _log_attempt(m, k_nm, att_l, thinking_level=lvl)
        last_att = att_l
        by_model.setdefault(m, []).append((k_s, k_nm, att_l, _tout, _uc, lvl))
        if att_l.outcome == KEY_EXHAUSTED_DAILY:
            key_manager.mark_key_exhausted(k_s, model=m, daily=True)
            reasons[m] = "الكوتا اليومية خلصت"
        elif att_l.outcome == KEY_RATE_LIMITED:
            key_manager.mark_key_exhausted(k_s, model=m, retry_after=att_l.retry_after)
            reasons[m] = "تهدئة 429"
        elif att_l.outcome == KEY_INVALID:
            key_manager.mark_key_invalid(k_s, reason=att_l.detail)
            reasons[m] = "مفتاح مرفوض من Google"

    if winner is not None:
        _wi, wm, wlvl, wrank, _wke, wks, wkn, watt, _wok, _wt, _wu = winner
        info["winning_tier"] = wrank + 1
        tag = f"{_short(wm)}:{wlvl}" if wlvl else _short(wm)
        print(f"🏆 [tiered] فاز [{tag}] [{wkn}] (فئة #{wrank + 1}) في {round(time.time() - started, 1)} ث")
        return "WIN", done_cb(watt, wm, wks, wkn, thinking_level=wlvl)

    # لو كل المسارات خلصت بدون فائز مباشر: جرّب تصحيح سياق مرة واحدة إن وُجد مرشّح، وإلا احسب ضربة واحدة لكل موديل
    saw_transient = False
    for m, items in by_model.items():
        for k_s, k_nm, att_l, t_out, uses_c, lvl in items:
            if uses_c and att_l.outcome in (SUCCESS, BAD_REQUEST, BLOCKED) and not (att_l.outcome == BAD_REQUEST and _is_token_limit_error(att_l.detail)):
                att_r = ctx_retry_cb(m, k_s, k_nm, att_l, t_out, thinking_level=lvl)
                last_att = last_holder[0] or att_r
                if att_r.outcome == SUCCESS:
                    return "WIN", done_cb(att_r, m, k_s, k_nm, thinking_level=lvl)
        non_key = [x[2] for x in items if x[2].outcome not in KEY_OUTCOMES]
        if not non_key:
            continue
        if any(a.outcome == MODEL_SLOW for a in non_key):
            saw_transient = True
            if m == "gemini-4-hydrogen":
                record_hydrogen_slowdown()
            model_circuit.pause(m, Config.MODEL_PAUSE_ON_TIMEOUT, "timeout")
            reasons[m] = f"بطيء (Timeout بعد {int(max(a.elapsed for a in non_key))} ث)"
        elif any(a.outcome == MODEL_DOWN for a in non_key):
            saw_transient = True
            downs = [a for a in non_key if a.outcome == MODEL_DOWN]
            worst = max(downs, key=lambda a: float(a.elapsed or 0.0))
            if m == "gemini-4-hydrogen":
                record_hydrogen_slowdown()
            locked = model_circuit.strike_5xx(m, ladder, str(worst.status or "5xx"))
            reasons[m] = f"Google مزدحمة ({worst.status}) — مقفول {_fmt_wait(locked)}"
        elif any(a.outcome == MODEL_NOT_FOUND for a in non_key):
            model_circuit.pause(m, Config.MODEL_PAUSE_ON_404, "404")
            reasons[m] = "غير متاح لهذا المشروع (404)"
        else:
            reasons[m] = reasons.get(m) or f"فشل ({non_key[0].outcome})"

    tried_models = {m for m, _, _, _ in lanes}
    return "DONE_NO_WIN", (tried_models, saw_transient, last_att)


def select_parallel_keys(keys, count, mode="random", group_fn=None):
    """يختار حتى count مفتاحاً بتوزيع دائري على المجموعات (مشاريع مختلفة أولاً، عشوائياً أو بالترتيب)."""
    if count <= 0 or not keys:
        return []
    gfn = group_fn or _group_of
    groups_map = {}
    group_order = []
    for k in keys:
        try:
            g = gfn(k)
        except Exception:
            g = None
        g_id = g or k.get("project_group") or k.get("project") or k.get("key") or str(len(group_order))
        if g_id not in groups_map:
            groups_map[g_id] = []
            group_order.append(g_id)
        groups_map[g_id].append(k)

    if str(mode or "random").strip().lower() == "random":
        random.shuffle(group_order)
        for g_id in group_order:
            random.shuffle(groups_map[g_id])

    selected = []
    while len(selected) < count:
        progressed = False
        for g_id in group_order:
            bucket = groups_map[g_id]
            if bucket:
                selected.append(bucket.pop(0))
                progressed = True
                if len(selected) >= count:
                    break
        if not progressed:
            break
    return selected


def _smart_wait(rnd, started, budget, models=None):
    """
    كم ننتظر قبل الجولة التالية؟ (04 §2.3)
      wait = max(أقرب فتح قاطع, backoff[rnd])   — لا معنى لجولة والقواطع لسه مقفولة
      لو wait يتجاوز المتبقي من RETRY_BUDGET_SECONDS → None (أوقف وأجّل في الطابور).
    """
    elapsed = time.time() - started
    remaining_budget = budget - elapsed
    earliest, _m = model_circuit.earliest_open(models or Config.MODELS)
    wait = max(int(earliest or 0), int(_backoff(rnd)))
    if wait <= 0 or wait > remaining_budget:
        return None
    return wait


class DeferredError(RuntimeError):
    """
    فشل مؤقت معروف المدة (03 §2.3): الطابور يؤجل المهمة إلى ready_at = now + wait_s بدل إفشالها.
    kind: "model" (قواطع 5xx/timeout — ثوانٍ/دقائق) أو "quota" (حصة/تهدئة مفاتيح — قد تكون ساعات → صمام سؤال المالك).
    """

    def __init__(self, message, wait_s, kind):
        super().__init__(message)
        self.wait_s = int(wait_s)
        self.kind = kind


def _deferral(reasons, tried_any, models=None):
    """(wait_s, kind) لو الفشل مؤقت ومعروف المدة، وإلا (0, None)."""
    mlist = models or Config.MODELS
    if reasons and _all_models_blocked(mlist):
        wait, _m = model_circuit.earliest_open(mlist)
        if wait:
            return max(1, int(wait)), "model"
    if not tried_any:
        keys = key_manager.data.get("keys", [])
        if keys and all(k.get("status") == "invalid" for k in keys):
            return 0, None
        wait = key_manager.earliest_availability()
        if wait:
            return max(1, int(wait)), "quota"
    return 0, None


# ======================================================================
# محاولة واحدة + التصنيف
# ======================================================================
def _attempt(model, key_str, payload, timeout):
    transport = getattr(Config, "MODEL_TRANSPORT", {}).get(model, "generateContent")
    if transport == "interactions":
        return _attempt_interactions(model, key_str, payload, timeout)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": key_str, "Content-Type": "application/json"}
    t0 = time.time()
    try:
        resp = netsession.post_compat(url, post_override=requests.post, json=payload, headers=headers, timeout=timeout)
    except requests.exceptions.ReadTimeout:
        return Attempt(MODEL_SLOW, detail="read timeout", elapsed=time.time() - t0)
    except requests.exceptions.Timeout:
        # ConnectTimeout: ما قدرناش نفتح الاتصال أصلاً → شبكة
        return Attempt(NETWORK, detail="connect timeout", elapsed=time.time() - t0)
    except requests.exceptions.RequestException as e:
        return Attempt(NETWORK, detail=str(e)[:100], elapsed=time.time() - t0)
    att = classify_response(resp)
    att.elapsed = time.time() - t0
    return att


def effective_max_audio_duration_sec(model, speakers_enabled=None):
    """يرجع سقف مدة الصوت الفعلي للموديل مع مراعاة حالة تفعيل المتكلمين (T9-A/T9-A-fix — DEC-P2-01)."""
    max_dur = getattr(Config, "MODEL_MAX_AUDIO_DURATION_SEC", {}).get(model)
    spk_on = _is_speakers_enabled() if speakers_enabled is None else bool(speakers_enabled)
    if model == "gemini-3.5-transcribe" and spk_on:
        return min(max_dur or 1800, 1800)
    return max_dur


def _local_guards_module():
    """تعيد guards المحلي حتى لو استُدعي الموديول داخل مشروع خارجي يملك حزمة guards خاصة به."""
    import importlib.util
    import sys as _sys
    import guards
    if hasattr(guards, "annotations_to_tagged_text"):
        return guards
    cached = _sys.modules.get("_vt_guards_local")
    if cached is not None and hasattr(cached, "annotations_to_tagged_text"):
        return cached
    guards_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guards.py")
    spec = importlib.util.spec_from_file_location("_vt_guards_local", guards_path)
    if spec and spec.loader:
        mod = importlib.util.module_from_spec(spec)
        _sys.modules["_vt_guards_local"] = mod
        spec.loader.exec_module(mod)
        return mod
    return guards


def _extract_text_interactions(data):
    """يستخرج النص ويدمج الـ steps والـ content المتعددة مع ترحيل إزاحة الـ annotations (T9-A-fix — DEC-P2-01)."""
    if not isinstance(data, dict):
        return ""
    steps = data.get("steps")
    if isinstance(steps, list):
        full_text_pieces = []
        all_annotations = []
        curr_offset = 0

        for step in steps:
            if not isinstance(step, dict):
                continue
            contents = step.get("content")
            if not isinstance(contents, list):
                continue
            for c in contents:
                if not isinstance(c, dict):
                    continue
                if c.get("type", "text") != "text":
                    continue
                piece = c.get("text")
                if piece is None:
                    continue
                piece_str = str(piece)
                anns = c.get("annotations") or []
                if isinstance(anns, list):
                    for a in anns:
                        if isinstance(a, dict):
                            a_copy = dict(a)
                            if "start_index" in a_copy:
                                a_copy["start_index"] = int(a_copy["start_index"]) + curr_offset
                            if "end_index" in a_copy:
                                a_copy["end_index"] = int(a_copy["end_index"]) + curr_offset
                            all_annotations.append(a_copy)
                full_text_pieces.append(piece_str)
                curr_offset += len(piece_str)

        combined_text = "".join(full_text_pieces).strip()
        if not combined_text:
            return ""
        if all_annotations:
            spks = sorted(list(set(str(a.get("speaker")) for a in all_annotations if "speaker" in a)))
            print(f"🎙️ [interactions] استخراج {len(all_annotations)} annotations | متحدثين: {spks}")
            _g = _local_guards_module()
            combined_text = _g.annotations_to_tagged_text(combined_text, all_annotations)
        else:
            print("🎙️ [interactions] صفر annotations متحدثين في الرد (مونولوج)")
        return combined_text.strip()
    return _extract_text(data)


def classify_interactions_response(resp):
    """يحوّل رد Interactions API إلى Attempt مصنف (بدون أي أثر جانبي) (T9-A)."""
    status = getattr(resp, "status_code", 0)
    body = _safe_json(resp)
    err = (body.get("error") or {}) if isinstance(body, dict) else {}
    msg = str(err.get("message") or "")
    err_status = str(err.get("status") or "")
    raw = f"{msg} {err_status}".lower()

    if status == 200:
        text = _extract_text_interactions(body)
        if text:
            return Attempt(SUCCESS, text=text, status=200)
        return Attempt(BLOCKED, detail=_block_reason(body), status=200)

    if status == 429:
        retry_after = _parse_retry_delay(resp, body)
        if _DAILY_RE.search(raw):
            return Attempt(KEY_EXHAUSTED_DAILY, detail=msg[:150], retry_after=retry_after, status=429)
        return Attempt(KEY_RATE_LIMITED, detail=msg[:150], retry_after=retry_after, status=429)

    if status in (401, 403, 402):
        return Attempt(KEY_INVALID, detail=msg[:150] or f"HTTP {status}", status=status)

    if status == 400:
        if any(h in raw for h in _KEY_HINTS):
            return Attempt(KEY_INVALID, detail=msg[:150], status=400)
        return Attempt(BAD_REQUEST, detail=msg[:150], status=400)

    if status == 404:
        return Attempt(MODEL_NOT_FOUND, detail=msg[:150], status=404)

    if status >= 500 or status == 408:
        return Attempt(MODEL_DOWN, detail=msg[:150] or f"HTTP {status}", status=status)

    # أي كود تاني غير متوقع: نعامله كمشكلة طلب (لا نحرق مفاتيح)
    return Attempt(BAD_REQUEST, detail=f"HTTP {status}: {msg[:120] or str(getattr(resp, 'text', ''))[:120]}", status=status)


def _attempt_interactions(model, key_str, payload, timeout):
    """محاولة استدعاء Interactions API لموديلات التخصص مثل gemini-3.5-transcribe (T9-A — DEC-P2-01)."""
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"
    headers = {"x-goog-api-key": key_str, "Content-Type": "application/json"}
    t0 = time.time()
    try:
        resp = netsession.post_compat(url, post_override=requests.post, json=payload, headers=headers, timeout=timeout)
    except requests.exceptions.ReadTimeout:
        return Attempt(MODEL_SLOW, detail="read timeout", elapsed=time.time() - t0)
    except requests.exceptions.Timeout:
        return Attempt(NETWORK, detail="connect timeout", elapsed=time.time() - t0)
    except requests.exceptions.RequestException as e:
        return Attempt(NETWORK, detail=str(e)[:100], elapsed=time.time() - t0)
    att = classify_interactions_response(resp)
    att.elapsed = time.time() - t0
    return att


def classify_response(resp):
    """يحوّل رد HTTP إلى Attempt مصنَّف (بدون أي أثر جانبي)."""
    status = getattr(resp, "status_code", 0)
    body = _safe_json(resp)
    err = (body.get("error") or {}) if isinstance(body, dict) else {}
    msg = str(err.get("message") or "")
    err_status = str(err.get("status") or "")
    raw = f"{msg} {err_status}".lower()

    if status == 200:
        text = _extract_text(body)
        if text:
            return Attempt(SUCCESS, text=text, status=200)
        return Attempt(BLOCKED, detail=_block_reason(body), status=200)

    if status == 429:
        retry_after = _parse_retry_delay(resp, body)
        if _DAILY_RE.search(raw):
            return Attempt(KEY_EXHAUSTED_DAILY, detail=msg[:150], retry_after=retry_after, status=429)
        return Attempt(KEY_RATE_LIMITED, detail=msg[:150], retry_after=retry_after, status=429)

    if status in (401, 403, 402):
        return Attempt(KEY_INVALID, detail=msg[:150] or f"HTTP {status}", status=status)

    if status == 400:
        if any(h in raw for h in _KEY_HINTS):
            return Attempt(KEY_INVALID, detail=msg[:150], status=400)
        return Attempt(BAD_REQUEST, detail=msg[:150], status=400)

    if status == 404:
        return Attempt(MODEL_NOT_FOUND, detail=msg[:150], status=404)

    if status >= 500 or status == 408:
        return Attempt(MODEL_DOWN, detail=msg[:150] or f"HTTP {status}", status=status)

    # أي كود تاني غير متوقع: نعامله كمشكلة طلب (لا نحرق مفاتيح)
    return Attempt(BAD_REQUEST, detail=f"HTTP {status}: {msg[:120] or str(getattr(resp, 'text', ''))[:120]}", status=status)


# ======================================================================
# بناء الطلب
# ======================================================================
def _is_speakers_enabled(speakers_cfg=None):
    if speakers_cfg is not None:
        return bool(speakers_cfg.get("enabled", False)) if isinstance(speakers_cfg, dict) else False
    try:
        import pipeline_config
        cfg = pipeline_config.get()
        spk = (cfg.get("speakers") or {}) if isinstance(cfg, dict) else {}
        return bool(spk.get("enabled", False))
    except Exception:
        return False


def _custom_vocabulary_for_transcribe(max_terms=None):
    """يجمع أهم المصطلحات المعتمدة لـ audioTranscriptionConfig.customVocabulary (حد Google 1000 مصطلح)."""
    cap = int(max_terms or getattr(Config, "TRANSCRIBE_1_VOCAB_MAX", 400) or 400)
    cap = max(0, min(1000, cap))
    if cap <= 0:
        return []
    out = []
    seen = set()

    def _add(term):
        t = str(term or "").strip()
        if len(t) < 2 or len(t) > 64:
            return
        low = t.lower()
        if low in seen or len(out) >= cap:
            return
        seen.add(low)
        out.append(t)

    try:
        import glossary
        gl = glossary.get_glossary()
        entries = gl.entries() if callable(getattr(gl, "entries", None)) else (getattr(gl, "entries", []) or [])
        for ent in entries:
            if not isinstance(ent, dict) or ent.get("status", "confirmed") != "confirmed":
                continue
            _add(ent.get("replacement"))
    except Exception:
        pass
    try:
        import memory
        hints = memory.layer_a_hints(max_chars=300)
        if hints:
            for m in re.findall(r"\b[A-Za-z][A-Za-z0-9+.#_\-]{2,28}\b", hints):
                _add(m)
    except Exception:
        pass
    return out


_hydrogen_slow_lock = threading.Lock()
_hydrogen_slow_until = 0.0
_hydrogen_slow_since = 0.0


def record_hydrogen_slowdown(seconds=None):
    """يسجّل حدوث بطء/Timeout حديث على gemini-4-hydrogen لخفض مستوى التفكير تلقائياً مؤقتاً."""
    global _hydrogen_slow_until, _hydrogen_slow_since
    cd = float(seconds if seconds is not None else getattr(Config, "HYDROGEN_SLOWDOWN_COOLDOWN_SEC", 600))
    now = time.time()
    until = now + max(0.0, cd)
    with _hydrogen_slow_lock:
        if until > _hydrogen_slow_until:
            _hydrogen_slow_until = until
        _hydrogen_slow_since = max(_hydrogen_slow_since, now)


def clear_hydrogen_slowdown(min_since=None):
    """يعيد تصفير حالة بطء Hydrogen بعد نجاح سريع، بشرط عدم وجود تباطؤ أحدث من بداية الطلب."""
    global _hydrogen_slow_until, _hydrogen_slow_since
    with _hydrogen_slow_lock:
        if min_since is not None and float(min_since) < _hydrogen_slow_since:
            return
        _hydrogen_slow_until = 0.0
        _hydrogen_slow_since = 0.0


def _is_hydrogen_slow(now=None):
    with _hydrogen_slow_lock:
        return (time.time() if now is None else float(now)) < _hydrogen_slow_until


def select_hydrogen_thinking(size_bytes, duration_sec=None, *, has_context=False,
                             retry_round=0, quota_mode=None, now=None):
    """
    اختيار هجين متوازن لمستوى تفكير gemini-4-hydrogen (MEDIUM ➔ LOW بلا HIGH):
      • إذا حدّد المالك مستوى ثابتاً (MODEL_THINKING_LEVEL) → يلتزم به حرفياً.
      • إذا الوضع 'default' → None (بلا thinkingConfig).
      • إذا الوضع 'auto' (الافتراضي الهجين):
        - قصير أو متوسط (≤ 180ث و ≤ 1.5MB) وبلا ضغط → MEDIUM (السرعة المتوازنة + دقة الإنجليزية)
        - طويل/تقيل (> 180ث أو > 1.5MB) أو عند الضغط (saver / ضربة 503 / بطء حديث / إعادة جولة) → LOW
    """
    fixed = (getattr(Config, "MODEL_THINKING_LEVEL", {}) or {}).get("gemini-4-hydrogen")
    if fixed:
        return str(fixed).strip().upper()

    mode = str(getattr(Config, "HYDROGEN_THINKING_MODE", "auto") or "auto").strip().lower()
    if mode in ("default", "off", "none"):
        return None
    if mode.upper() in ("LOW", "MEDIUM", "HIGH", "XHIGH"):
        return mode.upper()

    dur = None
    if duration_sec is not None:
        try:
            d = float(duration_sec)
            if d > 0:
                dur = d
        except (TypeError, ValueError):
            dur = None

    med_s = float(getattr(Config, "HYDROGEN_MEDIUM_MAX_SEC", 180))
    med_b = int(getattr(Config, "HYDROGEN_MEDIUM_MAX_BYTES", 1536 * 1024))
    sz = max(0, int(size_bytes or 0))
    qmode = quota_mode if quota_mode is not None else key_manager.quota_mode()
    strikes = model_circuit.strikes("gemini-4-hydrogen")
    slow = _is_hydrogen_slow(now=now)

    if (
        (dur is not None and dur > med_s)
        or sz > med_b
        or (retry_round and int(retry_round) > 0)
        or strikes >= 1
        or slow
        or qmode == "saver"
    ):
        return "LOW"
    return "MEDIUM"


class _HedgeWin(Exception):
    """يُرفع داخلياً عند فوز السباق الاحتياطي — يلتقطه transcribe_audio_bytes_ex فقط."""
    def __init__(self, att, model, key_str, key_name, info, started, used_ctx, primary_model, session_id=_UNSET):
        super().__init__("hedge won")
        self.att, self.model, self.key_str, self.key_name = att, model, key_str, key_name
        self.info, self.started, self.used_ctx, self.primary_model = info, started, used_ctx, primary_model
        self.session_id = session_id


class _BgCall:
    """نداء خلفي daemon (لا يعطّل إيقاف العملية) + Event اكتمال + إيقاظ مشترك."""
    def __init__(self, fn, wake, job_id=None):
        self.done = threading.Event()
        self.result = None
        def _run():
            set_current_job(job_id)
            try:
                self.result = fn()
            except Exception as e:  # pragma: no cover
                self.result = Attempt(NETWORK, detail=f"bg: {e}"[:100])
            finally:
                self.done.set()
                wake.set()
        threading.Thread(target=_run, daemon=True, name="tx-bg").start()


def hedge_enabled():
    if not getattr(Config, "HEDGE_ENABLED", True):
        return False
    if ("PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules) and not getattr(Config, "HEDGE_ALLOW_IN_TESTS", False):
        return False
    return True


def hedge_delay_sec(size_bytes, duration_sec=None):
    base = float(getattr(Config, "HEDGE_AFTER_SEC", 12))
    per_min = float(getattr(Config, "HEDGE_PER_MIN_SEC", 2))
    cap = float(getattr(Config, "HEDGE_MAX_AFTER_SEC", 40))
    minutes = None
    try:
        if duration_sec and float(duration_sec) > 0:
            minutes = float(duration_sec) / 60.0
    except (TypeError, ValueError):
        minutes = None
    if minutes is None:
        minutes = max(0, int(size_bytes or 0)) / (480 * 1024)
    return max(0.0, min(cap, base + per_min * minutes))


def _build_payload(b64_data, mime_type, model=None, context_text="", thinking_level=None):
    """
    الوضع الافتراضي (المجرَّب): القواعد كجزء نصي بجانب الصوت.
    الوضع الاختياري (Config.USE_SYSTEM_INSTRUCTION): القواعد في system_instruction.
    thinkingConfig يُرسل فقط لو الموديل مذكور في Config.MODEL_THINKING_LEVEL (قرار المالك: فاضي).
    context_text (المرحلة 4، 10 §2): L1 سياق الجلسة — يُلحق بطبقة A عند وجوده فقط؛ "" = الوضع البسيط.
    transcribe_config (gemini-transcribe-1): generateContent + audioTranscriptionConfig بلا برومبت مهمل.
    Interactions API (T9-A): إذا كان مسار النقل للموديل هو interactions، يُبنى البايلود المناسب له شاملاً القواعد والصوت وفصل المتحدثين.
    """
    transport = getattr(Config, "MODEL_TRANSPORT", {}).get(model, "generateContent")
    if transport == "transcribe_config":
        audio_part = {"inline_data": {"mime_type": mime_type, "data": b64_data}}
        parts = [audio_part]
        if getattr(Config, "TRANSCRIBE_1_SEND_PROMPT", False):
            prompt = transcription_prompt()
            if context_text:
                prompt = prompt + "\n\n" + context_text
            parts.append({"text": prompt})
        t_mode = str(getattr(Config, "TRANSCRIBE_1_MODE", "VERBATIM") or "VERBATIM").strip().upper()
        if t_mode not in ("VERBATIM", "SMART"):
            t_mode = "VERBATIM"
        at_cfg = {"mode": t_mode}
        if t_mode == "VERBATIM":
            if _is_speakers_enabled():
                at_cfg["diarization"] = True
            elif getattr(Config, "TRANSCRIBE_1_CUSTOM_VOCAB", True):
                vocab = _custom_vocabulary_for_transcribe()
                if vocab:
                    at_cfg["customVocabulary"] = vocab
        return {
            "contents": [{"parts": parts}],
            "generationConfig": {"audioTranscriptionConfig": at_cfg},
        }

    prompt = transcription_prompt()
    if context_text:
        prompt = prompt + "\n\n" + context_text

    if transport == "interactions":
        mode_dict = {"type": "verbatim"}
        if _is_speakers_enabled():
            mode_dict["diarization_mode"] = "speaker"
        return {
            "model": model,
            "input": [
                {"type": "text", "text": prompt},
                {"type": "audio", "data": b64_data, "mime_type": mime_type},
            ],
            "generation_config": {
                "transcription_config": {
                    "mode": mode_dict
                }
            }
        }

    audio_part = {"inline_data": {"mime_type": mime_type, "data": b64_data}}
    if Config.USE_SYSTEM_INSTRUCTION:
        payload = {
            "system_instruction": {"parts": [{"text": prompt}]},
            "contents": [{"parts": [audio_part, {"text": "فرّغ هذا التسجيل الصوتي."}]}],
        }
    else:
        payload = {"contents": [{"parts": [audio_part, {"text": prompt}]}]}

    gen = {}
    if Config.TEMPERATURE is not None:
        gen["temperature"] = Config.TEMPERATURE
    level = thinking_level if thinking_level is not None else (getattr(Config, "MODEL_THINKING_LEVEL", {}) or {}).get(model)
    if level:
        gen["thinkingConfig"] = {"thinkingLevel": str(level).upper()}
    if gen:
        payload["generationConfig"] = gen
    return payload


def _session_context_text(session_id=_UNSET):
    """L1 من الجلسة النشطة (أو المثبّتة) — '' عند التعطيل/لا جلسة/وضع saver."""
    try:
        if session_id is None:
            return ""
        if not getattr(Config, "CONTEXT_ENABLED", True):
            return ""
        if key_manager.quota_mode() == "saver":
            return ""
        import sessions
        return sessions.context_prompt_text() if session_id is _UNSET else sessions.context_prompt_text(session_id=session_id)
    except Exception as e:  # pragma: no cover
        print(f"⚠️ سياق الجلسة: {e} — بلا سياق")
        return ""


def _session_context_mode(session_id=_UNSET):
    try:
        if session_id is None:
            return "off"
        import sessions
        return sessions.context_mode() if session_id is _UNSET else sessions.context_mode(session_id=session_id)
    except Exception:  # pragma: no cover
        return "off"


def _session_record_strike(reason, session_id=_UNSET):
    try:
        if session_id is None:
            return
        import sessions
        if session_id is _UNSET:
            sessions.record_strike(reason)
        else:
            sessions.record_strike(reason, session_id=session_id)
    except Exception:  # pragma: no cover
        pass


def _session_record_success(used_context, session_id=_UNSET):
    try:
        if session_id is None:
            return
        import sessions
        if session_id is _UNSET:
            sessions.record_success(used_context)
        else:
            sessions.record_success(used_context, session_id=session_id)
    except Exception:  # pragma: no cover
        pass


def _is_echo(text, l1_prompt_text):
    """كشف صدى السياق (10 §3) — نقارن بجسم L1 فقط (بلا سطر التعليمات)."""
    try:
        import sessions
        body = l1_prompt_text.split("\n", 1)[1] if "\n" in l1_prompt_text else l1_prompt_text
        return sessions.is_context_echo(text, body)
    except Exception:  # pragma: no cover
        return False


def transcription_prompt(speakers_cfg=None):
    """
    طبقة A (06 §1): Config.SYSTEM_PROMPT + سطر الدور الحالي + تلميح القاموس الإملائي (05 §5).
    بدون دور/قاموس = SYSTEM_PROMPT حرفياً (لا تغيير في السلوك المجرَّب). أي فشل → SYSTEM_PROMPT.
    مع دعم فصل المتكلمين الحتمي في طبقة A عند تفعيله (T9 — DEC-P2-01).
    """
    spk_cfg = speakers_cfg
    if spk_cfg is None:
        try:
            import pipeline_config
            cfg = pipeline_config.get()
            spk_cfg = (cfg.get("speakers") or {}) if isinstance(cfg, dict) else {}
        except Exception as e:
            logger.warning("فشل قراءة إعدادات speakers في transcription_prompt: %s", e)
            spk_cfg = {}

    try:
        import prompts
        import settings
        import glossary
        hints = glossary.get_glossary().hints_for_prompt()
        try:
            import sessions
            th = sessions.terms_hint()
            if th:
                hints = (hints + "\n" + th) if hints else th
        except Exception:
            pass
        try:
            import memory
            mh = memory.layer_a_hints(max_chars=180)
            if mh:
                hints = (hints + "\n" + mh) if hints else mh
        except Exception:
            pass
        return prompts.compose_prompt("transcribe", settings.effective_role(), hints, speakers_cfg=spk_cfg)
    except Exception as e:  # pragma: no cover
        print(f"⚠️ مركّب البرومبت: {e} — استخدام SYSTEM_PROMPT الأساسي")
        return Config.SYSTEM_PROMPT


def dynamic_read_timeout(size_bytes, duration_sec=None, thinking_level=None):
    """
    مهلة القراءة تتناسب مع حجم الملف: min(cap, BASE + PER_MB × MB).
    سقفان (04 §2.5b، 22 U3): ≤ 8MB → MAX_SMALL=90 (اكتشاف تعليق سريع للفويسات العادية)؛
    > 8MB → MAX_LARGE=180 (ملف 15MB يحتاج 135ث فعلاً — كان يُقصّ إلى 90 → timeout زائف).
    إذا كانت المدة الزمنية معلومة (duration_sec >= 1800ث = نصف ساعة فأكثر)، يُمنح سقف المهلة الطويلة (180ث).
    وعند تفعيل تفكير MEDIUM/HIGH يمنح حداً أدنى مريحاً (45ث / 55ث) لتفادي Timeout كاذب أثناء التفكير.
    """
    mb = max(0.0, float(size_bytes)) / (1024 * 1024)
    t = Config.GEMINI_READ_TIMEOUT_BASE + Config.GEMINI_READ_TIMEOUT_PER_MB * mb
    cap = Config.GEMINI_READ_TIMEOUT_MAX_LARGE if mb > Config.GEMINI_LARGE_FILE_MB else Config.GEMINI_READ_TIMEOUT_MAX_SMALL
    if duration_sec and duration_sec >= 1800:
        cap = max(cap, Config.GEMINI_READ_TIMEOUT_MAX_LARGE)
        t = max(t, Config.GEMINI_READ_TIMEOUT_MAX_LARGE)
    floor = Config.GEMINI_READ_TIMEOUT_BASE
    lvl = str(thinking_level or "").strip().upper()
    if lvl in ("HIGH", "XHIGH"):
        floor = max(floor, 55)
    elif lvl == "MEDIUM":
        floor = max(floor, 45)
    return int(min(cap, max(floor, t)))


# ======================================================================
# قراءة الرد
# ======================================================================
def _safe_json(resp):
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_text(data):
    """يستخرج النص من رد Gemini بتجميع كل الـ parts (text أو audioTranscription) لمنع بتر التسجيلات الطويلة."""
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        return ""
    if not isinstance(parts, list):
        return ""

    chunks = []
    labeled = []
    has_speaker = False
    for part in parts:
        if not isinstance(part, dict):
            continue
        txt = (part.get("text") or "").strip()
        at = part.get("audioTranscription") if isinstance(part.get("audioTranscription"), dict) else None
        if not txt and at:
            txt = (at.get("text") or "").strip()
        if not txt:
            continue
        chunks.append(txt)
        spk = at.get("speakerLabel") if at else None
        if spk:
            has_speaker = True
            labeled.append((str(spk), txt))
        else:
            labeled.append((None, txt))

    if not chunks:
        return ""
    if has_speaker:
        distinct = {s for s, _ in labeled if s}
        if len(distinct) >= 2:
            spk_map = {}
            lines = []
            for spk, txt in labeled:
                if spk:
                    if spk not in spk_map:
                        spk_map[spk] = len(spk_map) + 1
                    lines.append(f"🗣️{spk_map[spk]}: {txt}")
                else:
                    lines.append(txt)
            return "\n".join(lines).strip()
    return " ".join(chunks).strip()


def _block_reason(data):
    try:
        pf = data.get("promptFeedback") or {}
        if pf.get("blockReason"):
            return f"blockReason={pf['blockReason']}"
        cand = (data.get("candidates") or [{}])[0]
        if cand.get("finishReason"):
            return f"finishReason={cand['finishReason']}"
    except Exception:
        pass
    return "رد بدون نص"


def _parse_retry_delay(resp, body=None):
    """
    مدة الانتظار من رد 429: Header `Retry-After` (ثوانٍ) أو error.details[].retryDelay مثل "37s".
    يرجع ثوانٍ أو None.
    """
    try:
        ra = resp.headers.get("Retry-After") if getattr(resp, "headers", None) else None
        if ra and str(ra).strip().isdigit():
            return int(ra)
    except Exception:
        pass
    try:
        body = body if body is not None else _safe_json(resp)
        for d in (body.get("error", {}).get("details") or []):
            rd = d.get("retryDelay")
            if isinstance(rd, str):
                m = re.match(r"^\s*([\d.]+)\s*s\s*$", rd)
                if m:
                    return int(float(m.group(1)))
    except Exception:
        pass
    return None


# ======================================================================
# لوج ورسائل
# ======================================================================
def _short(m):
    return m.replace("gemini-", "")


def _fmt_wait(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} ث"
    return f"{max(1, seconds // 60)} د"


def _backoff(rnd):
    seq = Config.TRANSIENT_RETRY_BACKOFF or (2,)
    return seq[min(rnd, len(seq) - 1)]


_current_job = threading.local()


def set_current_job(job_id):
    """المرحلة 5 (09 §2): معرّف المهمة الجارية في هذا الخيط — كل محاولة Gemini تُسجَّل في jobs.ndjson لأمر /trace."""
    _current_job.job_id = job_id


def _log_attempt(model, key_name, att, thinking_level=None):
    icon = "✅" if att.outcome == SUCCESS else "⚠️"
    extra = f" — {att.detail}" if att.detail and att.outcome != SUCCESS else ""
    m_tag = f"{_short(model)}:{thinking_level}" if thinking_level else _short(model)
    print(f"{icon} [{m_tag}] [{key_name}] {att.outcome} في {att.elapsed:.1f} ث{extra}")
    jid = getattr(_current_job, "job_id", None)
    if jid:
        try:
            import jobs
            jobs.record(jid, "attempt", att_model=model, att_key=str(key_name), att_outcome=att.outcome,
                        att_ms=int(att.elapsed * 1000), att_status=getattr(att, "status", None),
                        att_detail=(att.detail or "")[:120] if att.outcome != SUCCESS else None)
        except Exception:
            pass


def _all_models_blocked(models=None):
    """كل موديل إمّا قاطعه مقفول أو لا مفتاح متاح له الآن — والقفل المؤقت موجود على واحد على الأقل."""
    any_circuit = False
    for m in (models or Config.MODELS):
        if model_circuit.is_open(m):
            any_circuit = True
            continue
        if key_manager.get_active_keys(model=m):
            return False
    return any_circuit


GEMINI_PREFIX = "🤖 Gemini: "     # 04 §4: تمييز مصدر الخطأ للمستخدم


def _final_message(reasons, last, tried_any, models=None):
    mlist = models or Config.MODELS
    parts = [f"{_short(m)}: {r}" for m, r in reasons.items()]
    detail = " · ".join(parts) if parts else (last.detail if last else "")

    wait, m = model_circuit.earliest_open(mlist) if reasons and _all_models_blocked(mlist) else (0, None)
    if wait and m:   # سباق نادر: القاطع انتهى بين الفحصين → نكمل للرسالة العامة بدل الانفجار
        return (
            f"{GEMINI_PREFIX}⏳ Google مزدحمة على كل الموديلات حالياً. أقرب فتح: {_short(m)} بعد {_fmt_wait(wait)}. "
            f"هأعيد المحاولة تلقائياً (أو اكتب /reset لتجاوز الانتظار).\n({detail})"
        )

    if not tried_any:
        keys = key_manager.data.get("keys", [])
        if keys and all(k.get("status") == "invalid" for k in keys):
            return f"{GEMINI_PREFIX}❌ كل المفاتيح مرفوضة من Google (مسرّبة/معطّلة). ابعت مفتاح جديد."
        wait = key_manager.earliest_availability()
        if wait:
            return (
                f"{GEMINI_PREFIX}كل المفاتيح في فترة تهدئة أو استنفدت كوتاها اليومية. "
                f"أقرب مفتاح يعود للعمل بعد {max(1, wait // 60)} دقيقة (تصفير الكوتا: {key_manager.next_reset_display()})."
                + (f"\n({detail})" if detail else "")
            )

    if last and last.outcome == BLOCKED:
        return f"{GEMINI_PREFIX}🚫 الموديل رفض المحتوى أو رجّع رداً فارغاً ({last.detail}).\n({detail})"

    return f"{GEMINI_PREFIX}فشلت كافة المحاولات عبر جميع الموديلات والمفاتيح. {detail}"


# ======================================================================
# ملفات محلية
# ======================================================================
def transcribe_audio_file(file_path):
    """تفريغ ملف صوتي من القرص المحلي"""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"الملف غير موجود: {file_path}")

    ext = os.path.splitext(file_path)[1].lower()
    mime_map = {
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".mp3": "audio/mp3",
        ".wav": "audio/wav",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".oga": "audio/ogg",
        ".webm": "audio/webm",
        ".aac": "audio/aac",
        ".flac": "audio/flac"
    }
    mime_type = mime_map.get(ext, "audio/mp4")

    with open(file_path, "rb") as f:
        audio_bytes = f.read()

    return transcribe_audio_bytes(audio_bytes, mime_type)
