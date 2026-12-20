# -*- coding: utf-8 -*-
"""اختبارات المرحلة P4-03 / P4-04: الذاكرة الديناميكية، الشات الحر، البحث، والرسالة التالتة الذكية 🧠."""

import os
import json
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import archive
import assistant
import autothread
import clock
import config
import delivery
import memory
import pipeline_config
import pipeline_runner
import prompts
import sessions
import telegram_bot
import text_assist
import transcriber
import voice_queue


class _FakeSender:
    def __init__(self, start_mid=500):
        self.sent = []
        self.edited = []
        self.deleted = []
        self._mid = start_mid

    def send_text(self, text, reply_to_id=None, parse_mode="HTML"):
        self._mid += 1
        self.sent.append({"mid": self._mid, "text": text, "reply_to": reply_to_id, "mode": parse_mode})
        return self._mid

    def edit_text(self, message_id, text, parse_mode="HTML"):
        self.edited.append({"mid": message_id, "text": text, "mode": parse_mode})
        return True

    def delete_text(self, message_id):
        self.deleted.append(message_id)
        return True


def _reset_telegram_test_state():
    with assistant._lock:
        assistant._free_history.clear()


def test_static_constants_removed_and_defaults_updated(fresh_env):
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert not os.path.exists(os.path.join(repo_root, "roles.json"))
    for forbidden in ("أنس", "أروى", "ليديا", "تسنيم", "صلاح الدين"):
        assert forbidden not in config.Config.SYSTEM_PROMPT
        assert forbidden not in prompts._POLISH_COMMON

    # الإبقاء على القواعد الأسلوبية العامة التي تم اختبارها في Phase 4
    assert "الـ Model" in prompts._POLISH_COMMON
    assert "الـ Output" in prompts._POLISH_COMMON
    assert "'انتي' بالياء للمؤنث" in prompts._POLISH_COMMON

    assert config.Config.THREAD_GAP_SEC == 900
    assert config.Config.THREAD_DISCOURSE_GAP_SEC == 300
    assert config.Config.THREAD_PENDING_TTL_SEC == 1800
    assert config.Config.SHORT_VOICE_WORDS == 45

    gen_hdr = delivery.polished_message_html("تجربة سريعة", "general", thread_badge="سلسلة 2/5")
    assert "دور: عام" not in gen_hdr

    dev_hdr = delivery.polished_message_html("تجربة سريعة", "dev")
    assert "دور:" in dev_hdr

    syn_hdr = delivery.synthesizer_final_message_html("نسخة ذهبية", role_id="general")
    assert "دور: عام" not in syn_hdr
    assert "سلسلة" not in syn_hdr


def test_short_voice_blocks_mindmap_and_skips_polishers(fresh_env, monkeypatch, tmp_path):
    p_prompt = prompts.compose_prompt("polish", "general", "فويس قصير سريع", short_mode=True)
    s_sys, s_usr = prompts.compose_synthesis_prompt("فويس قصير سريع", drafts=[("نسخة", "نسخة أولى")], role_id="general")
    assert "خريطة ذهنية" in p_prompt
    assert "خريطة ذهنية" in s_sys

    pipe_path = tmp_path / "pipeline.json"
    pipe_doc = {
        "version": 1,
        "providers": {
            "flash_lite": {"type": "gemini", "model": "gemini-2.5-flash-lite"},
            "shelby": {"type": "gemini", "model": "gemini-2.5-flash"},
        },
        "stages": [
            {
                "name": "proposers",
                "enabled": True,
                "calls": [
                    {"id": "p1", "provider": "flash_lite", "label": "فلاش", "precomputed": "polished"},
                    {"id": "p2", "provider": "flash_lite", "label": "فلاش إضافي"},
                ],
            },
            {"name": "polishers", "enabled": True, "calls": [{"id": "pol", "provider": "shelby", "label": "صقل"}]},
            {"name": "final", "enabled": True, "prompt": "synthesis", "calls": [{"id": "fin", "provider": "shelby", "label": "سبك"}]},
        ],
    }
    pipe_path.write_text(json.dumps(pipe_doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config.Config, "PIPELINE_FILE", str(pipe_path))
    pipeline_config.reset_cache()

    stage_runs = []
    title_calls = []

    def _fake_run_stage(stage_name, stage_config, **kwargs):
        calls_cfg = stage_config.get("calls") or []
        stage_runs.append((stage_name, [c.get("id") for c in calls_cfg]))
        res_calls = [
            pipeline_runner.CallResult(
                call_id=c.get("id", "c"),
                provider=c.get("provider", "p"),
                model="m",
                status="done",
                text="فويس قصير مرتب",
                label=c.get("label", "l"),
            )
            for c in calls_cfg
        ]
        return pipeline_runner.StageResult(
            stage_name=stage_name,
            status="done",
            calls=res_calls,
            final_output="فويس قصير مرتب نهائي",
        )

    monkeypatch.setattr(pipeline_runner, "run_stage", _fake_run_stage)
    monkeypatch.setattr(sessions, "propose_title", lambda *a, **kw: title_calls.append(1) or ("عنوان", "m"))

    sender = _FakeSender()
    res = delivery.deliver(
        "فويس قصير عن إعداد البوت الآن",
        "gemini-3-flash",
        "K1",
        {"elapsed": 1.0},
        sender,
        reply_to_id=10,
        polish_fn=lambda txt, role_id="general", gl=None: ("فويس قصير مرتب", "gemini-2.5-flash-lite"),
        thread_meta={"chat_id": "77", "msg_id": 10},
    )
    assert res.get("polished") == "فويس قصير مرتب"
    delivery.wait_background_threads(timeout=5.0)
    assert title_calls == []
    assert "polishers" not in [st for st, _ in stage_runs]
    proposers_runs = [ids for st, ids in stage_runs if st == "proposers"]
    for ids in proposers_runs:
        assert "p2" not in ids


def test_dynamic_memory_bootstrap_always_on_rewrite_and_layer_a(fresh_env, monkeypatch, tmp_path):
    fake_entries = [
        {"meta": "2026-12-01 · dev", "raw": "بشتغل على FastAPI و Nginx في VPS", "polished": "بشتغل على `FastAPI` و `Nginx` في `VPS`"},
        {"meta": "2026-12-02 · notes", "raw": "اتكلم معايا بالمصري دايماً يا صاحبي", "polished": "اتكلم بالمصري دائماً في `Pterodactyl`"},
    ]
    monkeypatch.setattr(archive, "last_entries", lambda n=40: list(fake_entries))

    pipe_path = tmp_path / "pipeline.json"
    pipe_path.write_text(json.dumps({"version": 1, "memory": {"enabled": False}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config.Config, "PIPELINE_FILE", str(pipe_path))
    pipeline_config.reset_cache()

    gen_calls = []

    def _fake_gen(sys_txt, usr_txt, use_search=False):
        gen_calls.append((sys_txt, usr_txt))
        return (
            "## الهوية والأسلوب\n- يفضّل المصرية.\n\n"
            "## المشاريع والقرارات الجارية\n- تطوير بوت Telegram.\n\n"
            "## الأسماء والمصطلحات المعتمدة\n- `FastAPI`, `Nginx`, `Pterodactyl`\n\n"
            "## قيد الملاحظة (مؤقت)\n- متابعة اختبار الميموري.",
            None,
        )

    assert memory.ensure_bootstrapped(generate_fn=_fake_gen) is True
    assert os.path.isfile(memory.dynamic_profile_path())
    assert len(gen_calls) == 1

    # حتى لو pipeline.json فيه memory.enabled=false -> auto_owner_context يقرأ البروفايل
    ctx = memory.auto_owner_context({"enabled": False})
    assert ctx and "FastAPI" in ctx and "Pterodactyl" in ctx

    # طبقة A تستقبل التلميح الديناميكي تحت سقف 600 حرف
    hints = memory.layer_a_hints(max_chars=180)
    assert len(hints) <= 180 and ("FastAPI" in hints or "Nginx" in hints)
    t_prompt = transcriber.transcription_prompt()
    assert len(t_prompt) - len(config.Config.SYSTEM_PROMPT) <= config.Config.TRANSCRIBE_LAYER_A_MAX_CHARS
    assert "FastAPI" in t_prompt or "Nginx" in t_prompt

    # الوضع الافتراضي deferred: 0 مكالمات LLM في المسار الساخن، والمرة الثامنة تسجل rewrite_due=True ثم تنفذ بالكاتب الخلفي
    for i in range(7):
        assert memory.record_voice_turn(f"ملاحظة عادية رقم {i} حول Docker", entry_id=f"e{i}", generate_fn=_fake_gen) is False
    assert len(gen_calls) == 1

    assert memory.record_voice_turn("ملاحظة ثامنة حول Prometheus و Grafana", entry_id="e8", generate_fn=_fake_gen) is False
    assert len(gen_calls) == 1
    assert memory._load_mem_state().get("rewrite_due") is True
    assert memory.process_pending_profile_rewrite(generate_fn=_fake_gen) is True
    assert len(gen_calls) == 2
    assert memory._load_mem_state().get("rewrite_due") is False

    # تعطيل MEMORY_ENABLED=0 يعطّل القراءة والتلميح بالكامل
    monkeypatch.setattr(config.Config, "MEMORY_ENABLED", False)
    assert memory.auto_owner_context({"enabled": True}) is None
    assert memory.layer_a_hints() == ""


def test_dynamic_memory_anti_poisoning_and_redaction(fresh_env, monkeypatch):
    assert memory.is_external_material("🗣️1: أهلاً\n🗣️2: أهلاً بك") is True
    assert memory.is_external_material("رسالة محولة", is_forwarded=True) is True
    assert memory.is_external_material("نص ملصوق", is_pasted=True) is True

    calls = []
    assert memory.record_voice_turn("🗣️1: السلام عليكم\n🗣️2: وعليكم السلام", generate_fn=lambda *a, **kw: calls.append(1) or ("x", None)) is False
    assert len(calls) == 0

    # منع الانهيار المفاجئ (>70% اختفاء)
    assert memory.validate_profile_text("ملخص صغير فقط في التحديث الجديد", old_text="بند مهم جداً\n" * 40) is None

    # حجب الأسرار وتطبيق سقف 80 سطر / 6KB
    leaked = "## الهوية والأسلوب\nAIzaSyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n" + "\n".join(f"- سطر {i}" for i in range(110))
    safe = memory.validate_profile_text(leaked, old_text="")
    assert safe is not None
    assert "AIzaSy" not in safe
    assert len(safe.splitlines()) <= memory.PROFILE_MAX_LINES
    assert len(safe.encode("utf-8")) <= memory.PROFILE_MAX_BYTES

    clean, delta = memory.parse_and_strip_profile_delta("إجابة مباشرة\n<profile_delta>يفضل الرد المختصر</profile_delta>\nنهاية")
    assert "<profile_delta>" not in clean
    assert "إجابة مباشرة" in clean and "نهاية" in clean
    assert delta == "يفضل الرد المختصر"


def test_slashless_single_word_vs_free_chat_search_and_paste(fresh_env, monkeypatch):
    _reset_telegram_test_state()
    fc = clock.FakeClock(1700020000.0)
    clock.use(fc)
    try:
        monkeypatch.setattr(telegram_bot.Config, "PLAN_SYNC_FOR_TESTS", True)
        monkeypatch.setattr(telegram_bot.Config, "FREE_CHAT_ENABLED", True)

        sent = []
        edited = []
        actions = []
        monkeypatch.setattr(telegram_bot, "send_telegram_message", lambda tok, cid, txt, reply_to_id=None, parse_mode=None: (sent.append((txt, reply_to_id)), len(sent))[1])
        monkeypatch.setattr(telegram_bot, "send_html_get_id", lambda tok, cid, txt, reply_to_id=None, reply_markup=None, disable_notification=False, **kw: (sent.append((txt, reply_to_id)), len(sent))[1])
        monkeypatch.setattr(telegram_bot, "_edit_plain_text", lambda tok, cid, mid, txt: edited.append((mid, txt)) or True)
        monkeypatch.setattr(telegram_bot, "send_chat_action", lambda tok, cid, action="typing": actions.append(action) or True)

        # 1) كلمة واحدة "حالة" تشغّل /status، بينما جملة تبدأ بـ"حالة السيرفر..." تدخل الشات الحر
        telegram_bot.handle_text("tok", "999", {"message_id": 1, "date": fc.now()}, "حالة")
        assert sent and ("الحالة" in sent[-1][0] or "الـ Quota" in sent[-1][0] or "لوحة" in sent[-1][0])

        # payload البحث يفعل tools=[{"google_search": {}}]
        payload_search = text_assist._payload("sys", "usr", "gemini-2.5-flash", use_search=True)
        assert payload_search.get("tools") == [{"google_search": {}}]

        seen_search_flags = []

        def _fake_gen(sys_txt, usr_txt, use_search=False):
            seen_search_flags.append((usr_txt, use_search))
            if "ابحث" in usr_txt:
                return "نتيجة محدثة من الويب <profile_delta>يتابع أخبار Python</profile_delta>", None
            return "السيرفر شغال تمام وبيتابع الشغل", None

        monkeypatch.setattr(text_assist, "generate", _fake_gen)

        before_len = len(sent)
        telegram_bot.handle_text("tok", "999", {"message_id": 2, "date": fc.now()}, "حالة السيرفر دلوقتي إيه؟")
        assert len(sent) == before_len + 1
        assert "السيرفر شغال تمام" in sent[-1][0]
        assert seen_search_flags[-1][1] is False

        telegram_bot.handle_text("tok", "999", {"message_id": 3, "date": fc.now()}, "ابحث عن آخر إصدار Python")
        assert sent[-1][0].startswith("🔎")
        assert "<profile_delta>" not in sent[-1][0]
        assert seen_search_flags[-1][1] is True

        # 2) لصق/تحويل لوج طويل -> استلام صامت 📎 بدون LLM + دمج تعديل خلال <= 3 ثواني
        llm_before = len(seen_search_flags)
        telegram_bot.handle_text(
            "tok",
            "999",
            {"message_id": 4, "date": fc.now(), "forward_origin": {"type": "user"}},
            "Traceback (most recent call last):\n  File app.py, line 42\nValueError: bad config",
        )
        assert len(seen_search_flags) == llm_before  # 0 LLM
        assert "📎" in sent[-1][0]
        first_ack_mid = len(sent)

        fc.advance(2.0)
        telegram_bot.handle_text(
            "tok",
            "999",
            {"message_id": 5, "date": fc.now(), "forward_origin": {"type": "user"}},
            "   at config.py line 99 missing PORT",
        )
        assert len(seen_search_flags) == llm_before  # 0 LLM
        assert edited and edited[-1][0] == first_ack_mid
        assert "📎" in edited[-1][1] and "حرف" in edited[-1][1]
        th_ctx = autothread.get_recent_context_block("999")
        assert "ValueError: bad config" in th_ctx and "missing PORT" in th_ctx
    finally:
        clock.reset()


def test_free_chat_queue_wait_for_chat_idle(fresh_env):
    # اختبار انتظار الطابور في VoiceQueue حتى يفرغ الفويس الجاري
    gate = threading.Event()
    started = threading.Event()

    def _proc(job):
        started.set()
        gate.wait(timeout=2.0)
        return "done"

    q = voice_queue.VoiceQueue(processor=_proc)
    q.start()
    try:
        j = voice_queue.new_telegram_job("999", {"message_id": 99}, "f9", "audio/ogg", "voice")
        q.submit(j)
        assert started.wait(timeout=1.0) is True
        ticks = []
        assert q.wait_for_chat_idle("999", timeout_s=0.12, poll_cb=lambda: ticks.append(1)) is False
        assert len(ticks) >= 1
        gate.set()
        assert q.wait_for_chat_idle("999", timeout_s=2.0) is True
    finally:
        gate.set()
        q.stop(timeout=2)


def test_smart_partner_dictate_silent_vs_ask_vs_wave_edit_in_place(fresh_env, monkeypatch):
    t0 = 1700030000.0
    sender = _FakeSender(start_mid=800)

    # 1) فويس إملاء مفرد: صمت تام وصفر مكالمات LLM
    r1 = autothread.observe("c9", "اعمل ميزة تصدير التقرير بصيغة PDF", entry_id="v1", msg_id=11, msg_ts=t0)
    calls = []
    mid1 = assistant.on_voice_turn_complete(
        chat_id="c9",
        entry_id="v1",
        raw_text="اعمل ميزة تصدير التقرير بصيغة PDF",
        polished_text="اعمل ميزة تصدير التقرير بصيغة PDF",
        thread_res=r1,
        intent="dictate",
        sender=sender,
        reply_to_id=11,
        queue_busy_fn=lambda: False,
        generate_fn=lambda s, u, use_search=False: calls.append(1) or ("غير متوقع", None),
    )
    assert mid1 is None and len(calls) == 0 and len(sender.sent) == 0

    # 2) سؤال مباشر للبوت / توجيه ذاكرة -> رد فوري 🧠 وتحديث البروفايل فقط دون MEMORY.md
    mem_md = memory._owner_paths()[0]
    os.makedirs(os.path.dirname(mem_md), exist_ok=True)
    with open(mem_md, "w", encoding="utf-8") as f:
        f.write("ثوابت المالك الأصلية\n")

    def _ask_gen(sys_txt, usr_txt, use_search=False):
        return "تمام يا صاحبي، هختصرلك دايماً <profile_delta>يفضل الإيجاز في الردود</profile_delta>", None

    mid_ask = assistant.on_voice_turn_complete(
        chat_id="c9",
        entry_id="v1",
        raw_text="يا بوت افتكر دايماً إني بحب الرد المختصر",
        polished_text="يا بوت افتكر دايماً إني بحب الرد المختصر",
        thread_res=r1,
        intent="memory_update",
        sender=sender,
        reply_to_id=11,
        generate_fn=_ask_gen,
    )
    assert mid_ask is not None
    assert "🧠" in sender.sent[-1]["text"]
    assert "<profile_delta>" not in sender.sent[-1]["text"]
    with open(mem_md, "r", encoding="utf-8") as f:
        assert f.read() == "ثوابت المالك الأصلية\n"

    # 3) موجة 3 فويسات: الفويس 2 يتخطى البطاقة أثناء انشغال الطابور، الفويس 3 يطبع بطاقة موحدة، الفويس 4 يعدلها في مكانها بدون حذف
    r2 = autothread.observe("c9", "وكمان في تصدير PDF حط الترويسة فوق", entry_id="v2", msg_id=12, msg_ts=t0 + 25)
    assert r2["count"] == 2
    assert assistant.on_voice_turn_complete(
        chat_id="c9",
        entry_id="v2",
        raw_text="وكمان في تصدير PDF حط الترويسة فوق",
        polished_text="تصدير PDF بالترويسة",
        thread_res=r2,
        intent="dictate",
        sender=sender,
        reply_to_id=12,
        queue_busy_fn=lambda: True,
        generate_fn=lambda s, u, use_search=False: ("ممنوع", None),
    ) is None

    r3 = autothread.observe("c9", "وأخيراً اختبر ملف PDF بعد التصدير", entry_id="v3", msg_id=13, msg_ts=t0 + 45)
    assert r3["count"] == 3
    sent_before = len(sender.sent)
    wave_mid = assistant.on_voice_turn_complete(
        chat_id="c9",
        entry_id="v3",
        raw_text="وأخيراً اختبر ملف PDF بعد التصدير",
        polished_text="اختبار تصدير PDF",
        thread_res=r3,
        intent="dictate",
        sender=sender,
        reply_to_id=13,
        queue_busy_fn=lambda: False,
        generate_fn=lambda s, u, use_search=False: ("• خطة تصدير PDF جاهزة\n• 3 فويسات مدمجة", None),
    )
    assert wave_mid is not None
    assert len(sender.sent) == sent_before + 1
    assert "🧠 خلاصة الموجة (3 فويسات)" in sender.sent[-1]["text"]

    r4 = autothread.observe("c9", "كمان أضف ترقيم الصفحات في PDF", entry_id="v4", msg_id=14, msg_ts=t0 + 70)
    assert r4["count"] == 4
    sent_before_4 = len(sender.sent)
    wave_mid_4 = assistant.on_voice_turn_complete(
        chat_id="c9",
        entry_id="v4",
        raw_text="كمان أضف ترقيم الصفحات في PDF",
        polished_text="ترقيم صفحات PDF",
        thread_res=r4,
        intent="dictate",
        sender=sender,
        reply_to_id=14,
        queue_busy_fn=lambda: False,
        generate_fn=lambda s, u, use_search=False: ("• خطة تصدير PDF + ترقيم الصفحات", None),
    )
    assert wave_mid_4 == wave_mid
    assert len(sender.sent) == sent_before_4  # تعديل في نفس الرسالة بدون بلالين زيادة
    assert sender.edited and sender.edited[-1]["mid"] == wave_mid
    assert "🧠 خلاصة الموجة (4 فويسات)" in sender.edited[-1]["text"]
    assert sender.deleted == []  # ممنوع الحذف نهائياً
