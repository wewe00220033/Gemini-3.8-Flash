# -*- coding: utf-8 -*-
"""
اختبارات تكامل مزود PixVerse للشات وخط التنظيم ثنائي المراحل (مُحاكاة كاملة — 0 كريديت).
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class _DummySender:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.reactions = []

    def send_text(self, text, reply_to_id=None, parse_mode=None, reply_markup=None):
        mid = len(self.sent) + 100
        self.sent.append({"mid": mid, "text": text, "reply_to": reply_to_id})
        return mid

    def edit_text(self, msg_id, text, parse_mode=None, reply_markup=None):
        self.edited.append({"mid": msg_id, "text": text})
        return True

    def send_action(self, action):
        pass

    def set_reaction(self, emoji):
        self.reactions.append(emoji)


def test_pipeline_config_resolves_pixverse_cmd_from_config_fallback(fresh_env, monkeypatch):
    """يتحقق أن ${PIXVERSE_POLISH_CMD} يُفك تلقائياً من Config عند غيابه من البيئة."""
    import config
    import pipeline_config

    monkeypatch.delenv("PIXVERSE_POLISH_CMD", raising=False)
    monkeypatch.setattr(config.Config, "PIXVERSE_POLISH_CMD", '"python" ".local/pixverse/pixverse_polish.py"', raising=False)

    doc = {
        "version": 1,
        "providers": {
            "pixverse": {
                "type": "local_cli",
                "command": "${PIXVERSE_POLISH_CMD}",
                "queue": "pixverse",
            }
        },
        "stages": [
            {"name": "final", "enabled": True, "prompt": "synthesis", "calls": [{"provider": "pixverse", "label": "سبك فيرس"}]}
        ],
    }
    with open(config.Config.PIPELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)

    cfg = pipeline_config.get(force=True)
    assert cfg["providers"]["pixverse"]["_unresolved"] == []
    assert "pixverse_polish.py" in cfg["providers"]["pixverse"]["command"]


def test_pipeline_final_fallback_pixverse_to_shelby(monkeypatch):
    """إذا فشل سبك فيرس ينفذ سبك شلبي تلقائياً ويتخطى سبك فلاش."""
    import engines
    import pipeline_runner

    called_providers = []

    def fake_complete(provider_name, prov_cfg, system_prompt, user_prompt, **opts):
        called_providers.append(provider_name)
        if provider_name == "pixverse":
            return engines.EngineResult("try_next", error="out of credits", provider=provider_name, elapsed_s=0.1)
        if provider_name == "shelby":
            return engines.EngineResult("ok", text="نسخة شلبي الاحتياطية المنظمة.", provider=provider_name, elapsed_s=0.2)
        return engines.EngineResult("ok", text="فلاش", provider=provider_name, elapsed_s=0.1)

    monkeypatch.setattr(engines, "complete", fake_complete)

    stage_cfg = {
        "name": "final",
        "enabled": True,
        "min_success": 1,
        "calls": [
            {"provider": "pixverse", "label": "سبك فيرس", "priority": True},
            {"provider": "shelby", "label": "سبك شلبي", "only_if_previous_failed": True},
            {"provider": "flash_lite", "label": "سبك فلاش", "only_if_previous_failed": True},
        ],
    }
    providers = {
        "pixverse": {"type": "local_cli", "command": "cmd_p", "queue": "pixverse", "timeout_s": 30},
        "shelby": {"type": "local_cli", "command": "cmd_s", "queue": "gpu", "timeout_s": 30},
        "flash_lite": {"type": "gemini_api", "model": "gemini-3.5-flash-lite", "timeout_s": 30},
    }
    res = pipeline_runner.run_stage("final", stage_cfg, inputs={"raw": "نص تجريبي"}, providers=providers)
    assert res.status == "ok"
    assert res.final_output == "نسخة شلبي الاحتياطية المنظمة."
    assert called_providers == ["pixverse", "shelby"]
    assert res.calls[0].status == "failed"
    assert res.calls[1].status == "ok"
    assert res.calls[2].status == "skipped"


def test_deliver_pipeline_prelim_failed_runs_final_pixverse_directly(fresh_env, monkeypatch):
    """عند تعذر فلاش المبدئي مع pipeline.json نشط، يمرر الخام مباشرة إلى final (سبك فيرس) ويصفّر _rescue_pending."""
    import config
    import delivery
    import engines
    import pipeline_config

    monkeypatch.setattr(config.Config, "PIXVERSE_POLISH_CMD", '"python" "pixverse_polish.py"', raising=False)
    monkeypatch.setattr(config.Config, "LOCAL_POLISH_CMD", '"python" "shelby_polish.py"', raising=False)

    doc = {
        "version": 1,
        "display": {"mode": "single_live", "show_stages": ["proposers", "final"]},
        "providers": {
            "flash_lite": {"type": "gemini_api", "model": "gemini-3.5-flash-lite", "timeout_s": 20},
            "pixverse": {"type": "local_cli", "command": "${PIXVERSE_POLISH_CMD}", "queue": "pixverse", "timeout_s": 30},
            "shelby": {"type": "local_cli", "command": "${LOCAL_POLISH_CMD}", "queue": "gpu", "timeout_s": 30},
        },
        "stages": [
            {
                "name": "proposers",
                "enabled": True,
                "prompt": "polish",
                "inputs": ["raw"],
                "min_success": 1,
                "calls": [{"provider": "flash_lite", "label": "فلاش دقيق"}],
            },
            {
                "name": "final",
                "enabled": True,
                "prompt": "synthesis",
                "inputs": ["raw", "proposers"],
                "min_success": 1,
                "calls": [
                    {"provider": "pixverse", "label": "سبك فيرس", "priority": True},
                    {"provider": "shelby", "label": "سبك شلبي", "only_if_previous_failed": True},
                ],
            },
        ],
        "memory": {"enabled": False},
    }
    with open(config.Config.PIPELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    pipeline_config.get(force=True)

    calls_seen = []

    def fake_complete(provider_name, prov_cfg, system_prompt, user_prompt, **opts):
        calls_seen.append((provider_name, user_prompt))
        if provider_name == "pixverse":
            return engines.EngineResult(
                "ok",
                text="نص منظم نهائي عبر سبك فيرس مباشرة.",
                provider=provider_name,
                elapsed_s=0.1,
            )
        raise AssertionError(f"unexpected provider call: {provider_name}")

    monkeypatch.setattr(engines, "complete", fake_complete)
    delivery.reset_pipeline_cancel()
    try:
        sender = _DummySender()
        res = delivery.deliver(
            raw_text="ده نص خام طويل شوية للتأكد إن سبك فيرس اشتغل من غير مسودة فلاش.",
            model="gemini-4-hydrogen",
            key_name="Project 1",
            info={},
            sender=sender,
            polish_fn=lambda *a, **k: (None, "503 flash down"),
            title_fn=lambda *a, **k: "عنوان تجريبي",
            archive_entry=False,
        )
        t = res.get("compare_thread")
        assert t is not None
        t.join(timeout=10.0)

        assert len(calls_seen) == 1
        assert calls_seen[0][0] == "pixverse"
        assert "المطلوب: نظّم أصل التفريغ الصوتي الخام" in calls_seen[0][1]
        assert res["polished"] == "نص منظم نهائي عبر سبك فيرس مباشرة."
        assert res["_rescue_pending"] is False
    finally:
        delivery.reset_pipeline_cancel()


def test_pack_deploy_excludes_local_pixverse_bundle():
    """يتحقق أن حزمة النشر تستبعد .local/pixverse والملفات الحساسة نهائياً."""
    from tools import pack_deploy

    assert pack_deploy.is_forbidden(".local/pixverse/pixverse_polish.py") is True
    assert pack_deploy.is_forbidden(".local/pixverse/accounts_pixverse.json") is True
    assert pack_deploy.is_forbidden(".local/pixverse/pixverse_daily_refresh.py") is True
    files = [rel for rel, _ in pack_deploy.collect(ROOT)]
    assert not any(".local" in rel for rel in files)
    assert not any("accounts_pixverse" in rel for rel in files)


def test_pixverse_polish_messages_overrides_partial_sse(monkeypatch):
    """يتحقق أن الاستعلام النهائي عبر /messages يتفوق على أي نقص في بث SSE ويدعم حقل run_id."""
    import pytest

    polish_path = os.path.join(ROOT, ".local", "pixverse", "pixverse_polish.py")
    if not os.path.isfile(polish_path):
        pytest.skip(".local/pixverse/pixverse_polish.py غير موجود محلياً")

    import importlib.util

    spec = importlib.util.spec_from_file_location("pixverse_polish_local", polish_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _FakeResp:
        def __init__(self, payload, lines=None):
            self._payload = payload
            self._lines = lines or []
            self.status_code = 200

        def json(self):
            return self._payload

        def iter_lines(self, decode_unicode=True):
            return iter(self._lines)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeSess:
        def post(self, url, **kwargs):
            if url.endswith("/sessions"):
                return _FakeResp({"ErrCode": 0, "Resp": {"id": "sess_1"}})
            return _FakeResp({"ErrCode": 0, "Resp": {"id": "run_1"}})

        def get(self, url, **kwargs):
            if "/events" in url:
                return _FakeResp({}, lines=[
                    "event: message.part.delta",
                    'data: {"payload": {"message_id": "m2", "delta": "4. التحديث الأخير فقط."}}',
                    "event: run.finished",
                    'data: {"payload": {}}',
                ])
            return _FakeResp({
                "ErrCode": 0,
                "Resp": {
                    "messages": [
                        {
                            "run_id": "run_1",
                            "message_type": "assistant",
                            "message_subtype": None,
                            "parts": [{"type": "text", "text": "1. البداية\n2. الوسط\n3. الرفع\n4. التحديث الأخير فقط."}],
                        }
                    ],
                    "runs": [{"run_id": "run_1", "status": "completed"}],
                },
            })

    text, err_code, err_msg, run_id = mod._run_chat_once(
        _FakeSess(), "tok_dummy", "u1", "gpt-6.3-astra", "اختبار"
    )
    assert err_code == 0
    assert run_id == "run_1"
    assert text == "1. البداية\n2. الوسط\n3. الرفع\n4. التحديث الأخير فقط."
    assert mod._split_input("\ufeffsys\n\n===USER_INPUT===\nuser") == ("sys", "user")


def test_text_assist_parallel_keys_wins_on_503_and_fast_key(fresh_env, monkeypatch):
    """سباق مفتاحين بالتوازي لـ فلاش الدقيق: لو الأول اتأخر أو رجّع 503، رد الثاني يكسب فوراً."""
    import threading
    import time
    import config
    import text_assist

    monkeypatch.setattr(text_assist, "Config", config.Config)
    km = fresh_env.key_manager
    k1 = "AIzaSy" + ("A" * 33)
    k2 = "AIzaSy" + ("B" * 33)
    km.add_key(k1, "ProjA")
    km.add_key(k2, "ProjB")
    km.set_project_group("ProjA", "G1")
    km.set_project_group("ProjB", "G2")
    monkeypatch.setattr(text_assist, "key_manager", km)
    text_assist._state["thinking_ok"] = True

    monkeypatch.setattr(config.Config, "TEXT_ASSIST_PARALLEL_KEYS", 2, raising=False)
    monkeypatch.setattr(config.Config, "TEXT_ASSIST_PARALLEL_MODE", "order", raising=False)
    monkeypatch.setattr(config.Config, "TEXT_ASSIST_PARALLEL_ALLOW_IN_TESTS", True, raising=False)

    k1_started = threading.Event()

    class _Resp:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self._body = body
            self.headers = {}
            self.text = json.dumps(body)

        def json(self):
            return self._body

    def fake_post(url, json=None, headers=None, timeout=None):
        key = headers["x-goog-api-key"]
        if key == k1:
            k1_started.set()
            time.sleep(0.08)
            return _Resp(503, {"error": {"message": "service unavailable"}})
        k1_started.wait(timeout=1.0)
        return _Resp(200, {"candidates": [{"content": {"parts": [{"text": "نص منظم سريع"}]}}]})

    monkeypatch.setattr(text_assist.requests, "post", fake_post)
    t0 = time.monotonic()
    out, reason = text_assist.generate("sys", "user")
    elapsed = time.monotonic() - t0
    assert out == "نص منظم سريع" and reason is None
    assert elapsed < 1.0


def test_text_assist_parallel_keys_scalable_n3_random_distinct_groups(fresh_env, monkeypatch):
    """يتحقق من مرونة التوسيع لـ 3 مفاتيح مع انتقاء مجموعات/مشاريع مختلفة عشوائياً وبالترتيب."""
    import time
    import config
    import text_assist

    km = fresh_env.key_manager
    k1 = "AIzaSy" + ("1" * 33)
    k2 = "AIzaSy" + ("2" * 33)
    k3 = "AIzaSy" + ("3" * 33)
    k4 = "AIzaSy" + ("4" * 33)
    km.add_key(k1, "P1a")
    km.add_key(k4, "P1b")
    km.add_key(k2, "P2")
    km.add_key(k3, "P3")
    km.set_project_group("P1a", "G1")
    km.set_project_group("P1b", "G1")
    km.set_project_group("P2", "G2")
    km.set_project_group("P3", "G3")
    monkeypatch.setattr(text_assist, "key_manager", km)
    monkeypatch.setattr(text_assist, "Config", config.Config)
    text_assist._state["thinking_ok"] = True

    active = km.get_active_keys(model=config.Config.TEXT_ASSIST_MODEL)
    wave_order = text_assist._select_parallel_keys(active, 3, mode="order")
    assert len(wave_order) == 3
    assert len({k["project_group"] for k in wave_order}) == 3

    wave_rand = text_assist._select_parallel_keys(active, 3, mode="random")
    assert len(wave_rand) == 3
    assert len({k["project_group"] for k in wave_rand}) == 3

    # تشغيل فعلي لـ 3 مفاتيح بالتوازي
    seen_keys = []
    import threading
    lk = threading.Lock()
    monkeypatch.setattr(config.Config, "TEXT_ASSIST_PARALLEL_KEYS", 3, raising=False)
    monkeypatch.setattr(config.Config, "TEXT_ASSIST_PARALLEL_MODE", "random", raising=False)
    monkeypatch.setattr(config.Config, "TEXT_ASSIST_PARALLEL_ALLOW_IN_TESTS", True, raising=False)

    class _OkResp:
        status_code = 200
        headers = {}

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "نجح من السباق الثلاثي"}]}}]}

    def fake_post(url, json=None, headers=None, timeout=None):
        with lk:
            seen_keys.append(headers["x-goog-api-key"])
        return _OkResp()

    monkeypatch.setattr(text_assist.requests, "post", fake_post)
    out, reason = text_assist.generate("sys", "user")
    assert out == "نجح من السباق الثلاثي" and reason is None
    time.sleep(0.05)
    assert len(seen_keys) == 3


def test_panel_exposes_flash_parallel_settings(fresh_env):
    """يتحقق من إتاحة flash_parallel_count (1..8) وflash_parallel_mode في لوحة الإعدادات وتطبيقهما عبر /set."""
    import config
    import panel
    import settings

    settings.reset_cache()
    assert "flash_parallel_count" in panel.SET_WHITELIST
    assert "flash_parallel_mode" in panel.SET_WHITELIST
    assert panel.SET_CONFIG_ATTR["flash_parallel_count"] == "TEXT_ASSIST_PARALLEL_KEYS"
    assert panel.SET_CONFIG_ATTR["flash_parallel_mode"] == "TEXT_ASSIST_PARALLEL_MODE"

    ok1, val1 = panel.validate_setting("flash_parallel_count", "4")
    assert ok1 is True and val1 == 4
    panel.apply_setting("flash_parallel_count", val1)
    assert config.Config.TEXT_ASSIST_PARALLEL_KEYS == 4

    ok2, val2 = panel.validate_setting("flash_parallel_mode", "order")
    assert ok2 is True and val2 == "order"
    panel.apply_setting("flash_parallel_mode", val2)
    assert config.Config.TEXT_ASSIST_PARALLEL_MODE == "order"

    bad_ok, _ = panel.validate_setting("flash_parallel_count", "99")
    assert bad_ok is False


def test_panel_exposes_transcribe_parallel_settings(fresh_env):
    """يتحقق من إتاحة transcribe_parallel_count (1..8) وtranscribe_parallel_mode في لوحة الإعدادات وتطبيقهما عبر /set."""
    import config
    import panel
    import settings

    settings.reset_cache()
    assert "transcribe_parallel_count" in panel.SET_WHITELIST
    assert "transcribe_parallel_mode" in panel.SET_WHITELIST
    assert panel.SET_CONFIG_ATTR["transcribe_parallel_count"] == "TRANSCRIBE_PARALLEL_KEYS"
    assert panel.SET_CONFIG_ATTR["transcribe_parallel_mode"] == "TRANSCRIBE_PARALLEL_MODE"

    ok1, val1 = panel.validate_setting("transcribe_parallel_count", "3")
    assert ok1 is True and val1 == 3
    panel.apply_setting("transcribe_parallel_count", val1)
    assert config.Config.TRANSCRIBE_PARALLEL_KEYS == 3

    ok2, val2 = panel.validate_setting("transcribe_parallel_mode", "order")
    assert ok2 is True and val2 == "order"
    panel.apply_setting("transcribe_parallel_mode", val2)
    assert config.Config.TRANSCRIBE_PARALLEL_MODE == "order"

    bad_ok, _ = panel.validate_setting("transcribe_parallel_count", "99")
    assert bad_ok is False


def test_panel_exposes_tiered_race_settings(fresh_env):
    """يتحقق من إتاحة transcribe_race_mode وtranscribe_tier_wait في لوحة الإعدادات وتطبيقهما عبر /set."""
    import config
    import panel
    import settings

    settings.reset_cache()
    assert "transcribe_race_mode" in panel.SET_WHITELIST
    assert "transcribe_tier_wait" in panel.SET_WHITELIST
    assert panel.SET_CONFIG_ATTR["transcribe_race_mode"] == "TRANSCRIBE_RACE_MODE"
    assert panel.SET_CONFIG_ATTR["transcribe_tier_wait"] == "TRANSCRIBE_TIER_WAIT_SEC"

    ok1, val1 = panel.validate_setting("transcribe_race_mode", "tiered")
    assert ok1 is True and val1 == "tiered"
    panel.apply_setting("transcribe_race_mode", val1)
    assert config.Config.TRANSCRIBE_RACE_MODE == "tiered"

    ok2, val2 = panel.validate_setting("transcribe_tier_wait", "20")
    assert ok2 is True and val2 == 20
    panel.apply_setting("transcribe_tier_wait", val2)
    assert config.Config.TRANSCRIBE_TIER_WAIT_SEC == 20

    bad_ok, _ = panel.validate_setting("transcribe_tier_wait", "999")
    assert bad_ok is False


def test_pixverse_account_pool_cooldown_until_reset():
    """يتحقق أن الحساب المستهلك يُستبعد حتى 00:05 UTC ثم يعود تلقائياً للتجديد اليومي."""
    from datetime import datetime, timedelta, timezone
    import pytest

    pool_path = os.path.join(ROOT, ".local", "pixverse", "pixverse_account_pool.py")
    if not os.path.isfile(pool_path):
        pytest.skip(".local/pixverse/pixverse_account_pool.py غير موجود محلياً")

    import importlib.util

    spec = importlib.util.spec_from_file_location("pixverse_account_pool_local", pool_path)
    pool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pool)

    now = datetime(2026, 12, 17, 10, 0, 0, tzinfo=timezone.utc)
    reset_iso = pool.next_daily_reset_utc_iso(now_utc=now)
    assert reset_iso.startswith("2026-12-18T00:05:00")

    accs = [
        {
            "username": "acc_cooled",
            "active": True,
            "last_total_credits": 0,
            "last_credit_daily": 0,
            "last_credits_checked_at": "2026-12-17T09:00:00+00:00",
            "cooldown_until_utc": reset_iso,
        },
        {
            "username": "acc_ready_daily",
            "active": True,
            "last_total_credits": 30,
            "last_credit_daily": 30,
            "last_credit_package": 0,
            "last_credits_checked_at": "2026-12-17T09:00:00+00:00",
        },
    ]

    picked_before = pool.pick_chat_accounts_order(accs, min_credits=10, now_utc=now)
    assert [a["username"] for a in picked_before] == ["acc_ready_daily"]

    after_reset = datetime(2026, 12, 18, 0, 6, 0, tzinfo=timezone.utc)
    picked_after = pool.pick_chat_accounts_order(accs, min_credits=10, now_utc=after_reset)
    assert {a["username"] for a in picked_after} == {"acc_ready_daily", "acc_cooled"}


def test_panel_pixverse_model_setting_syncs_config_and_env(fresh_env, monkeypatch):
    """التحقق من /set pixverse_model: تحقق القيمة، المزامنة الفورية، والاسترجاع بعد إعادة التشغيل."""
    import config
    import panel

    monkeypatch.delenv("PIXVERSE_CHAT_MODEL", raising=False)
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "gpt-6.3-astra", raising=False)

    assert "pixverse_model" in panel.SET_WHITELIST
    assert panel.SET_CONFIG_ATTR["pixverse_model"] == "PIXVERSE_CHAT_MODEL"

    ok, val = panel.validate_setting("pixverse_model", "claude-fable-5-2")
    assert ok is True and val == "claude-fable-5-2"
    panel.apply_setting("pixverse_model", val)
    assert config.Config.PIXVERSE_CHAT_MODEL == "claude-fable-5-2"
    assert os.environ.get("PIXVERSE_CHAT_MODEL") == "claude-fable-5-2"

    bad_ok, _ = panel.validate_setting("pixverse_model", "invalid-model-xyz")
    assert bad_ok is False

    # محاكاة إعادة إقلاع البوت: إعادة القيم الافتراضية ثم تطبيق settings.json المحفوظة
    monkeypatch.delenv("PIXVERSE_CHAT_MODEL", raising=False)
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "gpt-6.3-astra", raising=False)
    applied = panel.apply_persisted_overrides()
    assert applied >= 1
    assert config.Config.PIXVERSE_CHAT_MODEL == "claude-fable-5-2"
    assert os.environ.get("PIXVERSE_CHAT_MODEL") == "claude-fable-5-2"


def test_local_cli_driver_passes_pixverse_model_and_parses_confirmed_model(monkeypatch):
    """يتحقق أن LocalCliDriver يمرر PIXVERSE_CHAT_MODEL ويلتقط الموديل الفعلي المؤكد من stderr."""
    import config
    import engines

    monkeypatch.setenv("PIXVERSE_CHAT_MODEL", "claude-fable-5-2")
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "claude-fable-5-2", raising=False)

    captured_env = {}

    class _FakeProc:
        def __init__(self, stderr_msg):
            self.returncode = 0
            self._stderr = stderr_msg

        def communicate(self, input=None, timeout=None):
            return "النسخة الذهبية المنظمة بنجاح.", self._stderr

    def make_popen(stderr_msg):
        def _fake_popen(cmd_args, **kwargs):
            captured_env.update(kwargs.get("env") or {})
            return _FakeProc(stderr_msg)

        return _fake_popen

    drv = engines.LocalCliDriver()
    prov_cfg = {
        "type": "local_cli",
        "command": '"python" ".local/pixverse/pixverse_polish.py"',
        "queue": "pixverse_test_env",
        "input_format": "stdin_delimited",
        "timeout_s": 30,
    }

    res1 = drv.complete(
        "pixverse",
        prov_cfg,
        "sys",
        "usr",
        process_factory=make_popen("[pixverse] ok model=claude-fable-5-2 account=u1 elapsed=1.2s deducted=5 remaining=25\n"),
    )
    assert captured_env.get("PIXVERSE_CHAT_MODEL") == "claude-fable-5-2"
    assert res1.status == "ok"
    assert res1.model == "claude-fable-5-2"

    # لو الموديل الفعلي المؤكد في stderr مختلف، يُعتمد المؤكد لا الافتراض
    res2 = drv.complete(
        "pixverse",
        prov_cfg,
        "sys",
        "usr",
        process_factory=make_popen("[pixverse] ok model=gpt-6.3-astra account=u1 elapsed=1.1s deducted=5 remaining=20\n"),
    )
    assert res2.status == "ok"
    assert res2.model == "gpt-6.3-astra"


def test_delivery_dynamic_waiting_footer_live_fallback_and_model_proof(fresh_env, monkeypatch, capsys):
    """يتحقق من رسالة الانتظار الديناميكية + التحديث الحي عند الارتداد + إثبات الموديل في تليجرام والكونسول."""
    import threading
    import time
    import config
    import delivery
    import engines
    import pipeline_config

    monkeypatch.setenv("PIXVERSE_CHAT_MODEL", "claude-fable-5-2")
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "claude-fable-5-2", raising=False)

    pipe_doc = {
        "version": 1,
        "display": {
            "mode": "single_live",
            "show_stages": ["proposers", "final"],
            "edit_interval_s": 0.0,
            "icons": {"flash_lite": "⚡", "pixverse": "🎬", "shelby": "🦙"},
        },
        "providers": {
            "flash_lite": {"type": "gemini_api", "model": "gemini-3.5-flash-lite", "timeout_s": 40},
            "pixverse": {"type": "local_cli", "command": "cmd_pix", "queue": "pixverse", "timeout_s": 120},
            "shelby": {"type": "local_cli", "command": "cmd_sh", "queue": "gpu", "timeout_s": 180},
        },
        "stages": [
            {
                "name": "proposers",
                "enabled": True,
                "prompt": "polish",
                "inputs": ["raw"],
                "min_success": 1,
                "calls": [{"provider": "flash_lite", "label": "فلاش دقيق"}],
            },
            {
                "name": "final",
                "enabled": True,
                "prompt": "synthesis",
                "inputs": ["raw", "proposers"],
                "min_success": 1,
                "calls": [
                    {"provider": "pixverse", "label": "سبك فيرس", "priority": True},
                    {"provider": "shelby", "label": "سبك شلبي", "only_if_previous_failed": True},
                ],
            },
        ],
    }
    with open(config.Config.PIPELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(pipe_doc, f, ensure_ascii=False)
    pipeline_config.get(force=True)

    class _LiveSender:
        def __init__(self):
            self.sent = []
            self.edited = []

        def send_text(self, text, reply_to_id=None, parse_mode=None, reply_markup=None, **kwargs):
            mid = len(self.sent) + 200
            self.sent.append({"mid": mid, "text": text})
            return mid

        def edit_text(self, msg_id, text, parse_mode=None, reply_markup=None, **kwargs):
            self.edited.append({"mid": msg_id, "text": text})
            return True

    # 1) نجاح فيرس المباشر + إثبات الموديل في تليجرام والكونسول
    monkeypatch.setattr(
        engines,
        "complete",
        lambda prov, cfg, sys_p, usr_p, **opts: engines.EngineResult(
            "ok",
            text="نسخة ذهبية منسقة بعناية عبر فيرس.",
            provider=prov,
            model="claude-fable-5-2",
            elapsed_s=0.15,
        ),
    )

    sender1 = _LiveSender()
    res1 = {"title": "فحص فيرس الحي", "raw": "كلام طويل لاختبار عدم مطابقة التطابق التام هنا فقط"}
    th1 = delivery._deliver_synthesizer(
        raw=res1["raw"],
        polished="مسودة أولية سريعة من فلاش",
        role_id="general",
        gl=None,
        l2=None,
        session_name="sess1",
        sender=sender1,
        anchor=1,
        local_polish_fn=None,
        t0_flow=time.monotonic(),
        gemini_elapsed=0.3,
        res_lock=threading.Lock(),
        result=res1,
        _bg_finalize=lambda *a, **kw: None,
    )
    th1.join(timeout=4.0)

    out1 = capsys.readouterr().out
    assert sender1.sent, "يجب إرسال رسالة الانتظار الأولية"
    init_msg = sender1.sent[0]["text"]
    assert "سبك فيرس" in init_msg
    assert "claude-fable-5-2" in init_msg
    assert "120ث" in init_msg
    assert "مع شلبي (مهلة 180ث)" not in init_msg

    assert sender1.edited, "يجب تعديل الرسالة بالنتيجة النهائية"
    final_msg = sender1.edited[-1]["text"]
    assert "[🎬 سبك فيرس · claude-fable-5-2]" in final_msg
    assert "🎬 سبك فيرس (claude-fable-5-2):" in final_msg
    assert "claude-fable-5-2" in out1

    # 2) ارتداد فيرس -> شلبي: تحديث حي خطوة بخطوة في تليجرام
    def fake_complete_fallback(prov, cfg, sys_p, usr_p, **opts):
        if prov == "pixverse":
            return engines.EngineResult("try_next", error="رصيد فيرس انتهى", provider=prov, elapsed_s=0.1)
        return engines.EngineResult(
            "ok",
            text="نسخة بديلة منسقة بعناية عبر شلبي المحلي.",
            provider=prov,
            model="shelby",
            elapsed_s=0.2,
        )

    monkeypatch.setattr(engines, "complete", fake_complete_fallback)
    sender2 = _LiveSender()
    res2 = {"title": "فحص الارتداد الحي", "raw": "كلام طويل لاختبار ارتداد سبك فيرس إلى شلبي"}
    th2 = delivery._deliver_synthesizer(
        raw=res2["raw"],
        polished="مسودة أولية سريعة من فلاش",
        role_id="general",
        gl=None,
        l2=None,
        session_name="sess2",
        sender=sender2,
        anchor=2,
        local_polish_fn=None,
        t0_flow=time.monotonic(),
        gemini_elapsed=0.3,
        res_lock=threading.Lock(),
        result=res2,
        _bg_finalize=lambda *a, **kw: None,
    )
    th2.join(timeout=4.0)

    edited_texts = [e["text"] for e in sender2.edited]
    assert any(
        ("تعذر" in t and "سبك فيرس" in t and "سبك شلبي" in t and "180ث" in t)
        for t in edited_texts
    ), f"لم يظهر تحديث الانتظار الحي للارتداد: {edited_texts}"
    assert "[🦙 شلبي]" in edited_texts[-1]


def test_deliver_direct_final_skips_prelim_flash_and_runs_pixverse(fresh_env, monkeypatch):
    """عند تعطيل proposers/polishers في pipeline.json يتخطى فلاش التمهيدي (0 نداء) ويبدأ سبك فيرس مباشرة، ويعود تلقائياً لو أُعيد التفعيل."""
    import shutil
    import config
    import delivery
    import engines
    import pipeline_config

    shutil.copyfile(os.path.join(ROOT, "pipeline.example.json"), config.Config.PIPELINE_FILE)
    monkeypatch.setenv("PIXVERSE_POLISH_CMD", '"python" "pixverse_polish.py"')
    monkeypatch.setenv("LOCAL_POLISH_CMD", '"python" "shelby_polish.py"')
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "gpt-6.3-astra", raising=False)
    monkeypatch.delenv("PIXVERSE_CHAT_MODEL", raising=False)
    pipeline_config.get(force=True)

    polish_calls = []

    def spy_polish(*a, **k):
        polish_calls.append(a)
        return "مسودة فلاش تجريبية", None

    class _SpySender:
        def __init__(self):
            self.sent = []
            self.edited = []

        def send_text(self, text, reply_to_id=None, parse_mode=None, reply_markup=None, **kwargs):
            mid = len(self.sent) + 300
            self.sent.append({"mid": mid, "text": text})
            return mid

        def edit_text(self, msg_id, text, parse_mode=None, reply_markup=None, **kwargs):
            self.edited.append({"mid": msg_id, "text": text})
            return True

    engine_calls = []

    def fake_complete(prov, cfg, sys_p, usr_p, **opts):
        engine_calls.append((prov, usr_p))
        if prov == "pixverse":
            return engines.EngineResult(
                "ok",
                text="نسخة ذهبية مباشرة على الخام بدون مسودة مبدئية.",
                provider=prov,
                model="gpt-6.3-astra",
                elapsed_s=0.12,
            )
        raise AssertionError(f"unexpected provider call: {prov}")

    monkeypatch.setattr(engines, "complete", fake_complete)
    delivery.reset_pipeline_cancel()
    try:
        # 1) الوضع المباشر في pipeline.example.json (proposers=false): 0 نداءات فلاش تمهيدية
        sender1 = _SpySender()
        res1 = delivery.deliver(
            raw_text="ده نص خام اختباري للتأكد من الدخول على سبك فيرس مباشرة بدون فلاش.",
            model="gemini-4-hydrogen",
            key_name="Project 1",
            info={},
            sender=sender1,
            polish_fn=spy_polish,
            title_fn=lambda *a, **k: "عنوان مباشر",
            archive_entry=False,
        )
        t1 = res1.get("compare_thread")
        assert t1 is not None
        t1.join(timeout=6.0)

        assert polish_calls == [], f"يجب تخطي فلاش التمهيدي تماماً في الوضع المباشر: {polish_calls}"
        assert len(engine_calls) == 1 and engine_calls[0][0] == "pixverse"
        assert "المطلوب: نظّم أصل التفريغ الصوتي الخام" in engine_calls[0][1]

        wait_msgs = [m["text"] for m in sender1.sent]
        assert any(("سبك فيرس" in t and "gpt-6.3-astra" in t and "120ث" in t) for t in wait_msgs), wait_msgs
        assert not any("تعذرت مسودة جيميني المبدئية" in t for t in wait_msgs), wait_msgs

        assert res1["polished"] == "نسخة ذهبية مباشرة على الخام بدون مسودة مبدئية."
        assert res1["_rescue_pending"] is False
        assert sender1.edited and "[🎬 سبك فيرس · gpt-6.3-astra]" in sender1.edited[-1]["text"]

        # 2) مرونة كاملة: إعادة تفعيل proposers يعيد التمهيدي تلقائياً بدون تعديل كود
        with open(config.Config.PIPELINE_FILE, "r", encoding="utf-8") as f:
            doc = json.load(f)
        for st in doc["stages"]:
            if st["name"] == "proposers":
                st["enabled"] = True
        with open(config.Config.PIPELINE_FILE, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        pipeline_config.get(force=True)

        sender2 = _SpySender()
        res2 = delivery.deliver(
            raw_text="ده نص خام اختباري للتأكد من رجوع فلاش التمهيدي عند تفعيل المرحلة.",
            model="gemini-4-hydrogen",
            key_name="Project 1",
            info={},
            sender=sender2,
            polish_fn=spy_polish,
            title_fn=lambda *a, **k: "عنوان مزدوج",
            archive_entry=False,
        )
        t2 = res2.get("compare_thread")
        assert t2 is not None
        t2.join(timeout=6.0)
        assert len(polish_calls) == 1, "عند تفعيل proposers يجب استدعاء التمهيدي تلقائياً"
    finally:
        delivery.reset_pipeline_cancel()


def test_delivery_passes_full_stage_deadline_340s_and_call_timeout_120s(fresh_env, monkeypatch):
    """منع قص مهلة المرحلة إلى 60ث: التحقق أن delivery تمرر ميزانية final الكاملة (340ث) ومهلة pixverse الكاملة (120ث)."""
    import shutil
    import config
    import delivery
    import engines
    import pipeline_config
    import pipeline_runner

    shutil.copyfile(os.path.join(ROOT, "pipeline.example.json"), config.Config.PIPELINE_FILE)
    monkeypatch.setenv("PIXVERSE_POLISH_CMD", '"python" "pixverse_polish.py"')
    monkeypatch.setenv("LOCAL_POLISH_CMD", '"python" "shelby_polish.py"')
    pipeline_config.get(force=True)

    seen_stage_deadlines = []
    seen_call_timeouts = {}

    orig_run_stage = pipeline_runner.run_stage

    def wrapped_run_stage(*args, **kwargs):
        seen_stage_deadlines.append((kwargs.get("stage_name"), kwargs.get("deadline_s")))
        return orig_run_stage(*args, **kwargs)

    def fake_complete(prov, cfg, sys_p, usr_p, **opts):
        seen_call_timeouts[prov] = opts.get("timeout_s")
        if prov == "pixverse":
            return engines.EngineResult(
                "ok",
                text="نسخة ذهبية كاملة بمهلة 120ث غير مقصوصة.",
                provider=prov,
                model="gpt-6.3-astra",
                elapsed_s=0.1,
            )
        raise AssertionError(f"unexpected fallback call: {prov}")

    monkeypatch.setattr(pipeline_runner, "run_stage", wrapped_run_stage)
    monkeypatch.setattr(engines, "complete", fake_complete)
    delivery.reset_pipeline_cancel()
    try:
        sender = _DummySender()
        res = delivery.deliver(
            raw_text="ده نص خام طويل شوية للتأكد أن المرحلة النهائية تستلم مهلة 340ث ومهلة فيرس 120ث كاملة.",
            model="gemini-4-hydrogen",
            key_name="Project 1",
            info={},
            sender=sender,
            title_fn=lambda *a, **k: "فحص المهلة الكاملة",
            archive_entry=False,
        )
        t = res.get("compare_thread")
        assert t is not None
        t.join(timeout=6.0)

        assert seen_stage_deadlines, "يجب تسجيل مهلة run_stage"
        st_name, st_dl = seen_stage_deadlines[-1]
        assert st_name == "final"
        assert st_dl is not None and 330.0 <= st_dl <= 340.0, f"المهلة ما زالت مقصوصة! {st_dl}"
        assert seen_call_timeouts.get("pixverse") is not None and seen_call_timeouts["pixverse"] >= 115.0, seen_call_timeouts
        assert res["polished"] == "نسخة ذهبية كاملة بمهلة 120ث غير مقصوصة."
    finally:
        delivery.reset_pipeline_cancel()
