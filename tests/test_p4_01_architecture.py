# -*- coding: utf-8 -*-
"""اختبارات حزمة P4-01: تطهير الأساس، فك التشابك الدائري، مسار السحابة وMEMORY.md، وإصلاحات P0."""
import datetime
import json
import os
import pathlib
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_tg_format_extracted_and_zero_circular_telegram_import_in_delivery():
    """فك التشابك الدائري: delivery.py خالٍ من import telegram_bot ويستخدم tg_format."""
    import delivery
    import telegram_bot
    import tg_format

    src = (ROOT / "delivery.py").read_text(encoding="utf-8")
    assert "import telegram_bot" not in src
    assert "text_assist._state" not in src

    sample = "<b>مرحباً</b> " + ("كلمة عربية طويلة جداً " * 220)
    chunks = tg_format.html_chunks(sample, 400)
    assert len(chunks) > 1
    assert all(tg_format.utf16_len(c) <= 400 for c in chunks)
    assert telegram_bot._html_chunks is tg_format.html_chunks
    assert delivery._utf16_len is not None


def test_unified_gpu_lock_and_isolated_topic_vs_l2_budget():
    """توحيد قفل الـ GPU بين engines وtext_assist + فصل ميزانية topic_context عن L2."""
    import engines
    import text_assist

    assert engines.get_queue_lock("gpu") is text_assist._shelby_cli_lock
    assert "import engines" not in (ROOT / "text_assist.py").read_text(encoding="utf-8")

    l2 = "ملخص الجلسة الهام جداً: قررنا استخدام بايثون 3.12"
    topic_ctx = "سياق الموضوع الطويل " * 60
    injected = text_assist.inject_system_context(
        "نظام",
        context_summary=l2,
        topic_context=topic_ctx,
        mode="polish",
    )
    assert l2 in injected
    assert "سياق الموضوع الجاري" in injected and "سياق الموضوع الطويل" in injected


def test_cloud_delivery_auto_reads_memory_and_supports_disk_pipeline_without_local_cmd(fresh_env, monkeypatch, tmp_path):
    """عمل MEMORY.md + NOTES.md على السحابة بلا LOCAL_POLISH_CMD وتشغيل pipeline.json سحابياً."""
    import delivery
    import memory
    import pipeline_config
    import pipeline_runner
    from config import Config
    from pipeline_runner import CallResult, StageResult

    mem_dir = tmp_path / "memory"
    mem_dir.mkdir()
    (mem_dir / "MEMORY.md").write_text("المالك: زيزو — عامية مصرية", encoding="utf-8")
    (mem_dir / "NOTES.md").write_text("## تفضيلات\n- اختصار الردود", encoding="utf-8")
    monkeypatch.setattr(Config, "MEMORY_DIR", str(mem_dir))
    monkeypatch.setattr(Config, "MEMORY_FILE", str(mem_dir / "MEMORY.md"))
    monkeypatch.setattr(memory.Config, "MEMORY_DIR", str(mem_dir))
    monkeypatch.setattr(memory.Config, "MEMORY_FILE", str(mem_dir / "MEMORY.md"))
    monkeypatch.setattr(Config, "LOCAL_POLISH_CMD", "")
    monkeypatch.setattr(delivery.Config, "LOCAL_POLISH_CMD", "")
    memory.reset_state()

    # 1) بدون pipeline.json: المسار السحابي البسيط يمرر owner_context تلقائياً
    seen_owners = []

    def sync_polish(raw, role_id, gl, owner_context=None):
        seen_owners.append(owner_context)
        return "نص منظم سحابياً", None

    sender = delivery.Sender(lambda t, r, p=None, **kw: 1)
    res_sync = delivery.deliver(
        "تجربة سحابية بدون أوامر", "gemini-3.6-flash", "K1", {}, sender,
        polish_fn=sync_polish, title_fn=lambda r: None,
    )
    assert res_sync["polished"] == "نص منظم سحابياً"
    assert seen_owners and "المالك: زيزو" in seen_owners[0] and "اختصار الردود" in seen_owners[0]

    # 2) مع pipeline.json سحابياً وبلا LOCAL_POLISH_CMD: يعمل _bg_run_pipeline وper_output عبر send_output_message
    pipe_file = tmp_path / "pipeline.json"
    pipe_file.write_text('{"version": 1}', encoding="utf-8")
    monkeypatch.setattr(Config, "PIPELINE_FILE", str(pipe_file))
    monkeypatch.setattr(pipeline_config.Config, "PIPELINE_FILE", str(pipe_file))
    pipeline_config.reset_cache()
    monkeypatch.setattr(
        pipeline_config,
        "get",
        lambda: {
            "display": {"mode": "per_output", "max_parallel": 2, "live_cap_utf16": 3400},
            "providers": {"groq": {}},
            "stages": [
                {"name": "proposers", "enabled": True, "calls": [{"provider": "groq", "label": "Groq"}]},
                {"name": "final", "enabled": True, "prompt": "synthesis", "inputs": ["raw", "proposers"],
                 "calls": [{"provider": "groq", "label": "سبك Groq"}]},
            ],
            "guards": {"dedupe_ratio": 0.98, "forbid_new_speaker_tags": True, "numbers_latin_subset_check": False},
            "speakers": {"enabled": False},
            "memory": {"enabled": True, "topics": ["coding", "notes"]},
        },
    )
    monkeypatch.setattr(
        pipeline_runner,
        "run_stage",
        lambda stage_name, stage_config, inputs, **kw: StageResult(
            stage_name=stage_name,
            status="ok",
            calls=[CallResult(call_id="c1", provider="groq", model="llama", status="ok", text="نص منظم", label="Groq", elapsed_s=0.1)],
            final_output="نص منظم",
        ),
    )
    sent_texts = []
    sender2 = delivery.Sender(lambda t, r, p=None, **kw: sent_texts.append(t) or (len(sent_texts) + 10))
    res_cloud_pipe = delivery.deliver(
        "تجربة خط سحابي", "gemini-3.6-flash", "K1", {}, sender2,
        polish_fn=lambda raw, role_id, gl, **kw: ("مسودة أولى", None),
        title_fn=lambda r: None,
    )
    th = res_cloud_pipe.get("compare_thread")
    assert th is not None
    th.join(timeout=5.0)
    assert any("Groq" in m for m in sent_texts)


def test_p0_guards_diacritics_leak_ratio_and_memory_iso_week(tmp_path, monkeypatch):
    """تشكيل حارس الصدى + context_leak_ratio + استقرار ISO-week في مطلع يناير."""
    import guards
    import memory
    from config import Config

    ctx = "هذا المشروع يستخدم Docker و GitHub لنشر خدمات البايثون بنجاح"
    diac_echo = "هَذَا المَشْرُوعُ يَسْتَخْدِمُ Docker و GitHub لِنَشْرِ خَدَمَاتِ البَايْثُونِ بِنَجَاحٍ"
    assert guards.context_echo_ratio(diac_echo, ctx) > 0.6

    # تكرار مشروع نُطق فعلاً في الخام لا يُحتسب تسريباً في context_leak_ratio
    raw_repeated = "هذا المشروع يستخدم Docker و GitHub في كل المراحل"
    assert guards.context_leak_ratio(raw_repeated + " حالياً", ctx, raw_text=raw_repeated) == 0.0
    assert guards.context_leak_ratio(diac_echo, ctx, raw_text="أهلاً صباح الخير") > 0.5

    # أيام مطلع يناير تندرج في نفس أسبوع ISO بدون W00
    mem_dir = tmp_path / "memory"
    monkeypatch.setattr(Config, "MEMORY_DIR", str(mem_dir))
    monkeypatch.setattr(memory.Config, "MEMORY_DIR", str(mem_dir))
    memory.reset_state()
    dec30_ts = datetime.datetime(2025, 12, 30, 12, 0).timestamp()
    jan01_ts = datetime.datetime(2026, 1, 1, 12, 0).timestamp()
    memory.append_daily("e1", "coding", "كود نهاية السنة", timestamp=dec30_ts, memory_cfg={"enabled": True})
    memory.append_daily("e2", "coding", "كود رأس السنة", timestamp=jan01_ts, memory_cfg={"enabled": True})
    rev = memory.maybe_write_weekly_review(
        memory_cfg={"enabled": True},
        now=datetime.datetime(2026, 1, 7, 10, 0),
    )
    assert rev is not None and "W00" not in os.path.basename(rev)
    rev_txt = pathlib.Path(rev).read_text(encoding="utf-8")
    assert "#coding`: 2 تسجيل" in rev_txt


def test_p0_sessions_l1_tail_l2_checkpoint_and_subheading_parsing(fresh_env):
    """L1 يحفظ نهاية الصوت + L2 يعيد المحاولة على 6 بعد فشل 5 + ### الفرعية داخل المنظم."""
    import sessions

    s = sessions.start("اختبار_P0")
    long_raw = "مفتتح الموضوع الهام " + ("حشو " * 250) + "ونهاية الفويس الحرجة جداً"
    sessions.append_entry(long_raw, model="m1")
    l1 = sessions.context_block()
    assert "مفتتح الموضوع الهام" in l1 and "ونهاية الفويس الحرجة جداً" in l1

    for i in range(4):
        sessions.append_entry(f"مدخل {i + 2}", model="m1")
    assert sessions.summary_due() is True
    # فشل عند 5 لا يُسقط الدفعة عند 6
    assert sessions.maybe_update_summary(generate_fn=lambda a, b: (None, "boom")) is None
    sessions.append_entry("مدخل 6", model="m1")
    assert sessions.summary_due() is True
    seen_users = []
    out_sum = sessions.maybe_update_summary(generate_fn=lambda a, b: seen_users.append(b) or ("ملخص شمل الجميع", None))
    assert out_sum == "ملخص شمل الجميع" and "مفتتح الموضوع الهام" in seen_users[0] and "مدخل 6" in seen_users[0]

    # عنوان ### فرعي داخل المنظم لا يبتر بقية النص، بينما ### 💡 استشارة تتوقف عندها
    sessions.append_polished("سطر أول\n### عنوان فرعي\nسطر أخير مهم", session_id=s["id"])
    import assistant
    assistant.append_note(assistant.ASK_MARK, "❓ سؤال\n\nجواب", session_id=s["id"])
    ents = sessions.entries(s["id"])
    last_pol = ents[-1]["polished"]
    assert "### عنوان فرعي" in last_pol and "سطر أخير مهم" in last_pol
    assert "❓ سؤال" not in last_pol
