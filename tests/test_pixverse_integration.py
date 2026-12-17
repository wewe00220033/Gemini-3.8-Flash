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
