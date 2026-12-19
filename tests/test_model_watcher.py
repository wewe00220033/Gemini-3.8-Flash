# -*- coding: utf-8 -*-
"""اختبارات مراقب موديلات Gemini الجديدة (model_watcher.py) وأرشفة المفاتيح المرفوضة دائماً (keys_removed.json)."""
import json
import os


def _fake_models_resp(items, status=200):
    class _R:
        status_code = status

        def json(self):
            return {"models": items}

    return _R()


def test_model_watcher_silent_seed_then_new_hourly_remind_and_72h_expire(fresh_env, monkeypatch):
    import model_watcher

    km = fresh_env.key_manager
    k1 = "AIzaSy" + "A" * 33
    km.add_key(k1, "P1")
    monkeypatch.setattr(model_watcher, "key_manager", km)
    monkeypatch.setattr(model_watcher, "Config", fresh_env.Config)
    monkeypatch.setattr(fresh_env.Config, "MODEL_WATCHER_REMIND_SECONDS", 3600, raising=False)
    monkeypatch.setattr(fresh_env.Config, "MODEL_WATCHER_MAX_HOURS", 72, raising=False)
    monkeypatch.setattr(
        fresh_env.Config,
        "MODEL_WATCHER_STATE_FILE",
        os.path.join(fresh_env.Config.DATA_DIR, "state", "model_watcher.json"),
        raising=False,
    )

    sent = []

    def send_fn(text, markup):
        sent.append((text, markup))
        return True

    base_models = [
        {"name": "models/gemini-4-hydrogen", "displayName": "Gemini 4 Hydrogen", "inputTokenLimit": 1000000, "outputTokenLimit": 65536, "thinking": True},
        {"name": "models/gemini-3.6-flash", "displayName": "Gemini 3.6 Flash", "inputTokenLimit": 1000000, "outputTokenLimit": 65536, "thinking": True},
    ]
    monkeypatch.setattr(model_watcher.requests, "get", lambda *a, **kw: _fake_models_resp(base_models))

    t0 = 1_700_000_000.0
    # 1. أول تشغيل صامت: يحفظ القديم بدون أي رسالة
    r1 = model_watcher.check_once(send_fn=send_fn, now=t0)
    assert r1["ok"] and r1["seeded"] and r1["count"] == 2 and r1["new"] == 0
    assert sent == []

    # 2. ظهور موديلين جديدين → إشعار فوري لكل واحد مع نص عادي + رابط + زر ✅ شوفته
    with_new = base_models + [
        {"name": "models/gemini-5-nova", "displayName": "Gemini 5 Nova", "description": "Fast multimodal", "inputTokenLimit": 2000000, "outputTokenLimit": 65536, "thinking": True},
        {"name": "models/gemini-5-mini", "displayName": "Gemini 5 Mini", "description": "Lightweight", "inputTokenLimit": 1000000, "outputTokenLimit": 32768, "thinking": False},
    ]
    monkeypatch.setattr(model_watcher.requests, "get", lambda *a, **kw: _fake_models_resp(with_new))
    r2 = model_watcher.check_once(send_fn=send_fn, now=t0 + 1800)
    assert r2["ok"] and r2["new"] == 2 and r2["reminded"] == 2
    assert len(sent) == 2
    txt0, mk0 = sent[0]
    assert "gemini-5-nova" in txt0 and "https://ai.google.dev/gemini-api/docs/models" in txt0
    cb0 = mk0["inline_keyboard"][0][0]["callback_data"]
    assert cb0.startswith("mw:a:") and len(cb0.encode("utf-8")) <= 64

    # 3. بعد نص ساعة (1800ث) لا يوجد تذكير مكرر
    r3 = model_watcher.check_once(send_fn=send_fn, now=t0 + 3600)
    assert r3["reminded"] == 0 and len(sent) == 2

    # 4. بعد ساعة (3600ث من آخر إشعار) يعيد التذكير للاثنين
    r4 = model_watcher.check_once(send_fn=send_fn, now=t0 + 1800 + 3600)
    assert r4["reminded"] == 2 and len(sent) == 4
    assert "تذكير" in sent[2][0]

    # 5. تأكيد مشاهدة واحد → يقف تذكيره فقط، وبعد 72 ساعة يتوقف الثاني تلقائياً
    ok_seen, m_id = model_watcher.mark_seen("gemini-5-nova", now=t0 + 6000)
    assert ok_seen and m_id == "gemini-5-nova"
    r5 = model_watcher.check_once(send_fn=send_fn, now=t0 + 1800 + 7200)
    assert r5["reminded"] == 1 and "gemini-5-mini" in sent[-1][0]

    r6 = model_watcher.check_once(send_fn=send_fn, now=t0 + 1800 + 73 * 3600)
    assert r6["reminded"] == 0
    st = model_watcher.load_state()
    assert st["models"]["gemini-5-nova"]["status"] == "seen"
    assert st["models"]["gemini-5-mini"]["status"] == "expired"


def test_model_watcher_double_confirm_callbacks(fresh_env, monkeypatch):
    import model_watcher
    import telegram_bot

    km = fresh_env.key_manager
    km.add_key("AIzaSy" + "B" * 33, "P1")
    monkeypatch.setattr(model_watcher, "key_manager", km)
    monkeypatch.setattr(model_watcher, "Config", fresh_env.Config)
    monkeypatch.setattr(
        fresh_env.Config,
        "MODEL_WATCHER_STATE_FILE",
        os.path.join(fresh_env.Config.DATA_DIR, "state", "model_watcher.json"),
        raising=False,
    )

    monkeypatch.setattr(model_watcher.requests, "get", lambda *a, **kw: _fake_models_resp([{"name": "models/m-old"}]))
    model_watcher.check_once(now=100.0)
    monkeypatch.setattr(model_watcher.requests, "get", lambda *a, **kw: _fake_models_resp([{"name": "models/m-old"}, {"name": "models/m-new"}]))
    model_watcher.check_once(send_fn=lambda t, m: True, now=200.0)
    sid = model_watcher.load_state()["models"]["m-new"]["short_id"]

    markups = []
    monkeypatch.setattr(telegram_bot, "edit_telegram_reply_markup", lambda tok, cid, mid, reply_markup=None: markups.append(reply_markup))

    # ضغط ✅ شوفته -> يظهر نعم / لا
    ans1 = telegram_bot._dispatch_callback("tok", "123", 10, f"mw:a:{sid}")
    assert "نعم" in ans1 and len(markups[-1]["inline_keyboard"][0]) == 2
    assert markups[-1]["inline_keyboard"][0][0]["callback_data"] == f"mw:y:{sid}"
    assert markups[-1]["inline_keyboard"][0][1]["callback_data"] == f"mw:n:{sid}"

    # ضغط لا -> يرجع زر شوفته ويبقى new
    telegram_bot._dispatch_callback("tok", "123", 10, f"mw:n:{sid}")
    assert markups[-1]["inline_keyboard"][0][0]["callback_data"] == f"mw:a:{sid}"
    assert model_watcher.load_state()["models"]["m-new"]["status"] == "new"

    # ضغط نعم -> يصير seen وتشال الأزرار
    ans3 = telegram_bot._dispatch_callback("tok", "123", 10, f"mw:y:{sid}")
    assert "وقف التذكير" in ans3 and markups[-1] is None
    assert model_watcher.load_state()["models"]["m-new"]["status"] == "seen"


def test_model_watcher_network_error_preserves_state(fresh_env, monkeypatch):
    import model_watcher

    km = fresh_env.key_manager
    km.add_key("AIzaSy" + "C" * 33, "P1")
    monkeypatch.setattr(model_watcher, "key_manager", km)
    monkeypatch.setattr(model_watcher, "Config", fresh_env.Config)
    monkeypatch.setattr(
        fresh_env.Config,
        "MODEL_WATCHER_STATE_FILE",
        os.path.join(fresh_env.Config.DATA_DIR, "state", "model_watcher.json"),
        raising=False,
    )

    monkeypatch.setattr(model_watcher.requests, "get", lambda *a, **kw: _fake_models_resp([{"name": "models/m1"}]))
    model_watcher.check_once(now=100.0)

    def _boom(*a, **kw):
        raise TimeoutError("read timeout")

    monkeypatch.setattr(model_watcher.requests, "get", _boom)
    res = model_watcher.check_once(now=200.0)
    assert res["ok"] is False and "TimeoutError" in res["error"]
    st = model_watcher.load_state()
    assert st["seeded"] is True and "m1" in st["models"] and "TimeoutError" in st["last_error"]


def test_permanent_invalid_keys_archived_to_keys_removed_json(fresh_env, monkeypatch):
    km = fresh_env.key_manager
    removed_path = os.path.join(fresh_env.Config.DATA_DIR, "keys_removed.json")
    monkeypatch.setattr(fresh_env.Config, "KEYS_REMOVED_FILE", removed_path, raising=False)

    k_free = "AIzaSy" + "1" * 33
    k_sa = "AIzaSy" + "2" * 33
    k_temp = "AIzaSy" + "3" * 33
    k_ok = "AIzaSy" + "4" * 33

    km.add_key(k_free, "Project 24")
    km.add_key(k_sa, "Project 20")
    km.add_key(k_temp, "Project 99")
    km.add_key(k_ok, "Project 1")

    # 1. نقل فوري عند سبب دائم (free tier disabled)
    km.mark_key_invalid(k_free, reason="The Gemini API free tier is not available for this project.")
    assert all(k["key"] != k_free for k in km.data["keys"])

    # 2. مفتاح مسجل مسبقاً كـ invalid بسبب دائم -> ينتقل عند الإقلاع بـ archive_permanent_invalid_keys
    for k in km.data["keys"]:
        if k["key"] == k_sa:
            k["status"] = "invalid"
            k["invalid_reason"] = "The bound service account is deleted or disabled."
    moved = km.archive_permanent_invalid_keys()
    assert moved == ["Project 20"]
    assert all(k["key"] != k_sa for k in km.data["keys"])

    # 3. سبب غير قاطع يبقى مقفول 24 ساعة في keys.json
    km.mark_key_invalid(k_temp, reason="API key not valid")
    assert any(k["key"] == k_temp and k["status"] == "invalid" for k in km.data["keys"])

    # 4. التحقق من حفظ كلا المفتاحين الدائمين في keys_removed.json بدون مسح
    with open(removed_path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    names = [x["name"] for x in doc["removed"]]
    assert names == ["Project 24", "Project 20"]
    assert doc["removed"][0]["key"] == k_free
    assert "free tier" in doc["removed"][0]["invalid_reason"].lower()
