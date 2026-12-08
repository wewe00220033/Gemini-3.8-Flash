# -*- coding: utf-8 -*-
"""
اختبارات P4-02: محرك Auto-Connect (autothread.py) ومصنف النية المحلي وربطهما بالمنظومة.
- تغطية:
  1. الفويس الطويل (20 دقيقة) بعد فويس بـ 15 ثانية عبر خصم duration_sec من msg_ts.
  2. الفويس التكميلي بالضمائر والإشارات الخطابية (بدون مصطلحات مشتركة عند real_gap <= 90s) vs تضاد المجال.
  3. عزل status="auto" وعدم فتح جلسة للفويس اليتيم، وسيناريو الدخيل والعودة A1 -> A2 -> B -> A3 من recent.
  4. أولوية Reply عبر msg_id/raw_msg_id/polished_msg_id وسقف THREAD_MAX_VOICES وتقاعد الخيط عند sessions.start.
  5. مصنف النية المحلي الحتمي classify_turn_local (حماية "فاهم قصدي؟" وأوامر الوكلاء الخارجيين vs ask_bot vs memory_update).
  6. تكامل delivery + telegram_bot.process_job + حارس تسرب السياق context_leak_ratio + pack_deploy.py.
"""

import importlib.util
import json
import os
import pathlib

import config
import autothread
import delivery
import pipeline_config
import pipeline_runner
from pipeline_runner import CallResult, StageResult
import sessions
import voice_queue


ROOT = pathlib.Path(__file__).resolve().parent.parent


class _RecSender:
    def __init__(self):
        self._mid = 100
        self.sent = []
        self.edited = []

    def send_text(self, text, reply_to_id=None, parse_mode=None, **kwargs):
        self._mid += 1
        self.sent.append((self._mid, text, reply_to_id, parse_mode))
        return self._mid

    def send_message(self, text, reply_to_message_id=None, parse_mode=None, **kwargs):
        return self.send_text(text, reply_to_id=reply_to_message_id, parse_mode=parse_mode, **kwargs)

    def edit_text(self, mid, text, parse_mode=None, **kwargs):
        self.edited.append((mid, text, parse_mode))
        return True

    def edit_message_text(self, text, message_id=None, parse_mode=None, **kwargs):
        return self.edit_text(message_id, text, parse_mode=parse_mode, **kwargs)


def test_long_voice_duration_subtracted_from_gap(fresh_env):
    """فويس مدته 20 دقيقة (1200ث) بدأ بعد 15 ثانية من فويس 1 — لا يكسر الخيط بسبب msg['date']."""
    t0 = 1700000000.0
    r1 = autothread.observe(
        "c1",
        "عايزين نراجع بايبلاين pipeline.json ونظبط سيرفر البوت على python",
        entry_id="e1",
        msg_id=11,
        msg_ts=t0,
        duration_sec=35.0,
    )
    assert r1["action"] == "fresh"
    assert r1["count"] == 1
    assert r1["promoted"] is False
    assert r1["tail"] == ""

    # بدأ التسجيل بعد 15ث واستمر 1200ث -> msg["date"] = t0 + 1215
    r2 = autothread.observe(
        "c1",
        "ونفس موضوع البوت في سيرفر python عايزين نضيف اختبار على pipeline.json",
        entry_id="e2",
        msg_id=12,
        msg_ts=t0 + 1215.0,
        duration_sec=1200.0,
    )
    assert r2["action"] == "join"
    assert r2["thread_id"] == r1["thread_id"]
    assert r2["count"] == 2
    assert r2["promoted"] is True
    assert r2["real_gap"] == 15.0
    assert "pipeline.json" in r2["tail"]
    # الخيط التلقائي معزول تماماً عن sessions.current_id()
    assert sessions.current_id() is None


def test_discourse_continuation_vs_domain_conflict(fresh_env):
    """فويس تكميلي عامي بالضمائر خلال 90ث يلتحق حتى بصفر مصطلحات مشتركة، لكن تضاد المجال يفصله فوراً."""
    t0 = 1700005000.0
    r1 = autothread.observe(
        "c2",
        "نحتاج تحديث إعدادات بايبلاين delivery.py واختبارات pytest في المشروع",
        entry_id="e1",
        msg_id=21,
        msg_ts=t0,
        duration_sec=20.0,
    )
    assert r1["action"] == "fresh"

    # فويس تكميلي عامي بلا أي مصطلح إنجليزي مشترك خلال 40 ثانية
    r2 = autothread.observe(
        "c2",
        "طيب بص بقى في الحتة دي كمان، لو خلينا البتاع ده يشتغل في الخلفية من غير ما يعطل الشغل",
        entry_id="e2",
        msg_id=22,
        msg_ts=t0 + 50.0,
        duration_sec=10.0,
    )
    assert r2["action"] == "join"
    assert r2["reason"] == "discourse_continuation"
    assert r2["thread_id"] == r1["thread_id"]
    assert r2["count"] == 2

    # فويس بيزنس EA FC بعد 10 ثواني رغم وجود "طيب" -> تضاد مجال (dev vs business_fc) يفصله فوراً
    r3 = autothread.observe(
        "c2",
        "طيب كلم العميل على تحويل كوينز PS5 عبر فودافون كاش أو انستاباي بسرعة",
        entry_id="e3",
        msg_id=23,
        msg_ts=t0 + 70.0,
        duration_sec=10.0,
    )
    assert r3["action"] == "split"
    assert r3["reason"] == "domain_conflict"
    assert r3["thread_id"] != r1["thread_id"]
    assert r3["count"] == 1


def test_interloper_return_reattaches_from_recent_and_reply_priority(fresh_env):
    """سيناريو A1 -> A2 -> B -> A3 من recent + أولوية Reply الصريح + تقاعد الخيط عند sessions.start."""
    t0 = 1700010000.0
    a1 = autothread.observe("c3", "بايثون وسيرفر nginx وبناء بوت تليجرام", entry_id="ea1", msg_id=101, msg_ts=t0)
    a2 = autothread.observe("c3", "كمان في بوت تليجرام وبايثون نضيف مراقبة nginx", entry_id="ea2", msg_id=102, msg_ts=t0 + 40)
    assert a2["thread_id"] == a1["thread_id"] and a2["count"] == 2

    # تسجيل معرف رسالة البوت الذهبية للفويس A2 لالتقاط الردود عليها لاحقاً
    autothread.record_message_ids("c3", entry_id="ea2", raw_msg_id=202, polished_msg_id=302, thread_id=a1["thread_id"])

    # فويس دخيل B (طلب منزلي ومقارنة أجهزة)
    b1 = autothread.observe("c3", "عايزين مقارنة خلاط براون في المطبخ مع غسالة البيت", entry_id="eb1", msg_id=103, msg_ts=t0 + 80)
    assert b1["action"] == "split"
    assert b1["thread_id"] != a1["thread_id"]

    # فويس A3 يعود لسيرفر nginx وبايثون وبوت تليجرام -> يرتبط بالخيط الأصلي A من recent
    a3 = autothread.observe("c3", "نرجع لموضوع سيرفر nginx وبوت تليجرام وبايثون", entry_id="ea3", msg_id=104, msg_ts=t0 + 120)
    assert a3["action"] == "join"
    assert a3["reattached"] is True
    assert a3["thread_id"] == a1["thread_id"]
    assert a3["count"] == 3
    # ذيل الخيط الراجع مأخوذ من A2 وليس من الدخيل B!
    assert "nginx" in a3["tail"] and "خلاط" not in a3["tail"]

    # Reply صريح على رسالة المنظم (polished_msg_id=302) يعود لخيط A، وسقف THREAD_MAX_VOICES يفصل تلقائياً عند الامتلاء
    a4 = autothread.observe(
        "c3",
        "تكملة بايثون وسيرفر nginx",
        entry_id="ea4",
        msg_id=106,
        msg_ts=t0 + 520,
        reply_to_msg_id=302,
    )
    assert a4["action"] == "join" and a4["thread_id"] == a1["thread_id"] and a4["count"] == 4
    a5 = autothread.observe("c3", "سيرفر nginx وبايثون المرحلة 5", entry_id="ea5", msg_id=107, msg_ts=t0 + 540)
    assert a5["thread_id"] == a1["thread_id"] and a5["count"] == 5
    a6 = autothread.observe("c3", "سيرفر nginx وبايثون بعد السقف", entry_id="ea6", msg_id=108, msg_ts=t0 + 560)
    assert a6["action"] == "split" and a6["reason"] == "max_voices" and a6["thread_id"] != a1["thread_id"]
    assert a6["count"] == 1

    # بدء جلسة يدوية /new_session يقاعد الخيط التلقائي النشط فوراً دون فقدان recent
    sessions.start("جلسة عمل يدوية")
    st = autothread.get_chat_state("c3")
    assert st["active"] is None
    assert any(th["id"] == a6["thread_id"] for th in st["recent"])

    # تحميل متسامح عند تلف auto_threads.json (عزل الملف التالف واستئناف بلا انهيار)
    with open(config.Config.AUTOTHREAD_FILE, "w", encoding="utf-8") as f:
        f.write("{broken json")
    autothread.reset_cache()
    recovered = autothread.observe("c3", "بداية جديدة نظيفة", entry_id="erec", msg_id=109, msg_ts=t0 + 600)
    assert recovered["action"] == "fresh" and recovered["count"] == 1
    assert any(fn.startswith("auto_threads.json.corrupt-") for fn in os.listdir(config.Config.SESSIONS_DIR))


def test_local_intent_classifier_protects_dictation_style(fresh_env):
    """مصنف النية الحتمي يفرّق بين الإملاء (حتى مع «فاهم قصدي؟») وسؤال البوت وتحديث الذاكرة الصريح."""
    # 1) لازمات بلاغية + إملاء برمجي لوكيل خارجي -> dictate
    assert autothread.classify_turn_local(
        "خش على ملف config.py وشيل الثوابت واعمل كوميت بعد تشغيل pytest فاهم قصدي؟ تمام كده؟"
    ) == "dictate"
    assert autothread.classify_turn_local(
        "خش على ملف AGENTS.md ومن هنا ورايح خلي الوكيل يكتب الاختبارات الأول"
    ) == "dictate"

    # 2) مخاطبة البوت الصريحة أو Reply على رسالة البوت -> ask_bot
    assert autothread.classify_turn_local("يا بوت قولي رأيك إيه في خطة autothread الجديدة؟") == "ask_bot"
    assert autothread.classify_turn_local("ممكن توضحلي النقطة الأخيرة؟", is_reply_to_bot=True) == "ask_bot"

    # 3) توجيه صريح لتحديث الذاكرة -> memory_update
    assert autothread.classify_turn_local("احفظ ده عندك في بروفايلي يا بوت: دايماً رد بالمصري") == "memory_update"
    assert autothread.classify_turn_local(
        "سجل عندك في بروفايلي إن سيرفر الاستضافة يعمل على بورت 8080",
        is_reply_to_bot=True,
    ) == "memory_update"


def test_delivery_autothread_integration_and_leak_guard(fresh_env, monkeypatch, tmp_path):
    """تكامل delivery + process_job + قفل تسرب ذيل الخيط وحظر تلويث الذاكرة + pack_deploy."""
    import telegram_bot

    # 1) telegram_bot.process_job يمرر msg_ts وduration وreply_to لـ delivery/autothread
    seen_ctx = []
    sender_logs = []
    monkeypatch.setattr(telegram_bot, "_download_file", lambda t, f: b"voice-bytes")
    monkeypatch.setattr(telegram_bot, "set_reaction", lambda *a, **k: True)
    monkeypatch.setattr(
        telegram_bot,
        "send_html_get_id",
        lambda token, chat_id, text, reply_to_id=None, **kw: (
            sender_logs.append((text, reply_to_id)) or (900 + len(sender_logs))
        ),
    )

    def _fake_polish(raw_text, role_id=None, glossary=None, context_summary=None, **kw):
        seen_ctx.append(context_summary)
        return ("منظم: " + raw_text, None)

    import text_assist
    monkeypatch.setattr(text_assist, "polish", _fake_polish)

    t0 = 1700020000
    msg1 = {
        "message_id": 501,
        "date": t0,
        "voice": {"file_id": "f1", "file_unique_id": "u1", "mime_type": "audio/ogg", "duration": 25},
    }
    j1 = voice_queue.new_telegram_job("777", msg1, "f1", "audio/ogg", "voice")
    monkeypatch.setattr(
        telegram_bot,
        "transcribe_audio_bytes_ex",
        lambda b, m, duration_sec=None: ("تحديث ملف autothread.py وإضافة اختبار في pytest", "gemini-3.6-flash", "K1", {"elapsed": 1.0, "skipped": []}),
    )
    out1 = telegram_bot.process_job(j1)
    assert out1["thread_action"] == "fresh"
    assert out1["intent"] == "dictate"
    assert seen_ctx == [None]
    # الفويس الأول لا يحمل شارة سلسلة
    assert all("سلسلة" not in txt for txt, _ in sender_logs)
    assert sessions.current_id() is None

    # فويس ثانٍ تكميلي بعد 20ث
    msg2 = {
        "message_id": 502,
        "date": t0 + 40,
        "voice": {"file_id": "f2", "file_unique_id": "u2", "mime_type": "audio/ogg", "duration": 20},
    }
    j2 = voice_queue.new_telegram_job("777", msg2, "f2", "audio/ogg", "voice")
    monkeypatch.setattr(
        telegram_bot,
        "transcribe_audio_bytes_ex",
        lambda b, m, duration_sec=None: ("طيب بص بقى في الحتة دي كمان، لو خلينا نفس الكود يشتغل اسرع", "gemini-3.6-flash", "K1", {"elapsed": 1.1, "skipped": []}),
    )
    out2 = telegram_bot.process_job(j2)
    assert out2["thread_action"] == "join"
    assert out2["thread_id"] == out1["thread_id"]
    assert seen_ctx[-1] and "autothread.py" in seen_ctx[-1]
    assert any("سلسلة 2/5" in txt for txt, _ in sender_logs)

    # 2) حارس التسرب يسقط النسخة الذهبية المسربة لـ tail ويمنع الكتابة في memory/daily وcontext/
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    pipe_path = tmp_path / "pipeline.json"
    leaked_tail_phrase = "هذه الجملة الحصرية الطويلة جداً جداً تخص سياق الفويس الأول ويجب ألا تتسرب إطلاقاً في الناتج الثاني"
    pipe_doc = {
        "version": 1,
        "providers": {
            "flash_lite": {"type": "gemini", "model": "gemini-3.5-flash-lite"},
            "final_m": {"type": "gemini", "model": "gemini-3.5-flash-lite"},
        },
        "stages": [
            {"name": "proposers", "enabled": True, "calls": [{"id": "c1", "provider": "flash_lite", "label": "فلاش"}]},
            {"name": "final", "enabled": True, "prompt": "synthesis", "calls": [{"id": "c2", "provider": "final_m", "label": "سبك"}]},
        ],
        "memory": {"enabled": True, "topics": ["coding", "notes"], "echo_ratio_strike": 0.60},
    }
    pipe_path.write_text(json.dumps(pipe_doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config.Config, "PIPELINE_FILE", str(pipe_path))
    monkeypatch.setattr(config.Config, "LOCAL_POLISH_CMD", "")
    pipeline_config.reset_cache()

    autothread.reset_cache()
    t1 = 1700030000.0
    # فويس 1 في الخيط يحمل العبارة الطويلة كذيل
    autothread.observe(
        "888",
        f"سيرفر بايثون {leaked_tail_phrase}",
        entry_id="leak0",
        msg_id=800,
        msg_ts=t1,
    )

    clean_draft = "تنظيم نظيف لمراجعة اختبارات البايبلاين والمراقبة فقط."
    def _mock_stage(**kwargs):
        st_name = kwargs["stage_name"]
        if st_name == "proposers":
            return StageResult(st_name, [CallResult("c1", "flash_lite", "m", "ok", clean_draft, elapsed_s=0.1)])
        return StageResult(st_name, [CallResult("c2", "final_m", "m", "ok", leaked_tail_phrase, elapsed_s=0.1)])

    monkeypatch.setattr(pipeline_runner, "run_stage", _mock_stage)
    snd = _RecSender()
    res_pipe = delivery.deliver(
        "كمان في سيرفر بايثون عايزين نراجع اختبارات البايبلاين والمراقبة",
        "gemini-3.6-flash",
        "K1",
        {"elapsed": 1.0},
        snd,
        reply_to_id=801,
        polish_fn=lambda r, rl, gl, **kw: (clean_draft, None),
        thread_meta={"chat_id": "888", "msg_id": 801, "msg_ts": t1 + 30.0},
    )
    res_pipe["compare_thread"].join(timeout=5.0)
    # ارتدت الذهبية عن الجملة المسربة إلى المسودة النظيفة وحُظرت الكتابة في daily/
    assert leaked_tail_phrase not in (res_pipe["polished"] or "")
    assert "اختبارات البايبلاين" in (res_pipe["polished"] or "")
    assert not (mem_dir / "daily").exists() or not list((mem_dir / "daily").glob("*.md"))

    # 3) pack_deploy يشمل autothread.py ويحظر auto_threads.json
    spec = importlib.util.spec_from_file_location("pack_deploy", str(ROOT / "tools" / "pack_deploy.py"))
    pack = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pack)
    assert "autothread.py" in pack.KNOWN_ROOT_MODULES
    assert pack.is_forbidden("sessions/auto_threads.json")
    assert pack.is_forbidden("auto_threads.json")
