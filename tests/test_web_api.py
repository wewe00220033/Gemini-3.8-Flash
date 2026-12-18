# -*- coding: utf-8 -*-
"""اختبارات endpoints خادم الويب (P1-اختياري, P2, P8, P19) باستخدام mock لمحرك التفريغ."""
import json
import os
import socket
import threading
import urllib.request
import urllib.error
from http.server import HTTPServer

import pytest

VALID_AIZA = "AIzaSy" + "C" * 33


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _start(web_service):
    port = _free_port()
    httpd = HTTPServer(("127.0.0.1", port), web_service.WebRequestHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{port}"


@pytest.fixture
def web(fresh_env, monkeypatch):
    import importlib
    import web_service
    importlib.reload(web_service)
    monkeypatch.setattr(web_service, "transcribe_audio_bytes_ex",
                        lambda b, m="audio/webm": ("نص", "gemini-3.6-flash", "P1", {"elapsed": 1.2, "skipped": []}))
    httpd, base = _start(web_service)
    yield base
    httpd.shutdown()


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        r = urllib.request.urlopen(req, timeout=5)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _post_json(url, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=h)
    try:
        r = urllib.request.urlopen(req, timeout=5)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_index_served(web):
    status, body = _get(web + "/")
    assert status == 200 and b"<html" in body.lower()


def test_status_endpoint(web):
    status, body = _get(web + "/api/status")
    assert status == 200 and json.loads(body)["ok"]


def test_unknown_get_404(web):
    assert _get(web + "/nope")[0] == 404


def test_unknown_post_returns_404_not_disconnect(web):
    """P8: POST لمسار غير معروف يجب أن يرد 404 بدل قطع الاتصال."""
    req = urllib.request.Request(web + "/api/unknown", data=b"{}",
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3)
        pytest.fail("expected 404")
    except urllib.error.HTTPError as e:
        assert e.code == 404
    except Exception as e:
        pytest.fail(f"server closed connection instead of 404: {type(e).__name__}")


def test_add_key_rejects_garbage(web):
    """P2: مفتاح بصيغة غير صالحة يجب أن يُرفض بـ 400."""
    status, res = _post_json(web + "/api/add_key", {"key": "zzz", "name": ""})
    assert status == 400 and not res["ok"]


def test_add_key_accepts_valid(web):
    status, res = _post_json(web + "/api/add_key", {"key": VALID_AIZA, "name": "Web"})
    assert status == 200 and res["ok"] and res["key"]["name"] == "Web"


def test_add_key_empty_400(web):
    status, _ = _post_json(web + "/api/add_key", {"key": "", "name": ""})
    assert status == 400


def test_transcribe_engine_error_is_json_error(web, monkeypatch):
    import web_service
    def boom(b, m="x"):
        raise ValueError("بيانات الصوت فارغة!")
    monkeypatch.setattr(web_service, "transcribe_audio_bytes_ex", boom)
    req = urllib.request.Request(web + "/api/transcribe", data=b"",
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        urllib.request.urlopen(req, timeout=5)
        pytest.fail("expected error")
    except urllib.error.HTTPError as e:
        assert e.code in (400, 500)
        assert not json.loads(e.read())["ok"]


def test_transcribe_oversized_rejected_413(web):
    """P19: Content-Length أكبر من الحد يجب أن يُرفض بـ 413 قبل القراءة."""
    import web_service
    limit_mb = getattr(web_service.Config, "MAX_UPLOAD_MB", None)
    if limit_mb is None:
        pytest.skip("MAX_UPLOAD_MB not implemented yet (phase 1.6)")
    req = urllib.request.Request(web + "/api/transcribe", data=b"x",
                                 headers={"Content-Type": "application/octet-stream",
                                          "Content-Length": str((limit_mb + 1) * 1024 * 1024)})
    try:
        urllib.request.urlopen(req, timeout=5)
        pytest.fail("expected 413")
    except urllib.error.HTTPError as e:
        assert e.code == 413
    except Exception:
        pass  # الخادم قد يقطع بعد 413 لأنه لا يقرأ الجسم — مقبول


# ---------- مصادقة اختيارية (بند 1.5) ----------

@pytest.fixture
def web_with_token(fresh_env, monkeypatch):
    import importlib
    import web_service
    importlib.reload(web_service)
    if not hasattr(web_service.Config, "WEB_ACCESS_TOKEN"):
        pytest.skip("WEB_ACCESS_TOKEN not implemented yet (phase 1.5)")
    monkeypatch.setattr(web_service.Config, "WEB_ACCESS_TOKEN", "s3cret")
    monkeypatch.setattr(web_service, "transcribe_audio_bytes_ex",
                        lambda b, m="audio/webm": ("نص", "m", "k", {"elapsed": 0.1, "skipped": []}))
    # نحاكي عميلاً غير محلي حتى لا يُستثنى localhost
    monkeypatch.setattr(web_service.WebRequestHandler, "_is_local", lambda self: False)
    httpd, base = _start(web_service)
    yield base
    httpd.shutdown()


def test_token_required_when_configured(web_with_token):
    status, body = _get(web_with_token + "/api/status")
    assert status == 401 and json.loads(body).get("need_token")


def test_token_accepted_via_header(web_with_token):
    status, _ = _get(web_with_token + "/api/status", headers={"X-Access-Token": "s3cret"})
    assert status == 200


def test_token_accepted_via_query(web_with_token):
    status, _ = _get(web_with_token + "/api/status?token=s3cret")
    assert status == 200


def test_index_page_always_served(web_with_token):
    """الصفحة نفسها تُخدَم دائماً — الحماية على الـ API فقط."""
    status, _ = _get(web_with_token + "/")
    assert status == 200


# ---------- المرحلة 2: /health و ThreadingHTTPServer ----------

def test_health_endpoint_public_and_shape(web_with_token):
    """2.12: /health عام (بدون توكن) ويرجع حقول المراقبة بدون أسرار."""
    status, body = _get(web_with_token + "/health")
    assert status == 200
    h = json.loads(body)
    for field in ("ok", "web_alive", "bot_alive", "keys_total", "keys_available", "uptime_s", "models"):
        assert field in h
    assert "AIzaSy" not in body.decode()


def test_server_is_threading(fresh_env):
    import importlib
    import web_service
    importlib.reload(web_service)
    from http.server import ThreadingHTTPServer
    import inspect
    assert "ThreadingHTTPServer" in inspect.getsource(web_service.run_web_server)
    assert ThreadingHTTPServer  # متاح في stdlib


# ---------- المرحلة 3: الواجهة من static/index.html ----------

def test_index_served_from_static_file(web):
    import web_service
    status, body = _get(web + "/")
    assert status == 200
    page = body.decode()
    assert "isTypeSupported" in page           # 3.9 mimeType detection
    assert "id=\"toast\"" in page               # 3.5 no alert()
    assert "alert(" not in page.split("<script>")[1].replace("// شريط رسائل بدل alert()", "")
    # مستقل عن فاصل المسار (Windows يستخدم \\): نقارن المكوّنين الأخيرين
    parts = os.path.normpath(web_service._INDEX_FILE).split(os.sep)
    assert parts[-2:] == ["static", "index.html"]


def test_index_fallback_when_static_missing(web, monkeypatch):
    import web_service
    monkeypatch.setattr(web_service, "_INDEX_FILE", "/nonexistent/index.html")
    status, body = _get(web + "/")
    assert status == 200 and "static/index.html" in body.decode()


# ---------- حادثة 01: شفافية في الويب ----------
def test_transcribe_response_includes_elapsed_and_skipped(web):
    req = urllib.request.Request(web + "/api/transcribe", data=b"RIFF0000WAVE",
                                 headers={"Content-Type": "audio/wav"})
    data = json.loads(urllib.request.urlopen(req).read())
    assert data["ok"] and data["elapsed"] == 1.2 and data["skipped"] == []


def test_status_and_health_expose_models_state_and_reset(web):
    import web_service
    web_service.model_circuit.pause("gemini-helium", 120, "503")
    st = json.loads(urllib.request.urlopen(web + "/api/status").read())
    assert st["models"] == ["gemini-helium", "gemini-4-hydrogen", "gemini-3.6-flash", "gemini-transcribe-1", "gemini-3.5-transcribe"]
    assert st["models_state"][0]["paused"] and st["models_state"][0]["reason"] == "503"
    assert st["models_state"][1]["paused"] is False
    h = json.loads(urllib.request.urlopen(web + "/health").read())
    assert h["models_state"][0]["paused"]
    # م7 (13 §1 S3): GET → 405؛ POST ينفّذ
    status, _ = _get(web + "/api/reset")
    assert status == 405
    status, r = _post_json(web + "/api/reset", {})
    assert status == 200 and r == {"ok": True, "reset": 1}
    assert not web_service.model_circuit.is_open("gemini-helium")


# ---------- المرحلة 0 (v2): /health العميق — G26 ----------

def test_health_deep_503_when_watched_thread_stale(web, monkeypatch):
    """بوت مضبوط + خيط poller لم ينبض خلال HEALTH_STALE_AFTER → 503 و stale_threads يحوي الاسم."""
    import clock
    import heartbeat
    import web_service
    fc = clock.FakeClock()
    prev = clock.use(fc)
    heartbeat.reset()
    try:
        monkeypatch.setattr(web_service.key_manager, "get_telegram_config", lambda: ("123:tok", "", "1"))
        monkeypatch.setattr(web_service.Config, "HEALTH_WATCH_THREADS", ("poller",))
        monkeypatch.setattr(web_service.Config, "HEALTH_STALE_AFTER", 55)
        heartbeat.beat("poller")
        status, body = _get(web + "/health")
        assert status == 200 and json.loads(body)["ok"] is True
        fc.advance(56)
        status, body = _get(web + "/health")
        h = json.loads(body)
        assert status == 503 and h["ok"] is False and h["stale_threads"] == ["poller"]
        assert h["beats"]["poller"]["age_s"] >= 56
    finally:
        clock.use(prev)
        heartbeat.reset()


def test_health_deep_ok_when_bot_not_configured_even_without_beats(web):
    """وضع ويب-فقط: لا بوت → لا حكم على خيوط البوت → 200."""
    import heartbeat
    heartbeat.reset()
    status, body = _get(web + "/health")
    h = json.loads(body)
    assert status == 200 and h["ok"] is True and h["stale_threads"] == []
    assert h["bot_configured"] is False


def test_start_web_server_thread_raises_in_caller_when_port_busy(fresh_env, monkeypatch):
    """G27: المنفذ مشغول → OSError تصل للمستدعي فوراً (لا خيط يموت بصمت)."""
    import importlib
    import web_service
    importlib.reload(web_service)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        monkeypatch.setattr(web_service.Config, "WEB_HOST", "127.0.0.1")
        monkeypatch.setattr(web_service.Config, "WEB_PORT", port)
        with pytest.raises(OSError):
            web_service.start_web_server_thread()
    finally:
        s.close()


# ---------- المرحلة 1a: /health يعرض التعافي الذاتي وعتبته تتبع الوضع ----------

def test_health_reports_resilience_and_mode_aware_threshold(web, monkeypatch):
    import heartbeat
    import telegram_bot
    import web_service
    heartbeat.reset()
    try:
        monkeypatch.setattr(web_service.key_manager, "get_telegram_config", lambda: ("123:tok", "", "1"))
        monkeypatch.setattr(web_service.Config, "HEALTH_STALE_AFTER", 10)   # أقل من العتبة الديناميكية
        heartbeat.beat("poller")
        telegram_bot.set_protect_mode(True)
        status, body = _get(web + "/health")
        h = json.loads(body)
        assert status == 200
        assert h["stale_after_s"] == telegram_bot.current_stall_after()      # ≈35 في الحماية
        r = h["resilience"]
        assert r["protect_mode"] is True and r["emergency_mode"] is False
        assert "poller_generation" in r and "sessions" in r and "cautious_remaining_s" in r
        assert "watchdog" not in r                                            # لا Runtime في الاختبار

        class W:
            def snapshot(self):
                return {"level": "L3", "restarts": 3}
        monkeypatch.setitem(web_service.RUNTIME, "watchdog", W())
        h = json.loads(_get(web + "/health")[1])
        assert h["resilience"]["watchdog"] == {"level": "L3", "restarts": 3}
    finally:
        telegram_bot.set_protect_mode(False)
        heartbeat.reset()


def test_unknown_post_drains_body_before_404(web):
    """توافق Windows: body كبير على مسار مجهول يُقرأ بالكامل قبل 404 (لا RST/10054)."""
    req = urllib.request.Request(web + "/api/nope", data=b"x" * 200_000,
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        urllib.request.urlopen(req, timeout=5)
        pytest.fail("expected 404")
    except urllib.error.HTTPError as e:
        assert e.code == 404 and json.loads(e.read())["error"] == "not found"


def test_trusted_proxy_and_forwarded_headers_deny_local_bypass(fresh_env, monkeypatch):
    """T-13 (B-01): ترويسات proxy أو TRUST_PROXY=1 تمنع تجاوز المصادقة من 127.0.0.1."""
    import importlib
    import web_service
    importlib.reload(web_service)
    monkeypatch.setattr(web_service.Config, "WEB_ACCESS_TOKEN", "s3cret")
    httpd, base = _start(web_service)
    try:
        monkeypatch.setattr(web_service.Config, "TRUST_PROXY", False)
        assert _get(base + "/api/status")[0] == 200
        for hdr in ("X-Forwarded-For", "X-Real-IP", "Forwarded"):
            st, body = _get(base + "/api/status", headers={hdr: "8.8.8.8"})
            assert st == 401 and json.loads(body).get("need_token"), (hdr, st)

        monkeypatch.setattr(web_service.Config, "TRUST_PROXY", True)
        assert _get(base + "/api/status")[0] == 401
        assert _get(base + "/api/status", headers={"X-Access-Token": "s3cret"})[0] == 200
    finally:
        httpd.shutdown()

    monkeypatch.setattr(web_service.Config, "WEB_ACCESS_TOKEN", "")
    monkeypatch.setattr(web_service.Config, "WEB_HOST", "127.0.0.1")
    monkeypatch.setattr(web_service.Config, "WEB_ALLOW_OPEN", False)
    monkeypatch.setattr(web_service.Config, "TRUST_PROXY", True)
    mode, tok = web_service.ensure_web_token()
    assert mode == "generated" and len(tok) == 32


def test_body_validation_rate_limit_and_redact_on_add_key(web, monkeypatch):
    """T-14 (B-01): رفض Content-Length السالب/غير الرقمي، حد الحجم والمعدل على /api/add_key، وحجب الأسرار."""
    import http.client
    from urllib.parse import urlparse
    import web_service

    parsed = urlparse(web)
    def raw_post(path, body, content_length_hdr):
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            conn.putrequest("POST", path, skip_accept_encoding=True)
            conn.putheader("Content-Type", "application/json")
            if content_length_hdr is not None:
                conn.putheader("Content-Length", content_length_hdr)
            conn.endheaders()
            if body:
                conn.send(body)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    st, res = raw_post("/api/transcribe", b"", "-1")
    assert st == 400 and not res["ok"]
    st, res = raw_post("/api/transcribe", b"", "not-a-number")
    assert st == 400 and not res["ok"]
    st, res = raw_post("/api/add_key", b"", "-5")
    assert st == 400 and not res["ok"]

    # تجاوز حد /api/add_key
    monkeypatch.setattr(web_service.Config, "WEB_ADD_KEY_MAX_BYTES", 32)
    st, res = _post_json(web + "/api/add_key", {"key": VALID_AIZA, "name": "TooLong" * 5})
    assert st == 413 and not res["ok"]
    monkeypatch.setattr(web_service.Config, "WEB_ADD_KEY_MAX_BYTES", 64 * 1024)

    # حجب الأسرار من رسائل الخطأ (400 و 500)
    def raise_secret_key(*a, **kw):
        raise ValueError(f"boom with {VALID_AIZA}")
    monkeypatch.setattr(web_service.key_manager, "add_key", raise_secret_key)
    st, res = _post_json(web + "/api/add_key", {"key": VALID_AIZA, "name": "K"})
    assert st == 400 and VALID_AIZA not in res["error"] and "AIza…****" in res["error"]

    monkeypatch.setattr(web_service, "transcribe_audio_bytes_ex", raise_secret_key)
    req = urllib.request.Request(web + "/api/transcribe", data=b"WAVE",
                                 headers={"Content-Type": "audio/wav"})
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req, timeout=5)
    assert ei.value.code == 500
    err_body = json.loads(ei.value.read().decode("utf-8"))
    assert VALID_AIZA not in err_body["error"] and "AIza…****" in err_body["error"]

    # rate limit مستقل لـ /api/add_key
    web_service.reset_rate_limit()
    monkeypatch.setattr(web_service.Config, "WEB_ADD_KEY_RATE_LIMIT_PER_MIN", 2)
    assert _post_json(web + "/api/add_key", {"key": "bad1"})[0] == 400
    assert _post_json(web + "/api/add_key", {"key": "bad2"})[0] == 400
    st, res = _post_json(web + "/api/add_key", {"key": "bad3"})
    assert st == 429 and "حد إضافة المفاتيح" in res["error"]
    # /api/transcribe يبقى غير متأثر بـ bucket المفاتيح
    assert not web_service.rate_limited("127.0.0.1", limit=1)
