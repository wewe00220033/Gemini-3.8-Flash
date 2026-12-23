# -*- coding: utf-8 -*-
"""اختبارات شاملة لمنظومة الذاكرة الدائمة والفهرس والرسالة التالتة (P1..P5)."""

import datetime
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import archive
import assistant
import backup
import config
import delivery
import memory
import memory_index
import observability
import prompts
import tools.pack_deploy as pack_deploy


def _bind_mem_paths(monkeypatch, tmp_path):
    mem_dir = tmp_path / "memory"
    state_dir = tmp_path / "state"
    mem_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config.Config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config.Config, "MEMORY_DIR", str(mem_dir))
    monkeypatch.setattr(config.Config, "MEMORY_FILE", str(mem_dir / "MEMORY.md"))
    monkeypatch.setattr(config.Config, "DYNAMIC_PROFILE_FILE", str(mem_dir / "DYNAMIC_PROFILE.md"))
    monkeypatch.setattr(config.Config, "MEMORY_STATE_FILE", str(mem_dir / "state.json"))
    monkeypatch.setattr(config.Config, "MEMORY_INDEX_FILE", str(mem_dir / "MEMORY_INDEX.md"))
    monkeypatch.setattr(config.Config, "MEMORY_IMPORT_FILE", str(mem_dir / "MEMORY_IMPORT.md"))
    monkeypatch.setattr(config.Config, "MEMORY_EVENTS_FILE", str(mem_dir / "events.ndjson"))
    monkeypatch.setattr(config.Config, "MEMORY_FTS_DB", str(state_dir / "memory_fts.db"))
    monkeypatch.setattr(config.Config, "MEMORY_GLOSSARY_CANDIDATES_FILE", str(mem_dir / "glossary_candidates.md"))
    monkeypatch.setattr(config.Config, "MEMORY_SUGGESTIONS_FILE", str(mem_dir / "suggestions.md"))
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_LOG_FILE", str(mem_dir / "digest_log.ndjson"))
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_ALLOW_IN_TESTS", False)
    monkeypatch.setattr(config.Config, "MEMORY_ENABLED", True)
    memory.reset_state()
    return mem_dir, state_dir


def test_event_id_canonical_json_no_delimiter_collision():
    # مع '|' القديم كان ('a|b', 'c') يتصادم مع ('a', 'b|c') — مع canonical JSON مستحيل!
    e1 = memory.make_event_id("voice", "a|b", "c", "active", "", "txt")
    e2 = memory.make_event_id("voice", "a", "b|c", "active", "", "txt")
    assert e1 != e2
    assert len(e1) == 16 and len(e2) == 16


def test_append_event_prev_chaining_and_v1_schema(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    ev1 = memory.append_event("voice", "أول فويس عن مشروع البوت", source_entry_id="v100", ts=1700000000.0)
    ev2 = memory.append_event("explicit_memory", "تحديث: أخي أحمد يدرس هندسة", source_entry_id="v100", ts=1700000010.0)
    ev_dup = memory.append_event("voice", "أول فويس عن مشروع البوت", source_entry_id="v100", ts=1700000020.0)

    assert ev1["v"] == 1 and ev1["prev_event_id"] == "" and ev1["duplicate"] is False
    assert ev2["v"] == 1 and ev2["prev_event_id"] == ev1["event_id"] and ev2["duplicate"] is False
    assert ev_dup["duplicate"] is True and ev_dup["event_id"] == ev1["event_id"]

    rows = memory.read_events()
    assert len(rows) == 2
    assert all(r["v"] == 1 for r in rows)


def test_crash_recovery_after_step1_and_step2_zero_duplicates(tmp_path, monkeypatch):
    """اختبار الانقطاع الإلزامي (Round 5): حقن RuntimeError بعد الخطوة 1 وبعد الخطوة 2."""
    _bind_mem_paths(monkeypatch, tmp_path)

    def _boom():
        raise RuntimeError("simulated crash")

    # 1. انهيار بعد الخطوة 1 (events.ndjson مكتوب، لكن docs/INDEX/state غير محدثين)
    with pytest.raises(RuntimeError, match="simulated crash"):
        memory_index.commit_entry(
            "e_crash_1",
            "فويس عن اختبار الانقطاع الأول وحفظ العائلة زيزو",
            hook_after_step1=_boom,
        )
    assert len(memory.read_events()) == 1
    assert memory_index.search("الانقطاع") == []
    assert "e_crash_1" not in (memory._load_mem_state().get("processed_map") or {})

    # إعادة التشغيل: لا تكرار في events.ndjson + إتمام الخطوتين 2 و3!
    res1 = memory_index.commit_entry("e_crash_1", "فويس عن اختبار الانقطاع الأول وحفظ العائلة زيزو")
    assert res1["ok"] is True and res1["event_duplicate"] is True
    assert len(memory.read_events()) == 1
    assert len(memory_index.search("الانقطاع")) == 1
    assert "e_crash_1" in (memory._load_mem_state().get("processed_map") or {})

    # 2. انهيار بعد الخطوة 2 (events + docs + INDEX محدثين، لكن processed_map غير محفوظ)
    with pytest.raises(RuntimeError, match="simulated crash"):
        memory_index.commit_entry(
            "e_crash_2",
            "فويس عن اختبار الانقطاع الثاني لمشروع Telegram",
            hook_after_step2=_boom,
        )
    assert len(memory.read_events()) == 2
    assert len(memory_index.search("الثاني")) == 1
    assert "e_crash_2" not in (memory._load_mem_state().get("processed_map") or {})

    # إعادة التشغيل: لا تكرار في events.ndjson + استكمال الخطوة 3 وحفظ processed_map
    res2 = memory_index.commit_entry("e_crash_2", "فويس عن اختبار الانقطاع الثاني لمشروع Telegram")
    assert res2["ok"] is True and res2["event_duplicate"] is True
    assert len(memory.read_events()) == 2
    assert "e_crash_2" in (memory._load_mem_state().get("processed_map") or {})

    # تشغيل ثالث: تخطٍ فوري بدون أي كتابة
    res3 = memory_index.commit_entry("e_crash_2", "فويس عن اختبار الانقطاع الثاني لمشروع Telegram")
    assert res3["skipped"] is True

    # 3. فشل صامت في SQLite أو إعادة بناء الفهرس -> يجب ألا تتقدم الخطوة 3 (processed_map)
    with monkeypatch.context() as mp:
        mp.setattr(memory_index, "_safe_sqlite_op", lambda fn: None)
        res_db_fail = memory_index.commit_entry("e_step2_fail", "فويس يجب ألا يُعلَّم مكتمل لو فشل SQLite")
        assert res_db_fail["ok"] is False and res_db_fail["db_ok"] is False
        assert "e_step2_fail" not in (memory._load_mem_state().get("processed_map") or {})

    with monkeypatch.context() as mp:
        mp.setattr(memory_index, "rebuild_memory_index", lambda: None)
        res_idx_fail = memory_index.commit_entry("e_step2_idx_fail", "فويس يجب ألا يُعلَّم مكتمل لو فشل الفهرس")
        assert res_idx_fail["ok"] is False and res_idx_fail["index_ok"] is False
        assert "e_step2_idx_fail" not in (memory._load_mem_state().get("processed_map") or {})

    # 4. فقدان أو تلف memory_fts.db بعد حفظ processed_map -> إعادة بناء تلقائية بـ 0 تكرار في events.ndjson
    archive.append("تفريغ فويس عن استرجاع الفهرس بعد الحذف", model="gemini-helium", entry_id="arc_heal")
    d1 = memory_index.digest_new_entries()
    assert d1["ok"] is True and d1["processed"] >= 1
    ev_count_before = len(memory.read_events())
    os.remove(memory_index.fts_db_path())
    d2 = memory_index.digest_new_entries()
    assert d2["ok"] is True and d2["rebuilt"] is True and d2["processed"] >= 1
    assert len(memory.read_events()) == ev_count_before
    assert any("استرجاع" in h["snippet"] for h in memory_index.search("استرجاع الفهرس"))

    # 5. تلف memory_fts.db مع بقاء الملفين موجودين -> عزل تلقائي وإعادة بناء بدون تكرار أحداث
    with open(memory_index.fts_db_path(), "wb") as f:
        f.write(b"NOT A VALID SQLITE DATABASE CORRUPTED BYTES")
    d3 = memory_index.digest_new_entries()
    assert d3["ok"] is True and d3["rebuilt"] is True and d3["processed"] >= 1
    assert len(memory.read_events()) == ev_count_before
    corrupt_files = [fn for fn in os.listdir(os.path.dirname(memory_index.fts_db_path())) if ".corrupt-" in fn]
    assert corrupt_files
    healed_hits = memory_index.search("استرجاع الفهرس")
    assert any("استرجاع" in h["snippet"] for h in healed_hits)
    if memory_index.check_fts5():
        assert any(h["source"] == "fts5" for h in healed_hits)

    # 6. فشل commit_entry أثناء digest_new_entries يُعيد ok=False وfailed > 0 (مراجعة Opus 5.5 ج7)
    with monkeypatch.context() as mp:
        mp.setattr(memory_index, "commit_entry", lambda *a, **kw: {"ok": False, "skipped": False})
        d_fail = memory_index.digest_new_entries()
        assert d_fail["ok"] is False and d_fail["failed"] >= 1


def test_arabic_slug_collision_prevention_and_append_only_reviews(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    s1 = memory.safe_arabic_slug("مشروع البيت")
    s2 = memory.safe_arabic_slug("مشروع العمل")
    assert s1 != s2 and "____" not in s1 and "____" not in s2

    p1 = memory.append_project_note("مشروع البيت", "أول ملاحظة", source_entry_id="v1")
    p2 = memory.append_project_note("مشروع العمل", "تانية ملاحظة", source_entry_id="v2")
    assert p1 and p2 and p1 != p2

    # مرشح قاموس لمرة واحدة بدون [؟] + تغيير حالة يضيف سطراً جديداً ولا يحذف القديم
    assert memory.append_glossary_candidate("Antigravity", "في سياق IDE", source_entry_id="v1", status="pending") is True
    assert memory.append_glossary_candidate("Antigravity", "في سياق IDE", source_entry_id="v1", status="pending") is False
    assert memory.append_glossary_candidate("Antigravity", "في سياق IDE", source_entry_id="v1", status="confirmed") is True
    gl_lines = [ln for ln in (mem_dir / "glossary_candidates.md").read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
    assert len(gl_lines) == 2
    assert "pending" in gl_lines[0] and "confirmed" in gl_lines[1]

    # suggestions Append-Only
    assert memory.append_suggestion("prompt", "تحسين صياغة التعليمات", source_entry_id="v1") is True
    assert memory.append_suggestion("prompt", "تحسين صياغة التعليمات", source_entry_id="v1") is False


def test_dynamic_profile_snapshot_and_no_delete_prompt(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    assert "احذف البنود القديمة" not in memory._REWRITE_PROMPT
    assert "مُستبدَل بـ" in memory._REWRITE_PROMPT
    assert "العائلية" in memory._REWRITE_PROMPT

    old_prof = "## الهوية والأسلوب\n- يفضّل المصرية دائماً في جميع الردود والتسجيلات.\n" + ("- بند قديم ثابت في البروفايل\n" * 6)
    memory._write_dynamic_profile(old_prof, old_text="")
    new_prof = old_prof + "- معلومة جديدة: أختي سارة دكتورة أسنان.\n"
    memory._write_dynamic_profile(new_prof, old_text=old_prof)

    hist_file = mem_dir / "history" / "dynamic_profile.log"
    assert hist_file.is_file()
    hist_txt = hist_file.read_text(encoding="utf-8")
    assert "snapshot" in hist_txt and "بند قديم ثابت" in hist_txt


def test_external_ai_paste_detection_single_speaker():
    pasted_ai = "### الخطوات\nإليك الحل الكامل:\n```python\nprint(1)\n```\n### الملاحظات\nانتهى."
    assert memory.is_external_material(pasted_ai) is True
    assert memory.is_external_material("بصفتي مساعد ذكاء اصطناعي لا أستطيع تنفيذ هذا") is True
    assert memory.is_external_material("النهارده روحت زرت أبويا وأخويا أحمد واتكلمنا في مشروع البوت") is False


def test_explicit_memory_save_and_family_included_in_agent_brief(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    parsed = memory.parse_explicit_memory_save("احفظ ذاكرة: ابني عمر عنده 8 سنين وبنتي ليديا بتحب الرسم")
    assert parsed == "ابني عمر عنده 8 سنين وبنتي ليديا بتحب الرسم"

    saved = memory.save_explicit_memory(parsed, source_entry_id="exp_1", topic="family")
    assert saved["ok"] is True

    # تأكد أن بيانات العائلة وصلت إلى MEMORY_INDEX.md + FTS5 + AGENT_BRIEF بدون أي فلترة!
    idx_txt = memory_index.get_index_context()
    assert "ابني عمر" in idx_txt and "بنتي ليديا" in idx_txt

    hits = memory_index.search("ليديا الرسم")
    assert hits and any("ليديا" in h["snippet"] for h in hits)

    # Fallback النصي الصامت عند تعطيل FTS5
    fb_hits = memory_index.search("ابني عمر", force_fallback=True)
    assert fb_hits and any("عمر" in h["snippet"] for h in fb_hits)

    # AGENT_BRIEF يمرّر كل بيانات العائلة داخل [MEMORY_REFERENCE] بلا فلترة ويستخرج tags المراجعة
    seen_payloads = []

    def _fake_brief_llm(sys_txt, usr_txt, use_search=False):
        seen_payloads.append(usr_txt)
        return (
            "السياق / المشروع: متابعة عائلة المالك (عمر وليديا).\n\n"
            "الرسالة الجاهزة للوكيل: جهز نشاط رسم لليديا.\n\n"
            "<glossary_candidate>Lydia :: اسم ابنة المالك</glossary_candidate>\n"
            "<suggestion>note :: توثيق اهتمامات الأطفال</suggestion>",
            None,
        )

    res = assistant.build_agent_brief(
        "جهز فكرة نشاط للرسم",
        "جهز فكرة نشاط للرسم لبنتي ليديا",
        entry_id="v_fam_1",
        generate_fn=_fake_brief_llm,
    )
    assert res["ok"] is True
    assert "[MEMORY_REFERENCE" in seen_payloads[0]
    assert "عمر" in seen_payloads[0] and "ليديا" in seen_payloads[0]
    assert res["new_glossary"] == 1 and res["new_suggestions"] == 1
    assert "<glossary_candidate>" not in res["text"]
    assert "<suggestion>" not in res["text"]


def test_monthly_review_and_doctor_health_and_roles_bak(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    daily_dir = mem_dir / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    (daily_dir / "2026-11-15.md").write_text("10:00 · #family · e1 · زيارة عائلية\n", encoding="utf-8")
    rev = memory.maybe_write_monthly_review(
        memory_cfg={"enabled": True},
        now=datetime.datetime(2026, 12, 5, 10, 0),
    )
    assert rev and os.path.isfile(rev)
    assert "#family" in open(rev, encoding="utf-8").read()

    # /doctor يعرض صحة الذاكرة والفهرس
    lines, _worst = observability.doctor_report(bot_state={"alive": True, "last_poll_ok": 1e12}, check_telegram=False)
    assert any("الذاكرة والفهرس" in ln for ln in lines)

    # تعديل roles.json يأخذ .bak قبل الكتابة
    roles_p = tmp_path / "roles.json"
    roles_p.write_text(json.dumps({"schema_version": 1, "roles": {}}), encoding="utf-8")
    monkeypatch.setattr(config.Config, "ROLES_FILE", str(roles_p))
    prompts.reset_cache()
    prompts._load_custom()
    prompts._custom_cache["custom_test"] = {"name": "تجريبي", "protected": False, "layer_a": "", "layer_b": "نظم النص"}
    prompts._save_custom()
    assert (tmp_path / "roles.json.bak").is_file()


def test_digest_new_entries_import_and_all_md_no_offset(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    (mem_dir / "MEMORY_IMPORT.md").write_text("معلومة مستوردة: أعمل على منظومة التفريغ الصوتي", encoding="utf-8")
    archive.append("تفريغ فويس عن إعداد VPS", model="gemini-helium", entry_id="arc_1")

    res1 = memory_index.digest_new_entries()
    assert res1["ok"] is True and res1["processed"] == 2 and res1["llm_calls"] == 0

    # إلحاق المنظم لنفس entry_id لاحقاً يجب أن يكتشفه content_sha1 بدون all_md_offset!
    archive.append_polished("تفريغ فويس منظم عن إعداد VPS و Nginx", entry_id="arc_1")
    res2 = memory_index.digest_new_entries()
    assert res2["ok"] is True and res2["processed"] == 1
    assert any("Nginx" in h["snippet"] for h in memory_index.search("Nginx"))

    # بلا أي تغيير -> تخطٍ فوري
    res3 = memory_index.digest_new_entries()
    assert res3["skipped"] is True and res3["processed"] == 0


def test_backup_includes_memory_excludes_db_and_pack_rules(tmp_path, monkeypatch):
    mem_dir, state_dir = _bind_mem_paths(monkeypatch, tmp_path)
    (mem_dir / "events.ndjson").write_text('{"v":1}\n', encoding="utf-8")
    (state_dir / "memory_fts.db").write_bytes(b"SQLite format 3\x00")
    (state_dir / "ok.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(config.Config, "BACKUP_INCLUDE_MEMORY", True)
    zbytes, included = backup.build_public_backup()
    assert any(n.endswith("memory/events.ndjson") for n in included)
    assert not any(n.endswith(".db") for n in included)

    assert "memory_index.py" in pack_deploy.KNOWN_ROOT_MODULES
    assert pack_deploy.is_forbidden("state/memory_fts.db") is True
    assert pack_deploy.is_forbidden("memory/events.ndjson") is True
    assert pack_deploy.is_forbidden("keys_removed.json") is True


def test_delivery_record_voice_turn_always_runs_even_with_smart_partner(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    recorded = []
    monkeypatch.setattr(memory, "record_voice_turn", lambda *a, **kw: recorded.append(a[0]) or True)
    monkeypatch.setattr(config.Config, "SMART_PARTNER_ENABLED", True)

    class _Sender:
        def __init__(self):
            self.sent = []
        def send_text(self, text, reply_to_id=None, parse_mode="HTML"):
            self.sent.append(text)
            return len(self.sent)

    monkeypatch.setattr(assistant, "on_voice_turn_complete", lambda **kw: 99)
    delivery._sync_autothread_result(
        chat_id="123",
        thread_res={"thread_id": "t1", "count": 2},
        entry_id="e_fix",
        polished_msg_id=10,
        polished_text="منظم",
        topic="coding",
        leak_blocked=False,
        raw_text="يا بوت فكرني ببيانات العائلة",
        intent="memory_update",
        sender=_Sender(),
        reply_anchor=10,
    )
    assert recorded == ["يا بوت فكرني ببيانات العائلة"]


def test_refusal_guard_and_digest_json_schema():
    import guards
    assert guards.is_refusal_text("مش قادر أساعدك في الطلب ده") is True
    assert guards.is_refusal_text("آسف، لا أستطيع المساعدة في هذا الموضوع") is True
    assert guards.is_refusal_text("I'm sorry, I can't help with that request.") is True
    assert guards.is_refusal_text("I cannot assist with this.") is True
    assert guards.is_refusal_text("") is True
    # رفض طويل (> 650 حرف) يبدأ بصيغة رفض يُرصد أيضاً؛ وفويس طويل يناقش الفلاتر بمنتصفه لا يُصنف رفضاً
    long_refusal = "آسف، لا أستطيع المساعدة في هذا الطلب. " + ("تفاصيل إضافية عن السياسة " * 40)
    assert guards.is_refusal_text(long_refusal) is True
    long_talk = "بداية طبيعية عن الشغل والمشروع " * 15 + "ممكن في كلام فلاتر أمان في الذاكرة فالموديل يقول مش قادر أساعدك " * 10
    assert guards.is_refusal_text(long_talk) is False

    # parse_digest_json
    parsed, err = memory_index.parse_digest_json(
        '```json\n{"status":"ok","summary":"معلومة عن أحمد","topic":"unknown_topic","facts":["أخويا أحمد مهندس"],'
        '"glossary_candidates":[{"term":"PixVerse","reason":"اسم أداة"}],"suggestions":[{"kind":"weird","text":"ملاحظة"}],"reason":"تمت القراءة"}\n```'
    )
    assert err is None and parsed["status"] == "ok" and parsed["facts"] == ["أخويا أحمد مهندس"]
    assert parsed["topic"] == "notes"
    assert parsed["suggestions"] == [{"kind": "note", "text": "ملاحظة"}]
    assert memory_index.parse_digest_json('مقدمة نصية {"status":"ok","summary":"x","facts":[]}')[1] == "no_json_object"
    assert memory_index.parse_digest_json('{"status":"noop","summary":"تحية قصيرة","facts":[],"reason":""}')[1] == "noop_missing_reason"
    assert memory_index.parse_digest_json("كلام عادي بدون JSON")[1] == "no_json_object"
    assert memory_index.parse_digest_json('{"status":"maybe","summary":"x"}')[1].startswith("invalid_status")


def test_agent_brief_chain_pixverse_180_shelby_flash_with_proof(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    import engines

    monkeypatch.setattr(config.Config, "PIXVERSE_POLISH_CMD", "pixverse_fake")
    monkeypatch.setattr(config.Config, "LOCAL_POLISH_CMD", "shelby_fake")
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_PIXVERSE_TIMEOUT", 180.0)
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "gpt-6.3-astra")

    seen_calls = []

    def _fake_local_complete(self, prov_name, prov_cfg, sys_p, usr_p, **opts):
        seen_calls.append((prov_name, prov_cfg.get("model"), prov_cfg.get("timeout_s")))
        if prov_name == "pixverse":
            return engines.EngineResult("ok", text="مش قادر أساعدك في هذا الطلب", provider="pixverse", model="gpt-6.3-astra", elapsed_s=3.2)
        if prov_name == "shelby":
            return engines.EngineResult("ok", text="السياق / المشروع: متابعة البوت.\n\nالرسالة الجاهزة للوكيل: عدّل الملف.", provider="shelby", model="shelby-local", elapsed_s=7.5)
        return engines.EngineResult("try_next", error="unknown")

    monkeypatch.setattr(engines.LocalCliDriver, "complete", _fake_local_complete)
    res = assistant.build_agent_brief("عدّل ملف الكونفيج", "عدّل ملف config.py", entry_id="v_chain_1")
    assert res["ok"] is True
    assert res["provider"] == "shelby" and res["model"] == "shelby-local" and res["elapsed_s"] == 7.5
    assert seen_calls[0] == ("pixverse", "gpt-6.3-astra", 180.0)
    assert seen_calls[1][0] == "shelby"
    assert "شلبي" in res["text"] and "7.5ث" in res["text"]
    assert "refusal" in res["text"]

    # عند فشل PixVerse و شلبي -> يرتد تلقائياً إلى فلاش ويعرض الثواني والموديل
    monkeypatch.setattr(assistant, "BRIEF_RETRY_GAP", 0)
    def _all_local_fail(self, prov_name, prov_cfg, sys_p, usr_p, **opts):
        return engines.EngineResult("try_next", error="timeout", provider=prov_name, model=prov_cfg.get("model") or prov_name, elapsed_s=1.0)

    def _fake_gem_complete(self, prov_name, prov_cfg, sys_p, usr_p, **opts):
        return engines.EngineResult("ok", text="الرسالة الجاهزة للوكيل: اختبر فلاش.", provider="flash_lite", model="gemini-3.5-flash-lite", elapsed_s=2.4)

    monkeypatch.setattr(engines.LocalCliDriver, "complete", _all_local_fail)
    monkeypatch.setattr(engines.GeminiApiDriver, "complete", _fake_gem_complete)
    res2 = assistant.build_agent_brief("اختبر فلاش", entry_id="v_chain_2")
    assert res2["provider"] == "flash_lite" and res2["model"] == "gemini-3.5-flash-lite"
    assert "2.4ث" in res2["text"]

    # استثناء غير متوقع من PixVerse/شلبي لا يكسر السلسلة ويرتد إلى فلاش بأمان
    def _boom_local(self, prov_name, prov_cfg, sys_p, usr_p, **opts):
        raise RuntimeError("subprocess boom")

    monkeypatch.setattr(engines.LocalCliDriver, "complete", _boom_local)
    res3 = assistant.build_agent_brief("اختبر تحمل الاستثناء", entry_id="v_chain_3")
    assert res3["provider"] == "flash_lite" and "RuntimeError" in res3["text"]


def test_send_agent_brief_live_waiting_180_and_clean_copy_block(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    import engines

    monkeypatch.setattr(config.Config, "PIXVERSE_POLISH_CMD", "pixverse_fake")
    monkeypatch.setattr(config.Config, "LOCAL_POLISH_CMD", "shelby_fake")
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_PIXVERSE_TIMEOUT", 180.0)
    monkeypatch.setattr(config.Config, "PIXVERSE_CHAT_MODEL", "gpt-6.3-astra")

    class _Sender:
        def __init__(self):
            self.sent = []
            self.edited = []
        def send_text(self, text, reply_to_id=None, parse_mode="HTML"):
            self.sent.append(text)
            return len(self.sent)
        def edit_text(self, message_id, text, parse_mode="HTML"):
            self.edited.append((message_id, text))
            return True

    def _pv_ok(self, prov_name, prov_cfg, sys_p, usr_p, **opts):
        return engines.EngineResult(
            "ok",
            text="السياق: بوت تليجرام\n\nالرسالة للوكيل: نفّذ المطلوب.",
            provider="pixverse",
            model="gpt-6.3-astra",
            elapsed_s=12.3,
        )

    monkeypatch.setattr(engines.LocalCliDriver, "complete", _pv_ok)
    sender = _Sender()
    mid = assistant.send_agent_brief(
        chat_id="1",
        entry_id="v_copy_1",
        raw_text="نفّذ المطلوب",
        sender=sender,
        reply_to_id=50,
    )
    assert mid == 1
    assert len(sender.sent) == 1
    assert "مهلة 180ث" in sender.sent[0] and "gpt-6.3-astra" in sender.sent[0]
    final_html = sender.edited[-1][1]
    assert "<pre>" in final_html and "</pre>" in final_html
    inside_pre = final_html.split("<pre>", 1)[1].split("</pre>", 1)[0]
    outside_pre = final_html.split("</pre>", 1)[1]
    # نص النسخ نقي تماماً، واسم المزود/الموديل/الثواني خارجه فقط!
    assert "نفّذ المطلوب" in inside_pre
    assert "PixVerse" not in inside_pre and "12.3ث" not in inside_pre and "⚡" not in inside_pre
    assert "PixVerse" in outside_pre and "gpt-6.3-astra" in outside_pre and "12.3ث" in outside_pre


def test_facts_guard_moves_uncertain_and_temporary_to_suggestions():
    raw_json = json.dumps({
        "status": "ok",
        "summary": "مراجعة جودة الحقائق",
        "topic": "coding",
        "facts": [
            "أخو المالك عمر يعمل مبرمجاً",
            "المالك يذكر أن الساعة كانت 11:50 وتوقع التنفيذ 12:20",
            "نموذج قسطرة 63 [؟] لا يدعم استقبال الصور",
            "لا يوجد زر نسخ للرسالة المطلوب إرسالها",
            "هل سيرد الموديل بعد نصف ساعة؟",
        ],
        "glossary_candidates": [],
        "suggestions": [],
        "reason": "اختبار فصل الدائم عن المؤقت",
    }, ensure_ascii=False)
    parsed, err = memory_index.parse_digest_json(raw_json)
    assert err is None
    assert parsed["facts"] == ["أخو المالك عمر يعمل مبرمجاً"]
    sg_texts = " | ".join(s["text"] for s in parsed["suggestions"])
    assert "11:50" in sg_texts and "قسطرة 63 [؟]" in sg_texts and "لا يوجد زر نسخ" in sg_texts and "نصف ساعة؟" in sg_texts


def test_digested_map_separation_backfill_anti_starvation_and_sha_invalidation(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_BACKFILL_BATCH", 5)

    # إنشاء 8 فويسات في ALL.md: كلها مفهرسة بحثياً فقط (processed_map)، ولا واحد اتراجع بـ AI بعد!
    for i in range(1, 9):
        archive.append(f"فويس رقم {i} عن موضوع عام", model="gemini-helium", entry_id=f"old_{i}")
    memory_index.digest_new_entries(require_llm=False, max_items=50)
    cov0 = memory_index.coverage_stats()
    assert cov0["total"] == 8 and cov0["indexed"] == 8 and cov0["digested"] == 0 and cov0["pending"] == 8

    # دفعة Backfill = 5: تختار 3 من الأحدث (old_8, old_7, old_6) + 2 من الأقدم (old_1, old_2) لمنع تجويع الأقدم!
    seen_ids = []

    def _pv_ok(model, sys_p, usr_p):
        eid = usr_p.split("معرّف المدخل: ", 1)[1].splitlines()[0].strip()
        seen_ids.append(eid)
        return json.dumps({
            "status": "noop",
            "summary": f"تمت مراجعة {eid}",
            "topic": "notes",
            "facts": [],
            "glossary_candidates": [],
            "suggestions": [],
            "reason": "مراجعة اختبارية",
        }, ensure_ascii=False), "gpt-6.3-astra", 1.1, None

    r1 = memory_index.digest_new_entries(pixverse_fn=_pv_ok)
    assert r1["ok"] is True and r1["processed"] == 5
    assert seen_ids == ["old_8", "old_7", "old_6", "old_1", "old_2"]
    assert r1["coverage"]["digested"] == 5 and r1["coverage"]["pending"] == 3
    assert "5 / 8" in memory_index.get_index_context()

    # الدورة التانية تكمل الـ 3 المتبقين (old_5, old_4, old_3) -> تغطية 8/8!
    seen_ids.clear()
    r2 = memory_index.digest_new_entries(pixverse_fn=_pv_ok)
    assert r2["ok"] is True and r2["processed"] == 3
    assert set(seen_ids) == {"old_5", "old_4", "old_3"}
    assert r2["coverage"]["digested"] == 8 and r2["coverage"]["pending"] == 0

    # تعديل مدخل قديم بـ addendum يغيّر content_sha1 -> يعود pending ويُراجع تلقائياً!
    archive.append_polished("تحديث منظم لمدخل old_1 بتفاصيل جديدة", entry_id="old_1")
    cov_after_edit = memory_index.coverage_stats()
    assert cov_after_edit["digested"] == 7 and cov_after_edit["pending"] == 1

    # فشل كتابة digest_log.ndjson -> لا يُحدّث digested_map!
    with monkeypatch.context() as mp:
        mp.setattr(memory_index, "_append_digest_log", lambda rec: False)
        r_fail = memory_index.digest_new_entries(pixverse_fn=_pv_ok)
        assert r_fail["ok"] is False and r_fail["failed"] == 1
        assert memory_index.coverage_stats()["digested"] == 7


def test_digested_map_migrates_legacy_log_without_sha1(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    archive.append("فويس قديم اتعالج قبل الترقية", model="gemini-helium", entry_id="leg_1")
    # سجل قديم بدون content_sha1 كما في Bot-Hosting الساعة 12:19
    (mem_dir / "digest_log.ndjson").write_text(
        json.dumps({"entry_id": "leg_1", "model": "gpt-6.3-astra", "status": "applied", "v": 1}) + "\n",
        encoding="utf-8",
    )
    cov = memory_index.coverage_stats()
    assert cov["total"] == 1 and cov["digested"] == 1 and cov["pending"] == 0


def test_pool_exhausted_short_circuits_immediately_and_formats_clear_tg_note(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra", "claude-fable-5-2"))
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_BACKFILL_BATCH", 5)

    for i in range(1, 6):
        archive.append(f"فويس {i} لاختبار الفرملة الفورية", model="gemini-helium", entry_id=f"pe_{i}")

    # 1. نفاد فوري من أول محاولة: يجب استدعاء موديل واحد فقط على مدخل واحد فقط (بدل 10 محاولات!)
    calls = []

    def _pv_no_acc(model, sys_p, usr_p):
        eid = usr_p.split("معرّف المدخل: ", 1)[1].splitlines()[0].strip()
        calls.append((eid, model))
        return None, model, 0.5, "فشل المحرك المحلي: [pixverse] failed: فشل شات PixVerse بعد 0 محاولة: no eligible account"

    r1 = memory_index.digest_new_entries(pixverse_fn=_pv_no_acc)
    assert r1["ok"] is False and r1["pool_exhausted"] is True
    assert r1["processed"] == 0 and r1["failed"] == 1 and r1["llm_calls"] == 1
    assert len(calls) == 1
    assert memory.write_health()["errors"] == 0
    assert memory_index.coverage_stats()["digested"] == 0

    note_empty = memory_index.format_digest_notification(r1)
    assert "حسابات PixVerse خلصت" in note_empty and "في التبريد حتى" in note_empty
    assert "0/5" in note_empty and "متبقٍ 5" in note_empty
    assert "local" not in note_empty

    # 2. دورة جزئية: مدخل 1 ينجح، مدخل 2 يصطدم بنفاد الحسابات -> تتوقف فوراً ولا تلمس الباقين
    calls.clear()

    def _pv_one_then_empty(model, sys_p, usr_p):
        eid = usr_p.split("معرّف المدخل: ", 1)[1].splitlines()[0].strip()
        calls.append((eid, model))
        if len(calls) == 1:
            return json.dumps({
                "status": "noop",
                "summary": "تمت قراءة المدخل الأول",
                "topic": "notes",
                "facts": [],
                "glossary_candidates": [],
                "suggestions": [],
                "reason": "مراجعة اختبارية",
            }, ensure_ascii=False), model, 1.2, None
        return None, model, 0.4, "no eligible account"

    r2 = memory_index.digest_new_entries(pixverse_fn=_pv_one_then_empty)
    assert r2["ok"] is False and r2["pool_exhausted"] is True
    assert r2["processed"] == 1 and r2["failed"] == 1 and len(calls) == 2
    assert r2["coverage"]["digested"] == 1 and r2["coverage"]["pending"] == 4
    note_partial = memory_index.format_digest_notification(r2)
    assert "عولجت 1" in note_partial and "1/5" in note_partial

    # 3. رسالة النجاح العادية والخطأ العادي (ليس نفاد حسابات)
    note_ok = memory_index.format_digest_notification({
        "processed": 5, "failed": 0, "pool_exhausted": False,
        "models_used": ["gpt-6.3-astra"], "coverage": {"digested": 5, "total": 5, "pending": 0},
    })
    assert "gpt-6.3-astra" in note_ok and "راجعت 5" in note_ok and "فشل" not in note_ok

    note_err = memory_index.format_digest_notification({
        "processed": 0, "failed": 2, "pool_exhausted": False,
        "models_used": [], "coverage": {"digested": 1, "total": 5, "pending": 4},
    })
    assert "فشل 2" in note_err and "local" not in note_err


def test_agent_brief_clean_copy_strips_headings_and_replace_mode_order(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "LIVE_REPLACE_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_REPLACE_ON_FINAL", True)
    monkeypatch.setattr(config.Config, "LIVE_REPLACE_ON_FINAL", True)

    # 1. فصل العناوين العربية القديمة + إخفاء الملاحظة الفارغة
    body, ctx, note = assistant._split_agent_brief_sections(
        "**السياق / المشروع:** بوت تليجرام\n\n"
        "**الرسالة الجاهزة للوكيل:** راجع ملف الكونفيج وظبط الإشعارات.\n\n"
        "### ملاحظة / مصطلح للقاموس:\n"
    )
    assert body == "راجع ملف الكونفيج وظبط الإشعارات."
    assert ctx == "بوت تليجرام"
    assert note == ""
    assert "السياق" not in body and "الرسالة الجاهزة" not in body and "ملاحظة" not in body

    # 2. الوسوم الجديدة <brief_context>/<brief_note>
    body2, ctx2, note2 = assistant._split_agent_brief_sections(
        "<brief_context>متابعة البوت</brief_context>\n"
        "نفّذ التعديل المطلوب فقط.\n"
        "<brief_note>تأكد من كلمة Orchestrator</brief_note>"
    )
    assert body2 == "نفّذ التعديل المطلوب فقط."
    assert ctx2 == "متابعة البوت" and note2 == "تأكد من كلمة Orchestrator"

    # 3. وضع replace في الرسالة التالتة: انتظار صامت -> إرسال النهائية بإشعار -> مسح الانتظار
    events = []

    class _OrderedSender:
        def __init__(self):
            self.sent = []
            self.edited = []
            self.deleted = []
        def send_text(self, text, reply_to_id=None, parse_mode="HTML", disable_notification=False, **kw):
            mid = len(self.sent) + 1
            self.sent.append({"mid": mid, "text": text, "silent": disable_notification})
            events.append(("send", mid, disable_notification))
            return mid
        def edit_text(self, message_id, text, parse_mode="HTML", **kw):
            self.edited.append((message_id, text))
            events.append(("edit", message_id))
            return True
        def delete_text(self, message_id):
            self.deleted.append(message_id)
            events.append(("delete", message_id))
            return True

    sender = _OrderedSender()
    mid = assistant.send_agent_brief(
        chat_id="1",
        entry_id="v_rep_1",
        raw_text="راجع الكونفيج",
        sender=sender,
        reply_to_id=77,
        generate_fn=lambda s, u, use_search=False: ("**السياق / المشروع:** بوت\n**الرسالة الجاهزة للوكيل:** اعمل المطلوب.", None),
    )
    assert mid == 2
    assert events[0] == ("send", 1, True)   # انتظار صامت
    assert events[1] == ("send", 2, False)  # النهائية بإشعار حقيقي
    assert events[2] == ("delete", 1)       # مسح الانتظار بعد تأكيد وصول النهائية
    inside_pre = sender.sent[1]["text"].split("<pre>", 1)[1].split("</pre>", 1)[0]
    assert inside_pre == "اعمل المطلوب."

    # 4. وضع replace في السبك (LiveMessageController)
    ctrl_sender = _OrderedSender()
    events.clear()
    ctrl = delivery.LiveMessageController(ctrl_sender, anchor=10, replace_on_final=True)
    live_mid = ctrl.start_live("⏳ جاري السبك...")
    assert live_mid == 1 and events[-1] == ("send", 1, True)
    mids = ctrl.finalize("النسخة الذهبية النهائية", is_golden=False)
    assert mids == [2]
    assert events[1] == ("send", 2, False)
    assert events[2] == ("delete", 1)

    # 5. AGENT_BRIEF لم يعد يتخطى intent='ask_bot' أو 'memory_update'
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_ALLOW_IN_TESTS", True)
    brief_calls = []
    monkeypatch.setattr(assistant, "send_agent_brief", lambda **kw: brief_calls.append(kw["entry_id"]) or 55)
    monkeypatch.setattr(assistant, "on_voice_turn_complete", lambda **kw: 66)
    delivery._sync_autothread_result(
        chat_id="1",
        thread_res={"thread_id": "t1", "count": 2},
        entry_id="e_ask_brief",
        polished_msg_id=10,
        polished_text="منظم",
        topic="coding",
        leak_blocked=False,
        raw_text="شوف إيه الصح في التعديل ده",
        intent="ask_bot",
        sender=ctrl_sender,
        reply_anchor=10,
    )
    assert brief_calls == ["e_ask_brief"]


def test_digest_never_switches_to_fable_by_default(tmp_path, monkeypatch):
    """قرار المالك §21: طابور مشغول ➔ المدخل ينتظر Astra في الدورة التالية، ولا يذهب إلى Fable."""
    _bind_mem_paths(monkeypatch, tmp_path)
    assert config.Config.MEMORY_DIGEST_MODELS == ("gpt-6.3-astra",)
    archive.append("راجع نشر البوت على الاستضافة بكرة الصبح", model="gemini-helium", entry_id="busy_e1")
    called = []

    def _busy_then_ok(model, sys_p, usr_p):
        called.append(model)
        if len(called) == 1:
            return None, model, 45.0, "طابور 'pixverse' مشغول (تجاوز انتظار القفل 45ث)"
        return json.dumps({"status": "ok", "summary": "نشر البوت", "topic": "notes", "facts": ["نشر البوت بكرة"]},
                          ensure_ascii=False), model, 5.0, None

    r1 = memory_index.digest_new_entries(pixverse_fn=_busy_then_ok)
    assert r1["processed"] == 0 and r1["failed"] == 1 and called == ["gpt-6.3-astra"]
    r2 = memory_index.digest_new_entries(pixverse_fn=_busy_then_ok)
    assert r2["processed"] == 1 and called == ["gpt-6.3-astra"] * 2


def test_pixverse_only_digest_rotation_noop_and_retry_proof(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra", "claude-fable-5-2"))
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODEL_MODE", "order")

    # 1. الفويس الأول: Astra يرفض (فلتر أمان) -> Fable ينجح ويكتب دليلاً كاملاً + digest_fact في MEMORY_INDEX.md
    archive.append("أختي مريم طبيبة أطفال وتفضل القهوة", model="gemini-helium", entry_id="pv_e1")
    called_models = []

    def _pv_refuse_then_ok(model, sys_p, usr_p):
        called_models.append(model)
        if model == "gpt-6.3-astra":
            return "I'm sorry, I can't assist with this.", model, 2.1, None
        return json.dumps({
            "status": "ok",
            "summary": "معلومة عن أخت المالك مريم",
            "topic": "family",
            "facts": ["أخت المالك مريم طبيبة أطفال"],
            "glossary_candidates": [{"term": "مريم", "reason": "اسم أخت المالك"}],
            "suggestions": [{"kind": "note", "text": "حفظ تفاصيل العائلة"}],
            "reason": "تم استخلاص حقيقة عائلية واضحة",
        }, ensure_ascii=False), "claude-fable-5-2", 6.4, None

    r1 = memory_index.digest_new_entries(pixverse_fn=_pv_refuse_then_ok)
    assert r1["ok"] is True and r1["processed"] == 1 and r1["llm_calls"] == 1
    assert called_models == ["gpt-6.3-astra", "claude-fable-5-2"]
    assert "أخت المالك مريم" in memory_index.get_index_context()
    dlog = memory_index.read_digest_log()
    assert len(dlog) == 2
    assert dlog[0]["status"] == "refusal" and dlog[0]["model"] == "gpt-6.3-astra"
    assert dlog[1]["status"] == "applied" and dlog[1]["model"] == "claude-fable-5-2"
    assert "events.ndjson" in dlog[1]["written_to"] and "glossary_candidates.md" in dlog[1]["written_to"]

    # 2. فويس قصير جداً (كلمتين) -> status="noop" يُثبَت في digest_log و events.ndjson ويُعلّم processed
    archive.append("تمام ماشي", model="gemini-helium", entry_id="pv_noop")

    def _pv_noop(model, sys_p, usr_p):
        return json.dumps({
            "status": "noop",
            "summary": "تأكيد قصير من كلمتين",
            "topic": "notes",
            "facts": [],
            "glossary_candidates": [],
            "suggestions": [],
            "reason": "لا توجد حقائق جديدة في العبارة القصيرة",
        }, ensure_ascii=False), model, 1.8, None

    r2 = memory_index.digest_new_entries(pixverse_fn=_pv_noop)
    assert r2["ok"] is True and r2["processed"] == 1
    assert any(ev.get("kind") == "voice_reviewed" and ev.get("status") == "noop" for ev in memory.read_events())
    assert memory_index.read_digest_log()[-1]["status"] == "noop"

    # 3. فشل كل موديلات PixVerse -> لا يُلمس processed_map ويعاد نفس الفويس في الدورة التالية
    archive.append("فويس يجب أن يُعاد عند فشل الكل", model="gemini-helium", entry_id="pv_retry")

    def _pv_all_bad(model, sys_p, usr_p):
        return "رد غير مفهوم ليس JSON", model, 1.2, None

    r3 = memory_index.digest_new_entries(pixverse_fn=_pv_all_bad)
    assert r3["ok"] is False and r3["failed"] == 1
    assert "pv_retry" not in (memory._load_mem_state().get("processed_map") or {})
    assert memory.write_health()["errors"] >= 1

    # 4. الوضع العشوائي random + إعادة نفس الفويس pv_retry بنجاح
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODEL_MODE", "random")
    r4 = memory_index.digest_new_entries(pixverse_fn=_pv_noop)
    assert r4["ok"] is True and r4["processed"] == 1
    assert "pv_retry" in (memory._load_mem_state().get("processed_map") or {})


def test_digest_random_interval_range_and_label(monkeypatch):
    import main as main_mod

    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_INTERVAL_MIN", 10)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_INTERVAL_MAX", 30)
    assert main_mod._digest_interval_label() == "10–30 د (عشوائي)"
    delays = [main_mod._next_digest_delay_s() for _ in range(50)]
    assert all(600.0 <= d <= 1800.0 for d in delays)
    assert len(set(round(d, 2) for d in delays)) > 1

    # لو المالك رفع الحد الأدنى أعلى من الأقصى، لا ينهار ويعمل كقيمة ثابتة
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_INTERVAL_MIN", 45)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_INTERVAL_MAX", 30)
    assert main_mod._digest_interval_label() == "45 د"
    assert main_mod._next_digest_delay_s() == 2700.0


def test_handoff_countdown_milestones_and_completion_alert(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_HANDOFF_WARN_FROM", 50)
    monkeypatch.setattr(config.Config, "MEMORY_HANDOFF_WARN_STEP", 5)
    monkeypatch.setattr(config.Config, "MEMORY_HANDOFF_TARGET_MODEL", "claude-fable-5-2")

    # فوق 50 -> لا تنبيه عد تنازلي
    assert memory_index._evaluate_handoff_alert({"total": 100, "digested": 45, "pending": 55}) is None

    # دخل <= 50 -> ينبه مرة واحدة في شريحة 50
    a1 = memory_index._evaluate_handoff_alert({"total": 100, "digested": 52, "pending": 48})
    assert a1 is not None and a1["kind"] == "countdown" and a1["milestone"] == 50
    msg1 = memory_index.format_digest_notification({"processed": 5, "failed": 0, "models_used": ["gpt-6.3-astra"], "coverage": {"total": 100, "digested": 52, "pending": 48}, "handoff_alert": a1})
    assert "باقي 48 مدخل" in msg1 and "claude-fable-5-2" in msg1

    # نفس شريحة 50 (pending=46) -> لا تكرار
    assert memory_index._evaluate_handoff_alert({"total": 100, "digested": 54, "pending": 46}) is None

    # شريحة 45 (pending=43) -> تنبيه جديد
    a2 = memory_index._evaluate_handoff_alert({"total": 100, "digested": 57, "pending": 43})
    assert a2 is not None and a2["kind"] == "countdown" and a2["milestone"] == 45

    # الاكتمال pending=0 -> رسالة تذكير بدون أوامر وبدون تحويل تلقائي
    done = memory_index._evaluate_handoff_alert({"total": 100, "digested": 100, "pending": 0})
    assert done is not None and done["kind"] == "completed"
    msg_done = memory_index.format_digest_notification({"processed": 3, "failed": 0, "models_used": ["gpt-6.3-astra"], "coverage": {"total": 100, "digested": 100, "pending": 0}, "handoff_alert": done})
    assert "مفيش تحويل تلقائي" in msg_done
    assert "suggestions.md" in msg_done and "glossary_candidates.md" in msg_done
    assert "claude-fable-5-2" in msg_done
    assert "/" not in msg_done.replace("100/100", "")  # صفر أوامر سلاش للمالك!

    # لا يعيد إرسال الاكتمال على الدورات الفاضية التالية
    assert memory_index._evaluate_handoff_alert({"total": 100, "digested": 100, "pending": 0}) is None

    # لو وصل فويس جديد (pending=1) ثم خلص تاني -> يعيد التسلح وينبه بالاكتمال الجديد
    _ = memory_index._evaluate_handoff_alert({"total": 101, "digested": 100, "pending": 1})
    done2 = memory_index._evaluate_handoff_alert({"total": 101, "digested": 101, "pending": 0})
    assert done2 is not None and done2["kind"] == "completed"


def test_parallel_agent_brief_ready_waiting_and_consensus_prompt(tmp_path, monkeypatch):
    import threading
    import time as _t
    import assistant
    import delivery
    import glossary

    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_ENABLED", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_PARALLEL_FROM_RAW", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_REPLACE_ON_FINAL", True)
    monkeypatch.setattr(config.Config, "LIVE_REPLACE_ALLOW_IN_TESTS", True)

    # 1. التحقق من بنود الإجماع في SYSTEM_AGENT_BRIEF الجديد (جولة 11)
    p = assistant.SYSTEM_AGENT_BRIEF
    assert "المصرية" in p
    assert "تكليفات يدوية موجّهة للمالك" in p
    assert "تعليمات التنفيذ الموجّهة للوكيل" in p
    assert "آخر تصحيح صريح" in p
    assert "نفس العنصر فقط" in p
    assert "طلب التنفيذ" in p and "السؤال" in p and "الاقتراح" in p
    assert "لا تخترع" in p and "دون تخمين" in p

    class _FakeSender:
        def __init__(self):
            self.sent = []
            self.deleted = []
        def send_text(self, text, reply_to=None, parse_mode=None, disable_notification=False):
            mid = len(self.sent) + 1
            self.sent.append({"mid": mid, "text": text, "reply_to": reply_to, "silent": disable_notification})
            return mid
        def delete_text(self, mid):
            self.deleted.append(mid)
            return True

    # 2. حالة A: التجهيز بالتوازي خلص قبل وصول التانية -> إرسال فوري بدون رسالة انتظار ولا حذف!
    s_ready = _FakeSender()
    done_ev = threading.Event()
    done_ev.set()
    pre_ready = {
        "done": done_ev,
        "lock": threading.Lock(),
        "res": {"ok": True, "text": "اعمل كذا.", "copy_text": "اعمل كذا.", "footer": "⚡ test", "used_llm": False},
        "last_status": "",
    }
    build_calls = []
    monkeypatch.setattr(assistant, "build_agent_brief", lambda *a, **k: build_calls.append(1) or {"ok": True, "text": "fallback", "copy_text": "fallback", "footer": ""})
    mid_a = assistant.send_agent_brief(chat_id="1", entry_id="ep1", raw_text="raw", sender=s_ready, reply_to_id=10, pre_brief=pre_ready)
    assert mid_a == 1 and len(s_ready.sent) == 1 and s_ready.deleted == [] and build_calls == []
    assert s_ready.sent[0]["silent"] is False
    assert "<pre>اعمل كذا.</pre>" in s_ready.sent[0]["text"]

    # 3. حالة B: التجهيز لسه شغال -> انتظار صامت -> النهائية بإشعار -> مسح الانتظار (بدون تكرار LLM!)
    s_wait = _FakeSender()
    ev_slow = threading.Event()
    pre_slow = {
        "done": ev_slow,
        "lock": threading.Lock(),
        "res": None,
        "last_status": "⏳ جاري تجهيز رسالة الوكيل...",
    }
    def _finish_later():
        _t.sleep(0.05)
        pre_slow["res"] = {"ok": True, "text": "نتيجة متأخرة.", "copy_text": "نتيجة متأخرة.", "footer": "⚡ test", "used_llm": False}
        ev_slow.set()
    threading.Thread(target=_finish_later, daemon=True).start()
    mid_b = assistant.send_agent_brief(chat_id="1", entry_id="ep2", raw_text="raw", sender=s_wait, reply_to_id=20, pre_brief=pre_slow)
    assert mid_b == 2 and build_calls == []
    assert len(s_wait.sent) == 2
    assert s_wait.sent[0]["silent"] is True
    assert s_wait.sent[1]["silent"] is False
    assert s_wait.deleted == [1]

    # 4. _start_parallel_agent_brief يطبّق القاموس على نسخة raw_for_brief فقط ولا يمس sender!
    seen_raw = []
    monkeypatch.setattr(assistant, "build_agent_brief", lambda raw_in, pol_in="", **kw: seen_raw.append((raw_in, pol_in)) or {"ok": True, "text": "ok", "copy_text": "ok", "footer": ""})
    gl = glossary.Glossary(str(tmp_path / "g.json"))
    gl.doc["entries"] = [{"id": "g_1", "patterns": ["قسطرة"], "replacement": "ChatGPT Astra", "kind": "alias", "scope": "polished_only", "status": "confirmed", "context_rules": []}]
    gl._compile()
    orig_raw = "شغّل قسطرة على المشروع"
    pre_c = delivery._start_parallel_agent_brief(orig_raw, gl, "ep3")
    assert pre_c is not None and pre_c["done"].wait(timeout=3.0)
    assert orig_raw == "شغّل قسطرة على المشروع"
    assert seen_raw and "ChatGPT Astra" in seen_raw[0][0] and seen_raw[0][1] == ""


def test_deferred_profile_rewrite_never_blocks_delivery_and_preserves_concurrent_turns(tmp_path, monkeypatch):
    """اختبارات الحسم P0 (إجماع جولة 12): تعليق إعادة البناء عمداً بـ Event بلا حجب للرسالة التالتة، لقطة ذرية، كاتب واحد، وتعافٍ بعد الفشل/Restart."""
    import threading
    import time as _t
    import assistant
    import delivery
    import text_assist

    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_ENABLED", True)
    monkeypatch.setattr(config.Config, "MEMORY_REWRITE_MODE", "deferred")
    monkeypatch.setattr(config.Config, "MEMORY_REWRITE_EVERY", 2)
    monkeypatch.setattr(config.Config, "MEMORY_REWRITE_KICK_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_ENABLED", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(config.Config, "AGENT_BRIEF_REPLACE_ON_FINAL", True)
    monkeypatch.setattr(config.Config, "LIVE_REPLACE_ALLOW_IN_TESTS", True)

    # تهيئة مبدئية لملف البروفايل حتى يركز الاختبار على دورة التحديث الدورية
    memory._write_dynamic_profile("## الهوية والأسلوب\n- يفضل المصرية.\n\n## الأسماء والمصطلحات المعتمدة\n- ChatGPT Astra", old_text="")
    st0 = memory._load_mem_state()
    st0["bootstrapped"] = True
    memory._save_mem_state(st0)
    archive.append("ملاحظة أولى عن البوت", model="gemini-helium", entry_id="d_e1")
    archive.append("ملاحظة ثانية عن الرسالة التالتة", model="gemini-helium", entry_id="d_e2")

    # 1. تعليق الكاتب الخلفي عمداً بـ Event وإثبات أن التسجيل + إرسال التالتة يكتملان قبله!
    entered = threading.Event()
    release = threading.Event()
    gen_calls = []

    def _blocking_gen(sys_p, usr_p):
        gen_calls.append(1)
        entered.set()
        assert release.wait(timeout=5.0)
        return (
            "## الهوية والأسلوب\n- يفضل المصرية.\n\n"
            "## المشاريع والقرارات الجارية\n- تطوير بوت تليجرام سريع.\n\n"
            "## الأسماء والمصطلحات المعتمدة\n- ChatGPT Astra",
            None,
        )

    monkeypatch.setattr(text_assist, "generate_prefer_local", _blocking_gen, raising=False)
    monkeypatch.setattr(assistant, "build_agent_brief", lambda *a, **k: {"ok": True, "text": "نفذ التعديل.", "copy_text": "نفذ التعديل.", "footer": "⚡ test", "used_llm": False})

    class _FakeSender:
        def __init__(self):
            self.sent = []
        def send_text(self, text, reply_to=None, parse_mode=None, disable_notification=False):
            self.sent.append(text)
            return len(self.sent)
        def delete_text(self, mid):
            return True

    sender = _FakeSender()
    # الفويس 1
    assert memory.record_voice_turn("ملاحظة أولى", entry_id="d_e1") is False
    # الفويس 2 (يصل للحد 2): _sync_autothread_result يجب أن ينهي record_voice_turn + يرسل التالتة
    # ثم يطلق kick_profile_rewrite في الخلفية بينما الكاتب الخلفي معلق تماماً!
    res_box = {}
    delivery._sync_autothread_result(
        chat_id="1",
        thread_res=None,
        entry_id="d_e2",
        polished_text="ملاحظة ثانية",
        raw_text="ملاحظة ثانية",
        sender=sender,
        reply_anchor=1,
        result=res_box,
        res_lock=threading.Lock(),
    )
    assert res_box.get("brief_msg_id") == 1
    assert len(sender.sent) == 1
    assert entered.wait(timeout=3.0)  # الخلفية دخلت CLI وعلقت عليه، بعد وصول الرسالة التالتة للمستخدم!

    # 2. أثناء تعليق الكاتب الخلفي: محاولة تشغيل كاتب ثانٍ (memory_digest) تخرج فوراً (كاتب واحد فقط!)
    assert memory.process_pending_profile_rewrite(generate_fn=_blocking_gen) is False
    assert len(gen_calls) == 1

    # 3. وصول فويس جديد (دون انتظار MEMORY_LOCK!) لا يضيع ولا يُصفَّر بالكتابة الجارية!
    t_rec = _t.monotonic()
    assert memory.record_voice_turn("ملاحظة ثالثة أثناء الكتابة", entry_id="d_e3") is False
    assert (_t.monotonic() - t_rec) < 1.0

    # نفك تعليق الكاتب الخلفي وننتظر انتهاءه
    release.set()
    deadline = _t.monotonic() + 3.0
    while memory._rewrite_exec_lock.locked() and _t.monotonic() < deadline:
        _t.sleep(0.02)
    assert not memory._rewrite_exec_lock.locked()

    # الفويس الثالث (المتزامن) بقي محفوظاً: turns_since_update == 1 وليس 0!
    st_after = memory._load_mem_state()
    assert st_after["turns_since_update"] == 1
    assert st_after["rewrite_due"] is False

    # 4. فشل/Timeout يحافظ على البروفايل القديم سليماً ويُبقي rewrite_due=True للتعافي بعد Restart
    memory.record_voice_turn("ملاحظة رابعة تكمل الحد", entry_id="d_e4")
    assert memory._load_mem_state()["rewrite_due"] is True
    old_body = memory._read_dynamic_profile_raw()
    assert memory.process_pending_profile_rewrite(generate_fn=lambda s, u: (None, "timeout 180s")) is False
    assert memory._read_dynamic_profile_raw() == old_body
    assert memory._load_mem_state()["rewrite_due"] is True  # محفوظ على القرص بعد Restart!
    # والتعافي اللاحق ينجح ويمسح الاستحقاق:
    assert memory.process_pending_profile_rewrite(generate_fn=lambda s, u: (
        "## الهوية والأسلوب\n- يفضل المصرية.\n\n## الأسماء والمصطلحات المعتمدة\n- ChatGPT Astra\n- Gemini Carbon", None
    )) is True
    assert "Gemini Carbon" in memory._read_dynamic_profile_raw()
    assert memory._load_mem_state()["rewrite_due"] is False


def test_content_filter_500063_breaks_immediately_indexes_without_repeat_loop(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra", "claude-fable-5-2"))
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODEL_MODE", "order")

    archive.append("مشكلة الخطأ 429 وتوزيع الـ VPN والـ Proxy", model="gemini-helium", entry_id="962709f829_blk")
    archive.append("ملاحظة عادية بعدها", model="gemini-helium", entry_id="ok_after_blk")
    seen = []

    def _pv(model, sys_p, usr_p):
        seen.append((model, usr_p[:80]))
        if "962709f829_blk" in usr_p:
            return None, model, 0.8, "فشل المحرك المحلي: [pixverse] failed: err=500063 (The text you entered contains sensitive information)"
        return json.dumps({
            "status": "ok", "summary": "ملاحظة عادية", "topic": "notes",
            "facts": ["ملاحظة عادية مؤكدة"], "glossary_candidates": [], "suggestions": [], "reason": "تم"
        }, ensure_ascii=False), model, 1.2, None

    r1 = memory_index.digest_new_entries(pixverse_fn=_pv)
    assert r1["ok"] is True and r1["failed"] == 0 and r1["blocked"] == 1 and r1["processed"] == 1
    # توقف فوري بعد أول موديل على 500063 (لا يضيع المحاولة على claude-fable-5-2)
    blk_calls = [m for m, u in seen if "962709f829_blk" in u]
    assert blk_calls == ["gpt-6.3-astra"]
    # محفوظ في الفهرس البحثي FTS5 + digest_log + digested_map
    assert memory_index.search("429")
    assert any(r.get("entry_id") == "962709f829_blk" and r.get("status") == "blocked_content" for r in memory_index.read_digest_log())
    assert "962709f829_blk" in (memory._load_mem_state().get("digested_map") or {})
    assert memory.write_health()["errors"] == 0

    note = memory_index.format_digest_notification(r1)
    assert "محجوب محتوى 1" in note

    # الدورة التالية: لا يعيد 962709f829_blk نهائياً!
    seen.clear()
    r2 = memory_index.digest_new_entries(pixverse_fn=_pv)
    assert r2["skipped"] is True and seen == []
