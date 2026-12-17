# -*- coding: utf-8 -*-
"""
المساعد النصي (Text Assist) — مواصفة 02 §1 عمود 3 و07 (المرحلة 3c).

`gemini-3.5-flash-lite` مسموح **نصياً فقط** (تنظيم/تسمية/أدوار) بأقصى تفكير — **ممنوع في التفريغ**
(اختبار `test_lite_never_used_for_transcription` يحرس التقاطع).

- `polish(raw_text, role)`: نص خام → نص منظم عبر طبقة B (prompts.compose_prompt). لا صوت أبداً.
- يدور على كل المفاتيح المتاحة؛ 429 يومي على lite يُسجَّل في `exhausted_models` للمفتاح (موديل مستقل بحصته).
- فشل التنظيم لا يرفع استثناءً للمنادي العادي: `polish()` ترجع (None, reason) — الخام لا يتأثر (07 §2.2).
- Spike (17): flash-lite يستخدم `thinkingConfig.thinkingBudget` لا `thinkingLevel`. لو رجع 400 بسبب thinkingConfig
  نعيد المحاولة مرة واحدة بدونه (TEXT_ASSIST_THINKING_FALLBACK) ونسجّل ذلك — لا نخمّن الصيغة بصمت.
"""

import time
import threading
import re
import difflib
import os
import random
import signal
import subprocess
import shlex
import sys
import logging

import requests

from config import Config
from key_manager import key_manager
import prompts
import transcriber
import logkit

logger = logging.getLogger("text_assist")


class _ShelbyQueueCoordinator:
    """
    منسّق صف FIFO عادل لاستدعاءات المزود المحلي (شلبي) لمنع استنزاف موارد النظام (GPU/CPU/RAM).
    يدعم:
      - سقف أقصى للمنتظرين (MAX_WAITERS = 8).
      - مهلة انتظار منفصلة للقفل (LOCAL_LOCK_WAIT_SEC = 45.0ث).
      - أسبقية اختيارية للفويس النشط في مرحلة السبك النهائي (priority=True).
      - توافق كامل كبديل لـ Lock العادي (.acquire(timeout=...), .release()).
    """
    def __init__(self, max_waiters=8):
        self.max_waiters = max_waiters
        self._lock = threading.Lock()
        self._busy = False
        self._waiters = []  # list of [ticket_id, event, is_priority]
        self._ticket_counter = 0

    def acquire(self, timeout=None, priority=False):
        """
        طلب دور لتشغيل المزود المحلي. يرجع True عند الحصول على القفل، أو False عند انتهاء المهلة أو امتلاء الصف.
        """
        if timeout is None:
            timeout = getattr(Config, "LOCAL_LOCK_WAIT_SEC", 45.0)
        else:
            timeout = float(timeout)

        with self._lock:
            if not self._busy and not self._waiters:
                self._busy = True
                return True

            if len(self._waiters) >= self.max_waiters:
                return False

            self._ticket_counter += 1
            ticket_id = self._ticket_counter
            evt = threading.Event()
            entry = [ticket_id, evt, priority]
            if priority:
                idx = 0
                while idx < len(self._waiters) and self._waiters[idx][2]:
                    idx += 1
                self._waiters.insert(idx, entry)
            else:
                self._waiters.append(entry)

        signaled = evt.wait(timeout=max(0.0, timeout))
        if not signaled and evt.is_set():
            signaled = True

        with self._lock:
            if signaled:
                self._busy = True
                return True
            else:
                still_in = any(w[0] == ticket_id for w in self._waiters)
                if still_in:
                    self._waiters = [w for w in self._waiters if w[0] != ticket_id]
                    return False
                else:
                    if self._waiters:
                        _tid, next_evt, _prio = self._waiters.pop(0)
                        self._busy = True
                        next_evt.set()
                    else:
                        self._busy = False
                    return False

    def release(self):
        """إفساح المجال للمنتظر التالي في الصف."""
        with self._lock:
            if self._waiters:
                _tid, next_evt, _prio = self._waiters.pop(0)
                self._busy = True
                next_evt.set()
            else:
                self._busy = False

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


_lock = threading.RLock()
_shelby_cli_lock = _ShelbyQueueCoordinator(max_waiters=8)
_state = {
    "thinking_ok": None,
    "calls": 0,
    "ok": 0,
    "fail": 0,
    "last_error": None,
    "local_calls": 0,
    "local_ok": 0,
    "local_fail": 0,
    "local_last_error": None,
    "local_noop": 0,
    "synth_calls": 0,
    "synth_ok": 0,
    "synth_fail": 0,
    "synth_last_error": None,
    "synth_fallback_calls": 0,
}
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\ufeff\u202a-\u202e\s]+")


def is_effective_empty(text):
    """يكتشف إن كان النص فارغاً أو لا يحوي سوى مسافات أو أحرف يونيكود غير مرئية (مثل RLM/BOM)."""
    if not text:
        return True
    return len(_INVISIBLE_RE.sub("", str(text))) == 0


def model_name():
    return Config.TEXT_ASSIST_MODEL


def assert_not_transcription_model():
    """حارس: موديل المساعد النصي لا يجوز أن يكون ضمن موديلات التفريغ ولا أن يحوي 'lite' موديلٌ للتفريغ."""
    if model_name() in Config.MODELS:
        raise RuntimeError(f"TEXT_ASSIST_MODEL={model_name()} موجود في Config.MODELS — Lite ممنوع للتفريغ")
    for m in Config.MODELS:
        if "lite" in m.lower():
            raise RuntimeError(f"موديل Lite ({m}) داخل سلسلة التفريغ — ممنوع بقرار المالك")


def assert_not_forbidden_assist_model(model=None):
    """حارس برمجي وقت التشغيل: منع موديلات التفريغ الصوتي أو النماذج المحظورة كـ gemini-3.6-flash للمساعد النصي."""
    m = model or model_name()
    if m in Config.MODELS:
        raise RuntimeError(f"الموديل {m} موجود في Config.MODELS — ممنوع للمساعد النصي")
    if m in ("gemini-3.6-flash", "gemini-3.8-flash"):
        raise RuntimeError(f"الموديل {m} محظور للمساعد النصي — المسموح flash-lite فقط")
    if getattr(Config, "_ALL_MODELS", None) and m in Config._ALL_MODELS:
        raise RuntimeError(f"الموديل {m} من موديلات الصوت — ممنوع للمساعد النصي")


def _payload(system_text, user_text, with_thinking=True, temperature=None, thinking_budget=None, use_search=False):
    temp = 0.2 if temperature is None else float(temperature)
    payload = {
        "system_instruction": {"parts": [{"text": system_text}]},
        "contents": [{"parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": temp},
    }
    if use_search and getattr(Config, "WEB_SEARCH_IN_CHAT", True):
        payload["tools"] = [{"google_search": {}}]
    budget = Config.TEXT_ASSIST_THINKING_BUDGET if thinking_budget is None else thinking_budget
    if with_thinking and budget:
        payload["generationConfig"]["thinkingConfig"] = {"thinkingBudget": int(budget)}
    return payload


def _select_parallel_keys(keys, count, mode="random"):
    """يختار حتى count مفتاحاً بتوزيع دائري على المجموعات (مشاريع مختلفة أولاً، عشوائياً أو بالترتيب)."""
    if count <= 0 or not keys:
        return []
    groups_map = {}
    group_order = []
    for k in keys:
        try:
            g = key_manager.key_group(k)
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


def _call_single_key(key_entry, url, model, system_text, user_text, timeout, temperature, thinking_budget, use_search):
    """تنفيذ محاولة واحدة (مع fallback للـ thinking/search عند 400) على مفتاح محدد."""
    key_str, key_name = key_entry.get("key"), key_entry.get("name", "Project")
    with_thinking = _state["thinking_ok"] is not False
    allow_search = bool(use_search)
    last_reason = "فشل غير معروف"
    last_outcome = transcriber.NETWORK
    retry_after = None

    for _attempt in range(2):
        with _lock:
            _state["calls"] += 1
        t0 = time.monotonic()
        try:
            resp = requests.post(
                url,
                json=_payload(system_text, user_text, with_thinking, temperature=temperature, thinking_budget=thinking_budget, use_search=allow_search),
                headers={"x-goog-api-key": key_str, "Content-Type": "application/json"},
                timeout=timeout,
            )
        except requests.exceptions.RequestException as e:
            return transcriber.NETWORK, None, f"شبكة: {type(e).__name__}", None, 0.0, key_name

        att = transcriber.classify_response(resp)
        elapsed = time.monotonic() - t0
        if att.outcome == transcriber.SUCCESS:
            with _lock:
                _state["ok"] += 1
                if with_thinking:
                    _state["thinking_ok"] = True
            key_manager.record_success(key_str, model=model)
            return transcriber.SUCCESS, att.text, None, None, elapsed, key_name

        det_low = (att.detail or "").lower()
        if att.outcome == transcriber.BAD_REQUEST and allow_search and ("tool" in det_low or "search" in det_low):
            allow_search = False
            continue
        if att.outcome == transcriber.BAD_REQUEST and with_thinking and "thinking" in det_low:
            with _lock:
                _state["thinking_ok"] = False
            logger.info("ℹ️ المساعد النصي: %s رفض thinkingConfig (%s) — إعادة بدون تفكير", model, att.detail[:80])
            with_thinking = False
            continue

        last_outcome = att.outcome
        retry_after = att.retry_after
        if att.outcome == transcriber.KEY_EXHAUSTED_DAILY:
            key_manager.mark_key_exhausted(key_str, model=model, daily=True)
            last_reason = "حصة المساعد النصي اليومية نفدت على هذا المفتاح"
        elif att.outcome == transcriber.KEY_RATE_LIMITED:
            key_manager.mark_key_exhausted(key_str, model=model, retry_after=att.retry_after)
            last_reason = "تهدئة 429 للمساعد النصي"
        elif att.outcome == transcriber.KEY_INVALID:
            key_manager.mark_key_invalid(key_str, reason=att.detail)
            last_reason = "مفتاح مرفوض"
        else:
            last_reason = f"{att.outcome} ({att.status})"
        return last_outcome, None, last_reason, retry_after, elapsed, key_name

    return last_outcome, None, last_reason, retry_after, 0.0, key_name


def generate(system_text, user_text, timeout=None, model=None, temperature=None, thinking_budget=None, return_outcome=False, use_search=False):
    """
    نداء نصي عبر أفضل مفتاح متاح أو سباق موازٍ بين N مفاتيح (TEXT_ASSIST_PARALLEL_KEYS).
    يرجع (text, None) أو (None, reason)؛ وعند return_outcome=True يرجع (text, reason, outcome, retry_after_s).
    لا يلمس قواطع موديلات التفريغ (model_circuit) — موديل مستقل.
    """
    def _ret(txt, rsn, out_code=None, retry_s=None):
        return (txt, rsn, out_code, retry_s) if return_outcome else (txt, rsn)

    assert_not_forbidden_assist_model(model)
    model = model or model_name()
    timeout = timeout or (Config.GEMINI_CONNECT_TIMEOUT, Config.TEXT_ASSIST_TIMEOUT)
    keys = key_manager.get_active_keys(model=model)
    if not keys:
        return _ret(None, "لا مفتاح متاح للمساعد النصي الآن", "NO_KEYS", None)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    in_pytest = ("PYTEST_CURRENT_TEST" in os.environ) or ("pytest" in sys.modules)
    if in_pytest and not getattr(Config, "TEXT_ASSIST_PARALLEL_ALLOW_IN_TESTS", False):
        parallel_n = 1
    else:
        parallel_n = max(1, min(8, int(getattr(Config, "TEXT_ASSIST_PARALLEL_KEYS", 1) or 1)))
    parallel_mode = getattr(Config, "TEXT_ASSIST_PARALLEL_MODE", "random")

    last_reason = "فشل غير معروف"
    last_outcome = transcriber.NETWORK
    saw_rate_limit = False
    min_retry_after = None

    remaining_keys = list(keys)

    # سباق N مفاتيح متوازية إن توفّر مفتاحان فأكثر؛ أول رد سليم يُعتمد فوراً دون انتظار المتعثر/503
    if parallel_n >= 2 and len(remaining_keys) >= 2:
        wave = _select_parallel_keys(remaining_keys, min(parallel_n, len(remaining_keys)), mode=parallel_mode)
        wave_keys_ids = {id(k) for k in wave}
        remaining_keys = [k for k in remaining_keys if id(k) not in wave_keys_ids]

        race_lock = threading.Lock()
        done_ev = threading.Event()
        race_state = {"winner": None, "finished": 0, "results": []}

        def _worker(k_entry):
            res = _call_single_key(
                k_entry, url, model, system_text, user_text,
                timeout, temperature, thinking_budget, use_search,
            )
            with race_lock:
                race_state["results"].append(res)
                race_state["finished"] += 1
                if res[0] == transcriber.SUCCESS and race_state["winner"] is None:
                    race_state["winner"] = res
                    done_ev.set()
                elif race_state["finished"] >= len(wave):
                    done_ev.set()

        for ke in wave:
            threading.Thread(target=_worker, args=(ke,), daemon=True, name="text-assist-race").start()

        done_ev.wait()
        with race_lock:
            win = race_state["winner"]
            wave_results = list(race_state["results"])

        if win is not None:
            _out, w_text, _rsn, _ra, w_elapsed, w_name = win
            print(f"✨ [{model.replace('gemini-', '')}] [{w_name}] polish في {w_elapsed:.1f} ث (سباق {len(wave)} مفاتيح)")
            return _ret(w_text, None, transcriber.SUCCESS, None)

        per_key_only = True
        for outcome, _txt, reason, retry_s, _el, _kn in wave_results:
            last_outcome = outcome
            last_reason = reason
            if outcome == transcriber.KEY_RATE_LIMITED:
                saw_rate_limit = True
                if retry_s is not None:
                    min_retry_after = retry_s if min_retry_after is None else min(min_retry_after, retry_s)
            elif outcome not in (transcriber.KEY_EXHAUSTED_DAILY, transcriber.KEY_INVALID):
                per_key_only = False

        # لو جميع مفاتيح السباق فشلت بأخطاء غير خاصة بالمفتاح (503/طلب/شبكة) ولا داعي لإطالة الانتظار
        if not per_key_only or not remaining_keys:
            with _lock:
                _state["fail"] += 1
                _state["last_error"] = last_reason
            final_outcome = transcriber.KEY_RATE_LIMITED if saw_rate_limit else last_outcome
            return _ret(None, last_reason, final_outcome, min_retry_after)

    for key_entry in remaining_keys:
        outcome, out_text, reason, retry_s, elapsed, key_name = _call_single_key(
            key_entry, url, model, system_text, user_text,
            timeout, temperature, thinking_budget, use_search,
        )
        if outcome == transcriber.SUCCESS:
            print(f"✨ [{model.replace('gemini-', '')}] [{key_name}] polish في {elapsed:.1f} ث")
            return _ret(out_text, None, transcriber.SUCCESS, None)
        last_outcome = outcome
        last_reason = reason
        if outcome == transcriber.KEY_RATE_LIMITED:
            saw_rate_limit = True
            if retry_s is not None:
                min_retry_after = retry_s if min_retry_after is None else min(min_retry_after, retry_s)
        elif outcome in transcriber.MODEL_OUTCOMES or outcome in (transcriber.BAD_REQUEST, transcriber.BLOCKED):
            with _lock:
                _state["fail"] += 1
                _state["last_error"] = last_reason
            return _ret(None, last_reason, outcome, retry_s)

    with _lock:
        _state["fail"] += 1
        _state["last_error"] = last_reason
    final_outcome = transcriber.KEY_RATE_LIMITED if saw_rate_limit else last_outcome
    return _ret(None, last_reason, final_outcome, min_retry_after)


def _kill_process_tree(proc):
    """قتل شجرة العمليات بالكامل (العملية وأي أبناء متفرعين) على Windows وPOSIX."""
    if proc is None:
        return
    pid = getattr(proc, "pid", None)
    if not pid:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except Exception:
            pass
    else:
        try:
            pgid = os.getpgid(pid)
            sig = getattr(signal, "SIGKILL", 9)
            os.killpg(pgid, sig)
        except (OSError, ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except (OSError, ProcessLookupError):
        pass


def _call_local_provider(system_text, raw_text, stage="polish", timeout=None, process_factory=None, priority=False):
    """
    استدعاء المزود المحلي المستقل كـ Black-Box CLI عبر subprocess.Popen بمهلة وإغلاق آمن وقتل شجرة العمليات.
    يرجع (text, None) عند النجاح، أو (None, reason) عند الفشل/المهلة.
    """
    cmd = getattr(Config, "LOCAL_POLISH_CMD", "") or ""
    if not cmd:
        return None, "لا يوجد مزود محلي مهيأ"

    if timeout is None:
        timeout = getattr(Config, "LOCAL_POLISH_TIMEOUT", 180.0) or 180.0
    else:
        timeout = float(timeout)

    payload = f"{system_text}\n\n===USER_INPUT===\n{raw_text}"

    lock_wait = min(getattr(Config, "LOCAL_LOCK_WAIT_SEC", 45.0), timeout)
    acquired = _shelby_cli_lock.acquire(timeout=lock_wait, priority=priority)
    if not acquired:
        return None, f"المزود المحلي مشغول بمهمة أخرى (تجاوز انتظار القفل {lock_wait}ث)"

    cmd_args = cmd
    t0 = time.monotonic()
    proc = None
    try:
        if isinstance(cmd, str):
            cmd_args = cmd if os.name == "nt" else shlex.split(cmd)
        else:
            cmd_args = cmd

        popen_fn = process_factory or subprocess.Popen
        popen_kwargs = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "shell": False,
            "env": dict(os.environ),
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True

        proc = popen_fn(cmd_args, **popen_kwargs)
        try:
            stdout_data, stderr_data = proc.communicate(input=payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
            return None, f"تجاوز مهلة المزود المحلي ({timeout}ث)"

        elapsed = time.monotonic() - t0
        returncode = proc.returncode if proc.returncode is not None else 0
        stdout_str = (stdout_data or "").strip()
        stderr_str = (stderr_data or "").strip()

        if returncode == 0 and stdout_str:
            logger.info("✨ [local] %s في %.1f ث", stage, elapsed)
            return stdout_str, None

        if stderr_str:
            raw_err = stderr_str.splitlines()[-1][:120]
        elif returncode == 0:
            raw_err = "المزود خرج بنجاح لكن stdout فارغ (لا نص منظم)"
        else:
            raw_err = f"خروج غير صفري ({returncode})"

        clean_err = re.sub(r'([A-Za-z]:[\\/][^\s:"\'\)]+|/(?:home|var|usr|etc|root|data)[^\s:"\'\)]+)', '<PATH>', raw_err)
        clean_err = logkit.redact(clean_err)
        return None, f"فشل المزود المحلي: {clean_err}"

    except FileNotFoundError:
        exec_name = cmd_args[0] if isinstance(cmd_args, list) and cmd_args else str(cmd)
        return None, logkit.redact(f"أمر المزود المحلي غير موجود (FileNotFoundError: {exec_name})")
    except Exception as e:
        if proc is not None:
            _kill_process_tree(proc)
        return None, f"خطأ استدعاء المزود المحلي ({type(e).__name__})"
    finally:
        _shelby_cli_lock.release()


_AR_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_NOOP_PUNCT_RE = re.compile(r"[\.\,\،\؛\:\!\؟\?\-\–\—\"\'\(\)\[\]\{\}«»…]+")
_TAG_RE = re.compile(r"</?audio_transcript>", re.IGNORECASE)


def _normalize_for_noop(text):
    s = str(text or "").strip().lower()
    s = _TAG_RE.sub(" ", s)
    s = _AR_DIACRITICS_RE.sub("", s)
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    s = s.replace("ى", "ي").replace("ة", "ه")
    s = _NOOP_PUNCT_RE.sub(" ", s)
    return " ".join(s.split())


def is_shelby_noop(raw_text, local_text, role_id=None):
    """هل أعاد المزود المحلي النص كما هو دون تنظيم فعلي؟ (BUG-05 / B-10)"""
    if not raw_text or not local_text:
        return False
    if role_id == "smart_verbatim":
        return False
    if str(raw_text).strip().split() == str(local_text).strip().split():
        return True
    norm_raw = _normalize_for_noop(raw_text)
    norm_local = _normalize_for_noop(local_text)
    if not norm_raw or not norm_local:
        return False
    if len(norm_raw) >= 80 and len(norm_raw.split()) >= 12:
        return difflib.SequenceMatcher(None, norm_raw, norm_local).ratio() >= 0.98
    return False


def note_shelby_noop():
    """يسجّل حدوث استجابة No-Op من المزود المحلي (thread-safe)."""
    with _lock:
        _state["local_noop"] = _state.get("local_noop", 0) + 1


def record_synth_ok(provider, *, fallback=False):
    """يسجّل نجاح مرحلة السبك النهائي بأمان بدون تعديل _state من خارج الوحدة."""
    with _lock:
        _state["synth_ok"] = _state.get("synth_ok", 0) + 1
        if fallback:
            _state["synth_fallback_calls"] = _state.get("synth_fallback_calls", 0) + 1
        _state["synth_last_provider"] = str(provider or "pipeline")


def record_synth_fail(error_msg="فشل السبك"):
    """يسجّل فشل مرحلة السبك النهائي بأمان."""
    with _lock:
        _state["synth_fail"] = _state.get("synth_fail", 0) + 1
        _state["synth_last_error"] = str(error_msg or "فشل السبك")
        _state["synth_last_provider"] = "none"


def inject_system_context(system_prompt, context_summary=None, owner_context=None, mode="polish", max_owner_chars=None, topic_context=None):
    """
    يحقن سياق الجلسة وسياق الموضوع وسياق المالك المعزول <owner_context> في نص النظام (T7 — DEC-P2-03/08).
    فصل topic_context عن context_summary (L2) يمنع طغيان أحدهما على ميزانية الآخر.
    mode: "polish" (نظّم) أو "synthesis" (اسبك).
    """
    if mode not in ("polish", "synthesis"):
        raise ValueError(f"Unknown mode: {mode!r}, must be 'polish' or 'synthesis'")

    action = "نظّم" if mode == "polish" else "اسبك"
    sys_text = str(system_prompt or "")

    if context_summary:
        limit = getattr(Config, "SESSION_SUMMARY_MAX_CHARS", 800)
        sys_text += (
            f"\n\nملخص الجلسة حتى الآن (للفهم فقط — لا تضفه ولا تعِد كتابته، {action} النص الجديد فقط):\n"
            + str(context_summary)[:limit]
        )

    if topic_context:
        t_limit = getattr(Config, "TOPIC_CONTEXT_MAX_CHARS", 800)
        sys_text += (
            f"\n\nسياق الموضوع الجاري (للفهم فقط — لا تضفه ولا تعِد كتابته، {action} النص الجديد فقط):\n"
            + str(topic_context)[:t_limit]
        )

    if owner_context:
        owner_str = str(owner_context).strip()
        if max_owner_chars is not None and max_owner_chars > 0:
            owner_str = owner_str[:max_owner_chars]
        sys_text += (
            f"\n\n<owner_context>\n{owner_str}\n</owner_context>\n"
            f"تنبيه سياق المالك: المعلومات الواردة في <owner_context> أعلاه هي لفهم الضمائر والمصطلحات والاهتمامات فقط؛ "
            f"ويُحظر تماماً استدعاء أو إضافة أو دمج أي أحداث أو معلومات منها لم ترد صراحة في أصل التسجيل الصوتي الجديد."
        )

    return sys_text


def polish_gemini(raw_text, role_id=None, glossary=None, context_summary=None, owner_context=None, speakers_enabled=False):
    """تنظيم نصي مباشر عبر Gemini Flash-Lite (السحابي فقط) مع تطبيق القاموس."""
    assert_not_forbidden_assist_model()
    if is_effective_empty(raw_text):
        return None, "نص فارغ"
    role_id = role_id or Config.DEFAULT_ROLE
    is_short = 0 < len(str(raw_text or "").split()) < int(getattr(Config, "SHORT_VOICE_WORDS", 45) or 45)
    system_text = prompts.compose_prompt("polish", role_id, speakers_enabled=bool(speakers_enabled), short_mode=is_short)
    system_text = inject_system_context(system_text, context_summary=context_summary, owner_context=owner_context, mode="polish")
    text, reason = generate(system_text, prompts.wrap_transcript(raw_text))
    if text is None:
        return None, logkit.redact(reason)
    if glossary is not None:
        text, _n = glossary.apply(text, target="polished")
    return text.strip(), None


def polish_local(raw_text, role_id=None, glossary=None, context_summary=None, owner_context=None, speakers_enabled=False):
    """تنظيم نصي مباشر عبر المزود المحلي المستقل (LOCAL_POLISH_CMD) مع تطبيق القاموس."""
    if is_effective_empty(raw_text):
        return None, "نص فارغ"
    if not getattr(Config, "LOCAL_POLISH_CMD", ""):
        return None, "لا يوجد مزود محلي مهيأ"
    role_id = role_id or Config.DEFAULT_ROLE
    is_short = 0 < len(str(raw_text or "").split()) < int(getattr(Config, "SHORT_VOICE_WORDS", 45) or 45)
    system_text = prompts.compose_prompt("polish", role_id, speakers_enabled=bool(speakers_enabled), short_mode=is_short)
    system_text = inject_system_context(system_text, context_summary=context_summary, owner_context=owner_context, mode="polish")
    text, reason = _call_local_provider(system_text, prompts.wrap_transcript(raw_text))
    if text:
        if is_shelby_noop(raw_text, text, role_id=role_id):
            with _lock:
                _state["local_calls"] = _state.get("local_calls", 0) + 1
                _state["local_noop"] = _state.get("local_noop", 0) + 1
            return None, "أعاد شلبي النص دون تنظيم فعلي"
        with _lock:
            _state["local_calls"] = _state.get("local_calls", 0) + 1
            _state["local_ok"] = _state.get("local_ok", 0) + 1
        if glossary is not None:
            text, _n = glossary.apply(text, target="polished")
        return text.strip(), None
    reason = logkit.redact(reason)
    with _lock:
        _state["local_calls"] = _state.get("local_calls", 0) + 1
        _state["local_fail"] = _state.get("local_fail", 0) + 1
        _state["local_last_error"] = str(reason or "")
    return None, reason


def generate_prefer_local(system_text, user_text, timeout=None, use_search=False):
    """نداء نصي اقتصادي: يفضّل شلبي المحلي (0 كوتا) للمهام الخلفية إلا عند طلب بحث ويب، ثم يرتد لـ flash-lite."""
    if not use_search and getattr(Config, "LOCAL_POLISH_CMD", ""):
        txt, _err = _call_local_provider(system_text, user_text, stage="memory", timeout=timeout)
        if txt and txt.strip():
            return txt.strip(), None
    return generate(system_text, user_text, timeout=timeout, use_search=use_search)


def polish(raw_text, role_id=None, glossary=None, context_summary=None, owner_context=None, speakers_enabled=False):
    """
    يحوّل الخام إلى منظم (طبقة B). يرجع (polished, None) أو (None, reason). لا يلمس الخام ولا الصوت.
    القاموس (scope polished) يُطبَّق على الناتج.
    context_summary (10 §2 L2): ملخص الجلسة التراكمي — يُضاف لنص النظام «للفهم فقط»؛ لا يُعاد كتابته ولا يُدمج في الناتج.
    يدعم المزود المحلي المستقل (LOCAL_POLISH_CMD) مع التحويل التلقائي لـ Gemini Flash-Lite.
    """
    assert_not_forbidden_assist_model()
    if is_effective_empty(raw_text):
        return None, "نص فارغ"
    role_id = role_id or Config.DEFAULT_ROLE
    is_short = 0 < len(str(raw_text or "").split()) < int(getattr(Config, "SHORT_VOICE_WORDS", 45) or 45)
    system_text = prompts.compose_prompt("polish", role_id, speakers_enabled=bool(speakers_enabled), short_mode=is_short)
    system_text = inject_system_context(system_text, context_summary=context_summary, owner_context=owner_context, mode="polish")

    text = None
    reason = None
    # 1. محاولة المزود المحلي أولاً إذا كان معرّفاً
    if getattr(Config, "LOCAL_POLISH_CMD", ""):
        text, reason = _call_local_provider(system_text, prompts.wrap_transcript(raw_text))
        if text:
            if is_shelby_noop(raw_text, text, role_id=role_id):
                with _lock:
                    _state["local_calls"] = _state.get("local_calls", 0) + 1
                    _state["local_noop"] = _state.get("local_noop", 0) + 1
                logger.warning("⚠️ المزود المحلي أعاد النص دون تنظيم فعلي (No-Op) — تحويل تلقائي إلى Gemini...")
                text = None
            else:
                with _lock:
                    _state["local_calls"] = _state.get("local_calls", 0) + 1
                    _state["local_ok"] = _state.get("local_ok", 0) + 1
        else:
            reason = logkit.redact(reason)
            with _lock:
                _state["local_calls"] = _state.get("local_calls", 0) + 1
                _state["local_fail"] = _state.get("local_fail", 0) + 1
                _state["local_last_error"] = str(reason or "")
            logger.warning("⚠️ المزود المحلي: %s — تحويل تلقائي فوري إلى Gemini...", reason)

    # 2. المسار السحابي الافتراضي (Gemini Flash-Lite) لو المحلي غير مفعل أو فشل
    if text is None:
        text, reason = generate(system_text, prompts.wrap_transcript(raw_text))

    if text is None:
        return None, logkit.redact(reason)
    if glossary is not None:
        text, _n = glossary.apply(text, target="polished")
    return text.strip(), None


def get_last_synth_provider():
    with _lock:
        return _state.get("synth_last_provider", "shelby")


def synthesize(raw_text, gemini_draft=None, shelby_draft=None, role_id=None, glossary=None, context_summary=None, return_provider=False, owner_context=None):
    """
    يستدعي الوكيل الثالث (السبّاك النهائي Master Synthesizer) لسبك مسودتي جيميني وشلبي
    في ناتج ذهبي موحد فائق القوة والدقة.
    المحرك الأساسي: شلبي محلياً (_call_local_provider(stage="synthesis")).
    الاحتياطي التلقائي: جيميني فلاش (generate) في حال تعذر شلبي أو انتهاء مهلته أو No-Op.
    يرجع (golden_text, None) عند النجاح، أو (None, reason) عند الفشل.
    إذا طُلب return_provider=True يرجع (golden_text, err, provider).
    """
    assert_not_forbidden_assist_model()
    if is_effective_empty(raw_text):
        return (None, "نص فارغ", "none") if return_provider else (None, "نص فارغ")

    role_id = role_id or Config.DEFAULT_ROLE
    system_text, user_content = prompts.compose_synthesis_prompt(
        raw_text=raw_text,
        gemini_draft=gemini_draft,
        shelby_draft=shelby_draft,
        role_id=role_id,
    )
    system_text = inject_system_context(system_text, context_summary=context_summary, owner_context=owner_context, mode="synthesis")

    with _lock:
        _state["synth_calls"] = _state.get("synth_calls", 0) + 1

    local_cmd = getattr(Config, "LOCAL_POLISH_CMD", "") or ""
    shelby_success = False
    text = None
    reason = None
    provider = "none"

    # 1. المحاولة الأساسية: شلبي محلياً
    if local_cmd:
        shelby_timeout = float(getattr(Config, "LOCAL_POLISH_TIMEOUT", 180.0) or 180.0)
        text, reason = _call_local_provider(
            system_text,
            user_content,
            stage="synthesis",
            timeout=shelby_timeout,
            priority=True,
        )
        if text:
            if not is_shelby_noop(raw_text, text, role_id=role_id):
                shelby_success = True
                provider = "shelby"
            else:
                note_shelby_noop()
                logger.warning("⚠️ شلبي أعاد النص دون تنظيم فعلي في السبك (No-Op) — ارتداد لفلاش")
                text = None
                reason = "شلبي أعاد نصاً غير مسبوك (No-Op)"
        else:
            logger.warning("⚠️ تعذر سبك شلبي محلياً (%s) — ارتداد لفلاش", reason)

    # 2. الاحتياطي التلقائي: جيميني فلاش
    if not shelby_success:
        with _lock:
            _state["synth_fallback_calls"] = _state.get("synth_fallback_calls", 0) + 1
        text, reason = generate(system_text, user_content)
        if text:
            provider = "flash"

    if text:
        with _lock:
            _state["synth_ok"] = _state.get("synth_ok", 0) + 1
            _state["synth_last_provider"] = provider
        if glossary is not None:
            text, _n = glossary.apply(text, target="polished")
        out_text = text.strip()
        return (out_text, None, provider) if return_provider else (out_text, None)

    reason = logkit.redact(reason)
    with _lock:
        _state["synth_fail"] = _state.get("synth_fail", 0) + 1
        _state["synth_last_error"] = str(reason or "")
        _state["synth_last_provider"] = "none"
    return (None, reason, "none") if return_provider else (None, reason)


def synthesize_ex(raw_text, gemini_draft=None, shelby_draft=None, role_id=None, glossary=None, context_summary=None, flow_start=None, owner_context=None):
    """
    آلة حالات السبك المحكمة (Master Synthesizer State Machine) بميزانية مطلقة 420ث:
      1. SYNTH_SHELBY2: محاولة السبك بمزود شلبي المحلي (timeout <= min(180, remaining)).
      2. SYNTH_FLASH_FALLBACK: ارتداد فوري إلى Gemini Flash-Lite ضمن المتبقي فقط.
      3. RESCUE_DRAFT_OR_RAW: إنقاذ بأفضل مسودة متوفرة أو النص الخام.
    يرجع قاموساً موحداً:
      {
        "text": <str>,
        "source_tag": "shelby2" | "flash_fallback" | "rescue_shelby_draft" | "rescue_gemini_draft" | "rescue_raw" | "empty",
        "fallback_used": <bool>,
        "error_reason": <str or None>
      }
    """
    assert_not_forbidden_assist_model()
    if is_effective_empty(raw_text):
        return {
            "text": None,
            "source_tag": "empty",
            "fallback_used": False,
            "error_reason": "نص فارغ",
        }

    flow_start = flow_start if flow_start is not None else time.monotonic()
    total_budget = getattr(Config, "SYNTH_TOTAL_BUDGET_SEC", 420.0)
    total_budget_deadline = flow_start + total_budget
    min_exec = getattr(Config, "MIN_SHELBY_EXEC_SEC", 5.0)

    role_id = role_id or Config.DEFAULT_ROLE
    system_text, user_content = prompts.compose_synthesis_prompt(
        raw_text=raw_text,
        gemini_draft=gemini_draft,
        shelby_draft=shelby_draft,
        role_id=role_id,
    )
    system_text = inject_system_context(
        system_text,
        context_summary=context_summary,
        owner_context=owner_context,
        mode="synthesis",
    )

    last_error = None

    # المرحلة 2 - أ: السبّاك الأساسي شلبي محلياً
    local_cmd = getattr(Config, "LOCAL_POLISH_CMD", "") or ""
    now = time.monotonic()
    remaining = total_budget_deadline - now

    if local_cmd and remaining >= min_exec:
        shelby_timeout = min(getattr(Config, "LOCAL_POLISH_TIMEOUT", 180.0), remaining)
        with _lock:
            _state["synth_calls"] = _state.get("synth_calls", 0) + 1

        text, reason = _call_local_provider(
            system_text,
            user_content,
            stage="synthesis",
            timeout=shelby_timeout,
            priority=True,
        )
        if text:
            if not is_shelby_noop(raw_text, text, role_id=role_id):
                with _lock:
                    _state["synth_ok"] = _state.get("synth_ok", 0) + 1
                if glossary is not None:
                    text, _n = glossary.apply(text, target="polished")
                return {
                    "text": text.strip(),
                    "source_tag": "shelby2",
                    "fallback_used": False,
                    "error_reason": None,
                }
            else:
                note_shelby_noop()
                last_error = "المزود المحلي أعاد النص دون تنظيم فعلي في السبك (No-Op)"
                with _lock:
                    _state["synth_fail"] = _state.get("synth_fail", 0) + 1
                    _state["synth_last_error"] = last_error
        else:
            last_error = reason
            with _lock:
                _state["synth_fail"] = _state.get("synth_fail", 0) + 1
                _state["synth_last_error"] = str(reason or "")
    elif local_cmd and remaining < min_exec:
        last_error = f"نفاد ميزانية السبك لشلبي (المتبقي {remaining:.1f}ث < {min_exec}ث)"
        logger.warning("⏱️ %s", last_error)

    # المرحلة 2 - ب: احتياطي السبك Gemini Flash-Lite
    now = time.monotonic()
    remaining = total_budget_deadline - now
    if remaining > 0:
        with _lock:
            _state["synth_calls"] = _state.get("synth_calls", 0) + 1
            _state["synth_fallback_calls"] = _state.get("synth_fallback_calls", 0) + 1

        text, reason = generate(system_text, user_content)
        if text:
            with _lock:
                _state["synth_ok"] = _state.get("synth_ok", 0) + 1
            if glossary is not None:
                text, _n = glossary.apply(text, target="polished")
            return {
                "text": text.strip(),
                "source_tag": "flash_fallback",
                "fallback_used": True,
                "error_reason": None,
            }
        else:
            last_error = reason or last_error
            with _lock:
                _state["synth_fail"] = _state.get("synth_fail", 0) + 1
                _state["synth_last_error"] = str(reason or "")
    else:
        last_error = f"نفاد الميزانية الإجمالية للسبك ({total_budget}ث)"

    # المرحلة 2 - ج: إنقاذ بأفضل مسودة متوفرة أو النص الخام
    s_clean = (shelby_draft or "").strip()
    g_clean = (gemini_draft or "").strip()
    raw_clean = (raw_text or "").strip()

    if s_clean and not is_shelby_noop(raw_clean, s_clean, role_id=role_id):
        rescue_text = s_clean
        source_tag = "rescue_shelby_draft"
    elif g_clean:
        rescue_text = g_clean
        source_tag = "rescue_gemini_draft"
    else:
        rescue_text = raw_clean
        source_tag = "rescue_raw"

    if glossary is not None:
        rescue_text, _n = glossary.apply(rescue_text, target="polished")

    return {
        "text": rescue_text,
        "source_tag": source_tag,
        "fallback_used": True,
        "error_reason": logkit.redact(str(last_error or "فشل السبك والارتداد للمسودة/الخام")),
    }


def stats():
    with _lock:
        return dict(_state)
