# -*- coding: utf-8 -*-
"""اختبارات محرك التفريغ بـ mock لـ requests.post (P4, سلوك 429، حقول الرد)."""
import importlib
import pytest

VALID_A = "AIzaSy" + "A" * 33
VALID_B = "AIzaSy" + "B" * 33


class FakeResp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload


def ok_text(text):
    return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def ok_transcription(text):
    return FakeResp(200, {"candidates": [{"content": {"parts": [{"audioTranscription": {"text": text}}]}}]})


M1, M2, M3, M4 = "gemini-4-hydrogen", "gemini-3.6-flash", "gemini-transcribe-1", "gemini-3.5-transcribe"   # الأساسي، الاحتياطي السريع، الثالث


@pytest.fixture
def engine(fresh_env, monkeypatch):
    import model_state
    importlib.reload(model_state)
    import transcriber
    importlib.reload(transcriber)
    transcriber.key_manager = fresh_env.key_manager
    transcriber.model_circuit = model_state.model_circuit
    monkeypatch.setattr(transcriber.Config, "MODELS", [M1, M2, M3, M4])
    monkeypatch.setattr(transcriber.Config, "TRANSCRIBE_RACE_MODE", "parallel_same", raising=False)
    transcriber.clear_hydrogen_slowdown()
    monkeypatch.setattr(transcriber.time, "sleep", lambda s: None)   # لا انتظار حقيقي في الاختبارات
    return transcriber


def _key_of(call):
    h = call["headers"].get("x-goog-api-key")
    if h:
        return h
    return call["url"].split("key=")[1] if "key=" in call["url"] else ""


def _install_post(monkeypatch, engine, handler):
    calls = []

    def fake_post(url, json=None, timeout=None, headers=None):
        call = {"url": url, "headers": headers or {}, "timeout": timeout, "json": json}
        calls.append(call)
        r = handler(call)
        if isinstance(r, BaseException):
            raise r
        return r

    monkeypatch.setattr(engine.requests, "post", fake_post)
    return calls


def test_success_first_model(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("  مرحبا  "))
    text, model, name = engine.transcribe_audio_bytes(b"abc", "audio/ogg")
    assert (text, model, name) == ("مرحبا", M1, "A")
    assert len(calls) == 1
    assert engine.key_manager.data["keys"][0]["success_count"] == 1


def test_audio_transcription_field_supported(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    _install_post(monkeypatch, engine, lambda c: ok_transcription("نص"))
    text, _, _ = engine.transcribe_audio_bytes(b"abc")
    assert text == "نص"


def test_429_rotates_to_next_key(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    _install_post(monkeypatch, engine,
                  lambda c: FakeResp(429) if _key_of(c) == VALID_A else ok_text("ok"))
    text, model, name = engine.transcribe_audio_bytes(b"abc")
    assert text == "ok" and name == "B"
    # بعد المرحلة 2: يُقفل الموديل فقط على المفتاح A، والمفتاح يبقى نشطاً للموديلات الأخرى
    k_a = engine.key_manager.data["keys"][0]
    assert M1 in k_a.get("exhausted_models", {})
    assert k_a["status"] == "active"


def test_no_keys_raises(engine):
    with pytest.raises(RuntimeError):
        engine.transcribe_audio_bytes(b"abc")


def test_empty_audio_raises(engine):
    engine.key_manager.add_key(VALID_A)
    with pytest.raises(ValueError):
        engine.transcribe_audio_bytes(b"")


def test_all_fail_raises_with_last_error(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A)
    _install_post(monkeypatch, engine, lambda c: FakeResp(500, text="boom"))
    with pytest.raises(RuntimeError) as ei:
        engine.transcribe_audio_bytes(b"abc")
    assert "500" in str(ei.value)


def test_api_key_not_in_url(engine, monkeypatch):
    """P4: المفتاح يجب أن يُرسل في Header وليس في الـ URL."""
    engine.key_manager.add_key(VALID_A)
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("x"))
    engine.transcribe_audio_bytes(b"abc")
    assert VALID_A not in calls[0]["url"], "API key leaked into URL query string"
    assert calls[0]["headers"].get("x-goog-api-key") == VALID_A


# ---------- المرحلة 2 ----------

def test_429_on_one_model_falls_through_to_next_model_same_key(engine, monkeypatch):
    """P15: 429 على الأساسي → نفس المفتاح يُجرَّب على الاحتياطي بدل قفله بالكامل."""
    engine.key_manager.add_key(VALID_A, "A")
    def handler(c):
        return FakeResp(429) if M1 in c["url"] else ok_text("ok")
    calls = _install_post(monkeypatch, engine, handler)
    text, model, name = engine.transcribe_audio_bytes(b"abc")
    assert (text, model, name) == ("ok", M2, "A")
    assert len(calls) == 2
    k = engine.key_manager.data["keys"][0]
    assert M1 in k["exhausted_models"] and k["status"] == "active"


def test_all_exhausted_gives_clear_message_without_requests(engine, monkeypatch):
    """P14: لا طلبات شبكة لما كل المفاتيح مقفولة — رسالة واضحة بالوقت."""
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.mark_key_exhausted(VALID_A)
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("x"))
    with pytest.raises(RuntimeError) as ei:
        engine.transcribe_audio_bytes(b"abc")
    assert calls == []
    assert "دقيقة" in str(ei.value)


def test_retry_delay_parsed_from_google_body(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    body = {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}]}}
    r429 = FakeResp(429, body)
    r429.headers = {}
    _install_post(monkeypatch, engine, lambda c: r429 if M1 in c["url"] else ok_text("ok"))
    engine.transcribe_audio_bytes(b"abc")
    until = engine.key_manager.data["keys"][0]["exhausted_models"][M1]
    import time as _t
    assert 0 < until - _t.time() <= 38


def test_daily_usage_recorded_on_success(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    _install_post(monkeypatch, engine, lambda c: ok_text("ok"))
    engine.transcribe_audio_bytes(b"abc")
    k = engine.key_manager.data["keys"][0]
    assert sum(v.get(M1, 0) for v in k["daily_usage"].values()) == 1


# ---------- المرحلة 3: payload اختياري ----------

def test_default_payload_keeps_prompt_as_text_part(engine, monkeypatch):
    monkeypatch.setattr(engine.Config, "USE_SYSTEM_INSTRUCTION", False)
    monkeypatch.setattr(engine.Config, "TEMPERATURE", None)
    p = engine._build_payload("QUJD", "audio/ogg")
    assert "system_instruction" not in p and "generationConfig" not in p
    # المرحلة 3: طبقة A = SYSTEM_PROMPT + (سطر الدور + تلميح القاموس) — تبدأ دائماً بالقواعد الأساسية
    assert p["contents"][0]["parts"][1]["text"] == engine.transcription_prompt()
    assert p["contents"][0]["parts"][1]["text"].startswith(engine.Config.SYSTEM_PROMPT)


def test_optional_system_instruction_and_temperature(engine, monkeypatch):
    monkeypatch.setattr(engine.Config, "USE_SYSTEM_INSTRUCTION", True)
    monkeypatch.setattr(engine.Config, "TEMPERATURE", 0.0)
    p = engine._build_payload("QUJD", "audio/ogg")
    assert p["system_instruction"]["parts"][0]["text"] == engine.transcription_prompt()
    assert p["generationConfig"] == {"temperature": 0.0}
    assert p["contents"][0]["parts"][0]["inline_data"]["mime_type"] == "audio/ogg"


# ======================================================================
# حادثة 01 — Failover سريع: تصنيف، قاطع الدائرة، مهلة ديناميكية، جولات محدودة
# ======================================================================
import requests as _rq


def _err(status, message="", err_status="", details=None):
    body = {"error": {"code": status, "message": message, "status": err_status}}
    if details:
        body["error"]["details"] = details
    return FakeResp(status, body)


# ---------- classify_response: صف لكل حالة في جدول 5.2 ----------
@pytest.mark.parametrize("resp,expected", [
    (ok_text("hi"), "SUCCESS"),
    (FakeResp(200, {"promptFeedback": {"blockReason": "SAFETY"}}), "BLOCKED"),
    (_err(429, "Quota exceeded for metric GenerateRequestsPerDay", "RESOURCE_EXHAUSTED"), "KEY_EXHAUSTED_DAILY"),
    (_err(429, "Resource has been exhausted (e.g. check quota).", "RESOURCE_EXHAUSTED"), "KEY_RATE_LIMITED"),
    (_err(400, "API key not valid. Please pass a valid API key.", "INVALID_ARGUMENT"), "KEY_INVALID"),
    (_err(401, "Request had invalid authentication credentials", "UNAUTHENTICATED"), "KEY_INVALID"),
    (_err(403, "Your API key was reported as leaked.", "PERMISSION_DENIED"), "KEY_INVALID"),
    (_err(400, "Unsupported MIME type: audio/x-foo", "INVALID_ARGUMENT"), "BAD_REQUEST"),
    (_err(404, "models/gemini-x is not found", "NOT_FOUND"), "MODEL_NOT_FOUND"),
    (_err(500, "Internal error", "INTERNAL"), "MODEL_DOWN"),
    (_err(503, "This model is currently experiencing high demand.", "UNAVAILABLE"), "MODEL_DOWN"),
    (_err(504, "Deadline expired", "DEADLINE_EXCEEDED"), "MODEL_DOWN"),
    (FakeResp(418, text="teapot"), "BAD_REQUEST"),
])
def test_classify_response_matrix(engine, resp, expected):
    assert engine.classify_response(resp).outcome == expected


def test_classify_block_reason_detail(engine):
    att = engine.classify_response(FakeResp(200, {"candidates": [{"finishReason": "RECITATION", "content": {"parts": []}}]}))
    assert att.outcome == "BLOCKED" and "RECITATION" in att.detail


# ---------- الحادثة نفسها: Timeout على الأساسي بمفتاحين → محاولة واحدة فقط ثم الاحتياطي ----------
def test_timeout_on_primary_does_not_try_other_keys(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    calls = _install_post(monkeypatch, engine,
                          lambda c: _rq.exceptions.ReadTimeout("slow") if M1 in c["url"] else ok_text("ok"))
    text, model, name = engine.transcribe_audio_bytes(b"abc")
    assert (text, model, name) == ("ok", M2, "A")
    urls = [c["url"] for c in calls]
    assert sum(M1 in u for u in urls) == 1, "Timeout يجب ألا يجرّب المفتاح الثاني على نفس الموديل"
    assert engine.model_circuit.is_open(M1) and engine.model_circuit.reason(M1) == "timeout"
    # المفاتيح نفسها لم تُقفل (المشكلة في الموديل)
    for k in engine.key_manager.data["keys"]:
        assert k["status"] == "active" and not k.get("exhausted_models")


def test_503_on_primary_opens_circuit_and_next_request_skips_it(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    r503 = _err(503, "high demand", "UNAVAILABLE")
    calls = _install_post(monkeypatch, engine, lambda c: r503 if M1 in c["url"] else ok_text("ok"))
    engine.transcribe_audio_bytes(b"abc")
    # Failover v2 (04 §2.1): 503 على A → قفزة لـ B (مشروع مختلف) → الكل 503 → قفل الموديل → الموديل التالي
    assert [M1 in c["url"] for c in calls] == [True, True, False]
    assert engine.model_circuit.is_open(M1)
    # الطلب التالي: لا يلمس 3.6 أصلاً
    calls.clear()
    text, model, _, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert model == M2 and all((M2 in c["url"] or c.get("json", {}).get("model") == M2) for c in calls) and len(calls) == 1
    assert info["skipped"] and "503" in info["skipped"][0]


def test_circuit_reopens_after_pause(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.model_circuit.pause(M1, 1, "503")
    engine.model_circuit._paused[M1]["until"] = 0   # انتهت المدة
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("ok"))
    _, model, _ = engine.transcribe_audio_bytes(b"abc")
    assert model == M1 and len(calls) == 1


def test_all_models_down_bounded_rounds_then_clear_message(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    sleeps = []
    monkeypatch.setattr(engine.time, "sleep", lambda s: sleeps.append(s))
    calls = _install_post(monkeypatch, engine, lambda c: _err(503, "busy", "UNAVAILABLE"))
    with pytest.raises(RuntimeError) as ei:
        engine.transcribe_audio_bytes(b"abc")
    assert len(calls) == 4
    ladder0 = engine.Config.MODEL_PAUSE_LADDER_5XX[0]
    assert len(sleeps) == 1 and ladder0 <= sleeps[0] <= ladder0 + 1, sleeps
    assert isinstance(ei.value, engine.DeferredError) and ei.value.kind == "model"
    msg = str(ei.value)
    assert "مزدحمة" in msg and "/reset" in msg and msg.startswith("🤖 Gemini:")


def test_transient_retry_round_succeeds_when_circuit_cleared(engine, monkeypatch):
    """لو الموديل رجع بعد الانتظار (القاطع فُتح) الجولة الثانية تنجح."""
    engine.key_manager.add_key(VALID_A, "A")
    state = {"n": 0}

    def handler(c):
        state["n"] += 1
        return _err(503, "busy", "UNAVAILABLE") if state["n"] <= 4 else ok_text("late ok")

    def fake_sleep(s):
        engine.model_circuit.reset()   # نحاكي انتهاء القفل أثناء الانتظار

    monkeypatch.setattr(engine.time, "sleep", fake_sleep)
    _install_post(monkeypatch, engine, handler)
    text, model, _ = engine.transcribe_audio_bytes(b"abc")
    assert text == "late ok" and model == M1 and state["n"] == 5


def test_invalid_key_marked_and_next_key_used(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    _install_post(monkeypatch, engine,
                  lambda c: _err(400, "API key not valid.", "INVALID_ARGUMENT") if _key_of(c) == VALID_A else ok_text("ok"))
    _, _, name = engine.transcribe_audio_bytes(b"abc")
    assert name == "B"
    assert engine.key_manager.data["keys"][0]["status"] == "invalid"
    assert not engine.model_circuit.is_open(M1)


def test_daily_429_locks_until_reset_and_rpm_429_short(engine, monkeypatch):
    import time as _t
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")

    def handler(c):
        if _key_of(c) == VALID_A:
            return _err(429, "Quota exceeded for metric generate_requests_per_day", "RESOURCE_EXHAUSTED")
        if M1 in c["url"]:
            return _err(429, "rate limited", "RESOURCE_EXHAUSTED")
        return ok_text("ok")

    _install_post(monkeypatch, engine, handler)
    _, model, name = engine.transcribe_audio_bytes(b"abc")
    assert (model, name) == (M2, "B")
    a_until = engine.key_manager.data["keys"][0]["exhausted_models"][M1]
    b_until = engine.key_manager.data["keys"][1]["exhausted_models"][M1]
    assert a_until - _t.time() > 3600 or a_until - _t.time() >= 60   # حتى التصفير (≥ 60 كحد أدنى)
    assert 0 < b_until - _t.time() <= engine.Config.KEY_COOLDOWN_SECONDS + 1


def test_bad_request_does_not_burn_other_keys(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    calls = _install_post(monkeypatch, engine,
                          lambda c: _err(400, "Unsupported MIME", "INVALID_ARGUMENT") if M1 in c["url"] else ok_text("ok"))
    _, model, _ = engine.transcribe_audio_bytes(b"abc")
    assert model == M2 and sum(M1 in c["url"] for c in calls) == 1
    assert all(k["status"] == "active" for k in engine.key_manager.data["keys"])
    assert not engine.model_circuit.is_open(M1)


def test_network_error_retries_once_then_raises_without_touching_state(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    calls = _install_post(monkeypatch, engine, lambda c: _rq.exceptions.ConnectionError("dns"))
    with pytest.raises(RuntimeError) as ei:
        engine.transcribe_audio_bytes(b"abc")
    assert len(calls) == 2 and "شبكة" in str(ei.value)
    k = engine.key_manager.data["keys"][0]
    assert k["status"] == "active" and not k.get("exhausted_models")
    assert not engine.model_circuit.is_open(M1) and not engine.model_circuit.is_open(M2)


def test_connect_timeout_is_network_not_model(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    _install_post(monkeypatch, engine, lambda c: _rq.exceptions.ConnectTimeout("x"))
    with pytest.raises(RuntimeError):
        engine.transcribe_audio_bytes(b"abc")
    assert not engine.model_circuit.is_open(M1)


def test_blocked_response_falls_to_next_model_then_clear_message(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    blocked = FakeResp(200, {"promptFeedback": {"blockReason": "SAFETY"}})
    calls = _install_post(monkeypatch, engine, lambda c: blocked)
    with pytest.raises(RuntimeError) as ei:
        engine.transcribe_audio_bytes(b"abc")
    assert len(calls) == 4            # موديل واحد لكل محاولة، بدون حرق المفتاح الثاني
    assert "SAFETY" in str(ei.value)


# ---------- المهلة الديناميكية ----------
@pytest.mark.parametrize("size_bytes,expected", [
    (0, 30), (770 * 1024, 36), (5 * 1024 * 1024, 70),
    (8 * 1024 * 1024, 90),                 # على الحد: صغير → min(90, 30+64) = 90
    (9 * 1024 * 1024, 102),                # > 8MB: كبير لكن المعادلة أقل من 180 (30+72=102)
    (15 * 1024 * 1024, 150),               # 22 U3: كبير (30+120=150)
    (20 * 1024 * 1024, 180), (100 * 1024 * 1024, 180),   # سقف الكبير 180 (30+160=190 > 180)
])
def test_dynamic_read_timeout(engine, size_bytes, expected):
    assert engine.dynamic_read_timeout(size_bytes) == expected


def test_request_uses_connect_and_dynamic_read_timeout(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("ok"))
    engine.transcribe_audio_bytes(b"x" * (770 * 1024))
    # 770KB في الوضع الهجين (auto) تختار MEDIUM → حد أدنى 45ث لمنع Timeout كاذب
    assert calls[0]["timeout"] == (engine.Config.GEMINI_CONNECT_TIMEOUT, 45)
    assert calls[0]["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}

    # وفي LOW (أو بدون thinking) ترجع للمعادلة الأصلية (36ث لـ 770KB)
    engine.Config.apply_hydrogen_thinking("low")
    engine.transcribe_audio_bytes(b"x" * (770 * 1024))
    assert calls[1]["timeout"] == (engine.Config.GEMINI_CONNECT_TIMEOUT, 36)


# ---------- thinkingConfig: فقط للموديل المذكور ----------
def test_thinking_level_sent_only_for_configured_model(engine, monkeypatch):
    monkeypatch.setattr(engine.Config, "MODEL_THINKING_LEVEL", {M1: "minimal"})
    p1 = engine._build_payload("QUJD", "audio/ogg", M1)
    p2 = engine._build_payload("QUJD", "audio/ogg", M2)
    p_other = engine._build_payload("QUJD", "audio/ogg", "gemini-3.8-flash")
    assert p1["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert "thinkingConfig" not in p2.get("generationConfig", {})
    assert "generationConfig" not in p_other


def test_thinking_level_default_empty(engine):
    assert engine.Config.MODEL_THINKING_LEVEL == {}
    assert "generationConfig" not in engine._build_payload("QUJD", "audio/ogg", M1)


def test_dynamic_hybrid_e2e_tiers_and_slowdown_heal(engine, monkeypatch):
    import requests as _rq
    engine.key_manager.add_key(VALID_A, "A")
    engine.Config.apply_hydrogen_thinking("auto")

    # 1) قصير ومتوسط → MEDIUM (+ مهلة ≥ 45ث) · طويل → LOW
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("تم"))
    _, m1, _, i1 = engine.transcribe_audio_bytes_ex(b"a" * 50_000, duration_sec=15)
    _, m2, _, i2 = engine.transcribe_audio_bytes_ex(b"a" * 50_000, duration_sec=90)
    _, m3, _, i3 = engine.transcribe_audio_bytes_ex(b"a" * 50_000, duration_sec=240)
    assert m1 == m2 == m3 == M1
    assert i1["thinking_level"] == "MEDIUM" and calls[0]["timeout"][1] >= 45
    assert i2["thinking_level"] == "MEDIUM" and calls[1]["timeout"][1] >= 45
    assert i3["thinking_level"] == "LOW" and calls[2]["timeout"][1] == 30
    assert calls[0]["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}
    assert calls[1]["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}
    assert calls[2]["json"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}

    # 2) عند ReadTimeout على 4-hydrogen: يتسجّل البطء ويُكمل على 3.6-flash بلا thinkingConfig
    def slow_then_flash(c):
        if M1 in c["url"]:
            return _rq.exceptions.ReadTimeout("slow")
        return ok_text("من 3.6")

    calls2 = _install_post(monkeypatch, engine, slow_then_flash)
    _t, fb_model, _, _fb_info = engine.transcribe_audio_bytes_ex(b"a" * 50_000, duration_sec=15)
    assert fb_model == M2
    assert "generationConfig" not in calls2[1]["json"]
    assert engine._is_hydrogen_slow() is True

    # عند فتح القاطع لاحقاً: المحاولة الجديدة تنزل تلقائياً لـ LOW ثم تتعافى عند النجاح السريع لـ MEDIUM
    engine.model_circuit.reset()
    _install_post(monkeypatch, engine, lambda c: ok_text("تعافي"))
    _, m_rec, _, i_rec = engine.transcribe_audio_bytes_ex(b"a" * 50_000, duration_sec=15)
    assert m_rec == M1 and i_rec["thinking_level"] == "LOW"
    assert engine._is_hydrogen_slow() is False
    _, m_back, _, i_back = engine.transcribe_audio_bytes_ex(b"a" * 50_000, duration_sec=15)
    assert m_back == M1 and i_back["thinking_level"] == "MEDIUM"


def test_hedge_wins_when_primary_slow(engine, monkeypatch):
    import threading
    import time as _t

    engine.key_manager.add_key(VALID_A, "A")
    monkeypatch.setattr(engine.Config, "HEDGE_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(engine.Config, "HEDGE_AFTER_SEC", 0.2)
    monkeypatch.setattr(engine.Config, "HEDGE_PER_MIN_SEC", 0.0)
    gate = threading.Event()

    def handler(c):
        if M1 in c["url"]:
            gate.wait(3.0)
            return ok_text("بطيء")
        if M3 in c["url"]:
            return ok_transcription("سباق")
        return ok_text("أخرى")

    _install_post(monkeypatch, engine, handler)
    t0 = _t.monotonic()
    try:
        text, model, _k, info = engine.transcribe_audio_bytes_ex(b"abc")
    finally:
        gate.set()
    dt = _t.monotonic() - t0
    assert text == "سباق"
    assert model == M3
    assert info.get("hedge") == "won"
    assert dt < 2.5
    assert engine._is_hydrogen_slow() is True


def test_hedge_not_fired_when_primary_fast(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    monkeypatch.setattr(engine.Config, "HEDGE_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(engine.Config, "HEDGE_AFTER_SEC", 0.5)
    monkeypatch.setattr(engine.Config, "HEDGE_PER_MIN_SEC", 0.0)
    calls = _install_post(monkeypatch, engine, lambda c: ok_text("سريع"))
    text, model, _k, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert text == "سريع" and model == M1
    assert len(calls) == 1
    assert "hedge" not in info


def test_hedge_failure_falls_back_to_primary_result(engine, monkeypatch):
    import threading

    engine.key_manager.add_key(VALID_A, "A")
    monkeypatch.setattr(engine.Config, "HEDGE_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(engine.Config, "HEDGE_AFTER_SEC", 0.15)
    monkeypatch.setattr(engine.Config, "HEDGE_PER_MIN_SEC", 0.0)
    gate = threading.Event()

    def handler(c):
        if M1 in c["url"]:
            gate.wait(0.6)
            return ok_text("نجح الأساسي")
        if M3 in c["url"]:
            return _err(503, "busy", "UNAVAILABLE")
        return ok_text("أخرى")

    _install_post(monkeypatch, engine, handler)
    try:
        text, model, _k, info = engine.transcribe_audio_bytes_ex(b"abc")
    finally:
        gate.set()
    assert text == "نجح الأساسي"
    assert model == M1
    assert info.get("hedge") == "lost"


# ---------- الشفافية ----------
def test_ex_returns_elapsed_and_attempts(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    _install_post(monkeypatch, engine, lambda c: ok_text("ok"))
    _, _, _, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert info["attempts"] == 1 and isinstance(info["elapsed"], float) and info["skipped"] == []
    assert engine.model_circuit.recent_attempts()[0]["outcome"] == "SUCCESS"


def test_disabled_model_never_called(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    calls = _install_post(monkeypatch, engine, lambda c: _err(503, "x", "UNAVAILABLE"))
    with pytest.raises(RuntimeError):
        engine.transcribe_audio_bytes(b"abc")
    assert not any("gemini-3.8-flash" in c["url"] for c in calls)


# ---------- TDD: فحص الملفات الطويلة وتجاوز التوكنات (SRE 360) ----------

def test_dynamic_read_timeout_with_duration(engine):
    """ملف 6.5MB مدته ساعة (4126ث) ينبغي أن يُمنح سقف المهلة الطويلة (180ث) وليس 67ث فقط."""
    size_6_5mb = int(6.5 * 1024 * 1024)
    # بدون مدة (سلوك قديم محفوظ 100% — BASE 30 + 8*6.5 = 82):
    assert engine.dynamic_read_timeout(size_6_5mb) == 82
    # مع مدة قصيرة (30ث): لا يؤثر على الحجم الصغير
    assert engine.dynamic_read_timeout(size_6_5mb, duration_sec=30) == 82
    # مع مدة تتجاوز 30 دقيقة: يُمنح سقف الملفات الكبيرة
    assert engine.dynamic_read_timeout(size_6_5mb, duration_sec=1800) >= 180
    assert engine.dynamic_read_timeout(size_6_5mb, duration_sec=4126) >= 180


def test_token_limit_error_does_not_strike_session_context(engine, monkeypatch):
    """
    عند تجاوز سقف التوكنات في الموديل (400: The input token count exceeds the maximum number of tokens allowed 98304)،
    الخطأ ناتج عن طول الصوت وليس عن سياق الجلسة النصي؛ لذا لا يجوز معاقبة الجلسة بضربات سياق.
    """
    engine.key_manager.add_key(VALID_A, "A")
    # محاكاة وجود سياق جلسة نشط
    monkeypatch.setattr(engine, "_session_context_text", lambda: "سياق سابق")
    strikes = []
    monkeypatch.setattr(engine, "_session_record_strike", lambda r: strikes.append(r))

    err_msg = "The input token count exceeds the maximum number of tokens allowed 98304."
    _install_post(monkeypatch, engine, lambda c: _err(400, err_msg, "INVALID_ARGUMENT"))

    with pytest.raises(RuntimeError) as exc_info:
        engine.transcribe_audio_bytes(b"large_audio")

    assert "exceeds the maximum number of tokens allowed" in str(exc_info.value)
    # حماية الجلسة: صفر ضربات سياق!
    assert len(strikes) == 0


def test_long_audio_duration_skips_small_context_models(engine, monkeypatch):
    """
    إذا كان الفويس معلوماً أن مدته تتجاوز سقف موديل 3.5-transcribe (أكثر من 45 دقيقة)،
    يتم تخطّي الموديل مسبقاً لمنع استهلاك محاولات فاشلة بـ 400.
    """
    engine.key_manager.add_key(VALID_A, "A")
    called_models = []

    def mock_post(c):
        for m in engine.Config.MODELS:
            if m in c["url"]:
                called_models.append(m)
        return ok_text("تم التفريغ بنجاح")

    _install_post(monkeypatch, engine, mock_post)

    # 1. عند نجاح 4-hydrogen أولاً: 3.5-transcribe لم يُطلب
    text, model, key, info = engine.transcribe_audio_bytes_ex(b"audio", duration_sec=4126)
    assert text == "تم التفريغ بنجاح"
    assert "gemini-3.5-transcribe" not in called_models

    # 2. عند تعليق 4-hydrogen و 3.6-flash: ينجح gemini-transcribe-1 (يدعم 1M توكن) مع استمرار تخطّي 3.5-transcribe
    engine.model_circuit.pause("gemini-4-hydrogen", 60, "busy")
    engine.model_circuit.pause("gemini-3.6-flash", 60, "busy")
    text2, model2, _k2, _i2 = engine.transcribe_audio_bytes_ex(b"audio", duration_sec=4126)
    assert model2 == "gemini-transcribe-1"
    assert "gemini-3.5-transcribe" not in called_models

    # 3. عند تعليق 4-hydrogen و 3.6-flash و transcribe-1 معاً: يُتخطّى 3.5-transcribe مسبقاً بلا طلب شبكة
    engine.model_circuit.pause("gemini-transcribe-1", 60, "busy")
    with pytest.raises(Exception):
        engine.transcribe_audio_bytes_ex(b"audio", duration_sec=4126)

    # التأكد من أنه لم يتم استدعاء 3.5-transcribe عبر الشبكة إطلاقاً وتم تسجيل تخطّيه
    assert "gemini-3.5-transcribe" not in called_models


def test_hedge_429_marks_key_exhausted_and_skips_same_key_retry(engine, monkeypatch):
    import threading
    engine.key_manager.add_key(VALID_A, "A")
    engine.key_manager.add_key(VALID_B, "B")
    monkeypatch.setattr(engine.Config, "HEDGE_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(engine.Config, "HEDGE_AFTER_SEC", 0.05)
    monkeypatch.setattr(engine.Config, "HEDGE_PER_MIN_SEC", 0.0)
    gate = threading.Event()
    calls = []

    def handler(c):
        calls.append((c["url"], _key_of(c)))
        if M1 in c["url"]:
            gate.wait(0.25)
            return _err(400, "bad req", "INVALID_ARGUMENT")
        if M3 in c["url"] and _key_of(c) == VALID_A:
            return _err(429, "Quota exceeded for quota metric 'requests'", "RESOURCE_EXHAUSTED")
        if M2 in c["url"]:
            return _err(503, "busy", "UNAVAILABLE")
        return ok_transcription("نجح B")

    _install_post(monkeypatch, engine, handler)
    try:
        text, model, key_name, _info = engine.transcribe_audio_bytes_ex(b"abc")
    finally:
        gate.set()
    assert text == "نجح B" and model == M3 and key_name == "B"
    # المفتاح A عُلِّم غير متاح (قفل 429) من نتيجة الـ hedge ولم يُعاد استدعاؤه على M3
    m3_a_calls = [c for c in calls if M3 in c[0] and c[1] == VALID_A]
    assert len(m3_a_calls) == 1
    assert not engine.key_manager.is_model_available(engine.key_manager.data["keys"][0], M3)


def test_hedge_tie_break_prefers_primary(engine, monkeypatch):
    import threading
    engine.key_manager.add_key(VALID_A, "A")
    monkeypatch.setattr(engine.Config, "HEDGE_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(engine.Config, "HEDGE_AFTER_SEC", 0.05)
    monkeypatch.setattr(engine.Config, "HEDGE_PER_MIN_SEC", 0.0)
    both_ready = threading.Barrier(2)
    orig_bg = engine._BgCall
    bg_calls = []

    class TiedBgCall(orig_bg):
        def __init__(self, fn, wake, job_id=None):
            gate_wake = threading.Event()
            super().__init__(fn, gate_wake, job_id)
            bg_calls.append((self, gate_wake, wake))
            if len(bg_calls) == 2:
                # ننتظر اكتمال النداءين معاً ثم نوقظ الحلقة دفعة واحدة لمحاكاة التعادل اللحظي
                def _release():
                    bg_calls[0][0].done.wait(1.5)
                    bg_calls[1][0].done.wait(1.5)
                    wake.set()
                threading.Thread(target=_release, daemon=True).start()

    monkeypatch.setattr(engine, "_BgCall", TiedBgCall)

    def handler(c):
        if M1 in c["url"]:
            both_ready.wait(1.5)
            return ok_text("الأساسي")
        if M3 in c["url"]:
            both_ready.wait(1.5)
            return ok_transcription("الاحتياطي")
        return ok_text("أخرى")

    _install_post(monkeypatch, engine, handler)
    text, model, _k, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert text == "الأساسي" and model == M1 and info.get("hedge") in (None, "fired", "lost")


def test_models_snapshot_ignores_midflight_order_change(engine, monkeypatch):
    engine.key_manager.add_key(VALID_A, "A")
    seen = []

    def handler(c):
        for m in (M1, M2, M3, M4):
            if m in c["url"]:
                seen.append(m)
        if M1 in c["url"]:
            engine.Config.apply_models_order("3.5")   # تغيير الترتيب أثناء الطلب
            return _err(400, "bad", "INVALID_ARGUMENT")
        return ok_text("من 3.6")

    _install_post(monkeypatch, engine, handler)
    text, model, _ = engine.transcribe_audio_bytes(b"abc")
    assert text == "من 3.6" and model == M2
    assert seen[:2] == [M1, M2]


def test_session_id_pinning_and_slowdown_timestamp_guard(engine, monkeypatch):
    import sessions
    s1 = sessions.start("عمل")
    sessions.append_entry("نص عمل سابق", model=M1, session_id=s1["id"])
    engine.key_manager.add_key(VALID_A, "A")

    seen_prompts = []

    def handler(c):
        seen_prompts.append(str(c["json"]))
        # تبديل الجلسة أثناء التفريغ!
        sessions.start("شخصي")
        return _err(400, "ctx blocked", "INVALID_ARGUMENT") if len(seen_prompts) <= 2 else ok_text("تمام")

    _install_post(monkeypatch, engine, handler)
    # 1) سياق S1 محقون، وضربات السياق تذهب لـ S1 فقط حتى يتحول للوضع البسيط وينجح، بلا مساس بـ S2
    res_txt, _, _ = engine.transcribe_audio_bytes(b"abc", session_id=s1["id"])
    assert res_txt == "تمام"
    assert any("نص عمل سابق" in p for p in seen_prompts)
    assert sessions.get(s1["id"])["strikes"] == 0   # صُفِّرت عند نجاح المحاولة البسيطة لـ S1
    assert sessions.get(s1["id"])["simple_left"] == engine.Config.SIMPLE_MODE_COOLDOWN - 1
    assert sessions.get(sessions.current_id())["strikes"] == 0   # الجلسة الجديدة "شخصي" لم تُمس!

    # 2) clear_hydrogen_slowdown لا يمسح بطئاً أحدث من بداية المحاولة
    engine.clear_hydrogen_slowdown()
    t_old = engine.time.time() - 5.0
    engine.record_hydrogen_slowdown(600)
    engine.clear_hydrogen_slowdown(min_since=t_old)
    assert engine._is_hydrogen_slow() is True
    engine.clear_hydrogen_slowdown(min_since=engine.time.time() + 1.0)
    assert engine._is_hydrogen_slow() is False


def test_transcribe_parallel_keys_wins_on_503_and_timeout_distinct_groups(engine, monkeypatch):
    """سباق مفتاحين للتفريغ: ينتقي مجموعتين مختلفتين، ولو الأول رجّع 503 أو علّق الثاني يكسب فوراً بلا قفل الموديل."""
    import threading
    import time as _t

    k_a1 = VALID_A
    k_a2 = "AIzaSy" + "C" * 33
    k_b = VALID_B
    engine.key_manager.add_key(k_a1, "P1a")
    engine.key_manager.add_key(k_a2, "P1b")
    engine.key_manager.add_key(k_b, "P2")
    engine.key_manager.set_project_group("P1a", "G1")
    engine.key_manager.set_project_group("P1b", "G1")
    engine.key_manager.set_project_group("P2", "G2")

    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_KEYS", 2, raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_MODE", "order", raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", True, raising=False)

    seen_wave = []
    lk = threading.Lock()
    a1_started = threading.Event()

    def handler(c):
        k = _key_of(c)
        with lk:
            seen_wave.append(k)
        if k == k_a1:
            a1_started.set()
            _t.sleep(0.05)
            return _err(503, "busy", "UNAVAILABLE")
        a1_started.wait(timeout=1.0)
        return ok_text("تفريغ فوري من المشروع التاني")

    _install_post(monkeypatch, engine, handler)
    text, model, key_name, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert text == "تفريغ فوري من المشروع التاني"
    assert model == M1
    assert key_name == "P2"
    assert set(seen_wave) == {k_a1, k_b}
    assert engine.model_circuit.remaining(M1) == 0
    assert info["attempts"] >= 1


def test_transcribe_parallel_keys_all_503_charges_single_strike_and_fails_over(engine, monkeypatch):
    """عند فشل جميع مفاتيح الموجة بـ 503 بطيء، تُحسب ضربة واحدة فقط للموديل وينتقل فوراً للاحتياطي."""
    import time as _t

    engine.key_manager.add_key(VALID_A, "P1")
    engine.key_manager.add_key(VALID_B, "P2")
    engine.key_manager.set_project_group("P1", "G1")
    engine.key_manager.set_project_group("P2", "G2")

    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_KEYS", 2, raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_MODE", "order", raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", True, raising=False)
    monkeypatch.setattr(engine.Config, "MODEL_503_FAST_HOP_SEC", 0.01, raising=False)

    def handler(c):
        if M1 in c["url"]:
            _t.sleep(0.03)
            return _err(503, "overloaded", "UNAVAILABLE")
        return ok_text("نجح البديل السريع")

    _install_post(monkeypatch, engine, handler)
    text, model, _kname, _info = engine.transcribe_audio_bytes_ex(b"abc")
    assert text == "نجح البديل السريع"
    assert model == M2
    assert engine.model_circuit.strikes(M1) == 1
    assert engine.model_circuit.remaining(M1) > 0


def test_transcribe_parallel_keys_scalable_n3(engine, monkeypatch):
    """مرونة التوسيع إلى 3 مفاتيح بالتوازي عبر 3 مجموعات مشاريع مختلفة."""
    import threading
    import time as _t

    k1 = VALID_A
    k2 = VALID_B
    k3 = "AIzaSy" + "D" * 33
    k4 = "AIzaSy" + "E" * 33
    engine.key_manager.add_key(k1, "P1a")
    engine.key_manager.add_key(k4, "P1b")
    engine.key_manager.add_key(k2, "P2")
    engine.key_manager.add_key(k3, "P3")
    engine.key_manager.set_project_group("P1a", "G1")
    engine.key_manager.set_project_group("P1b", "G1")
    engine.key_manager.set_project_group("P2", "G2")
    engine.key_manager.set_project_group("P3", "G3")

    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_KEYS", 3, raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_MODE", "random", raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", True, raising=False)

    barrier = threading.Barrier(3, timeout=1.5)
    seen = []
    lk = threading.Lock()

    def handler(c):
        with lk:
            seen.append(_key_of(c))
        barrier.wait()
        return ok_text("نجح السباق الثلاثي")

    _install_post(monkeypatch, engine, handler)
    text, model, _kname, _info = engine.transcribe_audio_bytes_ex(b"abc")
    _t.sleep(0.03)
    assert text == "نجح السباق الثلاثي" and model == M1
    assert len(seen) == 3
    assert len(set(seen)) == 3


def test_tiered_race_prefers_medium_over_faster_low_and_never_touches_35(engine, monkeypatch):
    """السباق المتدرج: رغم رد transcribe-1 وhelium:LOW أسرع، ينتظر الفئة الأعلى ويفوز helium:MEDIUM، ولا يُلمس 3.5."""
    import threading
    import time as _t

    M0 = "gemini-helium"
    monkeypatch.setattr(engine.Config, "MODELS", [M0, M1, M2, M3, M4])
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_RACE_MODE", "tiered", raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", True, raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_TIER_WAIT_SEC", 2.0, raising=False)

    for i in range(7):
        k = f"AIzaSy{i}" + ("X" * 32)
        engine.key_manager.add_key(k, f"P{i}")
        engine.key_manager.set_project_group(f"P{i}", f"G{i}")

    seen_calls = []
    lk = threading.Lock()

    def handler(c):
        url = c["url"]
        lvl = (((c.get("json") or {}).get("generationConfig") or {}).get("thinkingConfig") or {}).get("thinkingLevel")
        with lk:
            seen_calls.append((url, lvl))
        if M4 in url:
            return ok_text("3.5 لا يجب استدعاؤه")
        if M3 in url:
            _t.sleep(0.01)
            return ok_transcription("رد transcribe-1 السريع")
        if M0 in url and lvl == "LOW":
            _t.sleep(0.02)
            return ok_text("رد helium LOW")
        if M0 in url and lvl == "MEDIUM":
            _t.sleep(0.08)
            return ok_text("رد helium MEDIUM الأعلى أولوية")
        _t.sleep(0.05)
        return _err(503, "busy", "UNAVAILABLE")

    _install_post(monkeypatch, engine, handler)
    text, model, _kname, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert text == "رد helium MEDIUM الأعلى أولوية"
    assert model == M0
    assert info["thinking_level"] == "MEDIUM"
    assert info["race_mode"] == "tiered"
    assert info["winning_tier"] == 1
    assert not any(M4 in u for u, _ in seen_calls)


def test_tiered_race_fallback_order_to_low_and_35_last(engine, monkeypatch):
    """فشل MEDIUM يختار LOW فوراً، وفشل جميع الـ 7 مسارات يشغّل 3.5-transcribe أخيراً فقط."""
    M0 = "gemini-helium"
    monkeypatch.setattr(engine.Config, "MODELS", [M0, M1, M2, M3, M4])
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_RACE_MODE", "tiered", raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", True, raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_TIER_WAIT_SEC", 2.0, raising=False)
    monkeypatch.setattr(engine.Config, "RETRY_BUDGET_SECONDS", 1, raising=False)

    for i in range(7):
        k = f"AIzaSy{i}" + ("Y" * 32)
        engine.key_manager.add_key(k, f"Q{i}")
        engine.key_manager.set_project_group(f"Q{i}", f"GQ{i}")

    # (أ) MEDIUM يفشل → LOW يفوز (فئة #2)
    def handler_low(c):
        url = c["url"]
        lvl = (((c.get("json") or {}).get("generationConfig") or {}).get("thinkingConfig") or {}).get("thinkingLevel")
        if lvl == "MEDIUM":
            return _err(503, "busy", "UNAVAILABLE")
        if M0 in url and lvl == "LOW":
            return ok_text("فاز helium LOW")
        if M1 in url and lvl == "LOW":
            return _err(503, "busy", "UNAVAILABLE")
        return ok_transcription("بديل أقل")

    _install_post(monkeypatch, engine, handler_low)
    text, model, _kn, info = engine.transcribe_audio_bytes_ex(b"abc")
    assert text == "فاز helium LOW" and model == M0 and info["thinking_level"] == "LOW" and info["winning_tier"] == 2

    # (ب) كل الـ 7 يفشلوا → 3.5-transcribe يشتغل أخيراً وينجح، وضربة واحدة فقط لكل موديل واقع
    engine.model_circuit.reset()

    def handler_all_fail(c):
        url = c["url"]
        if M4 in url or "interactions" in url:
            return FakeResp(200, {"steps": [{"content": [{"type": "text", "text": "إنقاذ 3.5 الأخير"}]}]})
        return _err(503, "overloaded", "UNAVAILABLE")

    _install_post(monkeypatch, engine, handler_all_fail)
    text2, model2, _kn2, _info2 = engine.transcribe_audio_bytes_ex(b"abc")
    assert text2 == "إنقاذ 3.5 الأخير" and model2 == M4
    assert engine.model_circuit.strikes(M0) == 1
    assert engine.model_circuit.strikes(M1) == 1
    assert engine.model_circuit.strikes(M2) == 1
    assert engine.model_circuit.strikes(M3) == 1


def test_tiered_race_tier_wait_timeout_picks_ready_lower_tier(engine, monkeypatch):
    """لو علّقت الفئة الأعلى وتوفر رد صالح في فئة أقل، بعد مهلة الانتظار يُعتمد الرد الجاهز فوراً."""
    import threading
    import time as _t

    M0 = "gemini-helium"
    monkeypatch.setattr(engine.Config, "MODELS", [M0, M1, M2, M3, M4])
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_RACE_MODE", "tiered", raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS", True, raising=False)
    monkeypatch.setattr(engine.Config, "TRANSCRIBE_TIER_WAIT_SEC", 0.08, raising=False)

    for i in range(7):
        k = f"AIzaSy{i}" + ("Z" * 32)
        engine.key_manager.add_key(k, f"T{i}")
        engine.key_manager.set_project_group(f"T{i}", f"GT{i}")

    gate = threading.Event()

    def handler(c):
        url = c["url"]
        lvl = (((c.get("json") or {}).get("generationConfig") or {}).get("thinkingConfig") or {}).get("thinkingLevel")
        if M3 in url:
            return ok_transcription("رد transcribe-1 الفوري")
        gate.wait(2.0)
        return ok_text(f"بطيء {lvl}")

    _install_post(monkeypatch, engine, handler)
    t0 = _t.monotonic()
    try:
        text, model, _kn, info = engine.transcribe_audio_bytes_ex(b"abc")
    finally:
        gate.set()
    dt = _t.monotonic() - t0
    assert text == "رد transcribe-1 الفوري" and model == M3 and info["winning_tier"] == 5
    assert dt < 1.0


def test_tiered_race_assigns_distinct_project_groups(engine, monkeypatch):
    """كل مسار من المسارات الـ 7 يحصل على مشروع مستقل عندما يتوافر 7 مشاريع."""
    M0 = "gemini-helium"
    for i in range(7):
        k = f"AIzaSy{i}" + ("W" * 32)
        engine.key_manager.add_key(k, f"W{i}")
        engine.key_manager.set_project_group(f"W{i}", f"GW{i}")
    specs = engine._eligible_tiered_lanes((M0, M1, M2, M3, M4), None, engine.model_circuit)
    assigned = engine._assign_tiered_lane_keys(specs, mode="order")
    assert len(assigned) == 7
    assert len({ke["project_group"] for _, _, _, ke in assigned}) == 7
    assert all(m != M4 for m, _, _, _ in assigned)


