# -*- coding: utf-8 -*-
"""T-69: كل معلومة معاها مشروعها ومين قالها وتاريخ الفويس. بسويتش، ومقفول من نفسه."""
import json
from datetime import datetime

import archive
import config
import memory
import memory_cards
import memory_index as mi
from test_memory_index import _bind_mem_paths


def _reply(facts):
    return json.dumps({"status": "ok", "summary": "ملخص", "topic": "coding", "facts": facts, "glossary_candidates": [], "suggestions": [], "reason": "سبب"}, ensure_ascii=False)


def _on(monkeypatch):
    monkeypatch.setattr(config.Config, "MEMORY_FACT_DETAILS_MODE", "on")
    monkeypatch.setattr(memory_cards, "projects", lambda: [{"name": "OpenCode"}, {"name": "Zizo Hub"}])


def test_off_by_default_and_the_prompt_does_not_change():
    assert config.Config.MEMORY_FACT_DETAILS_MODE == "off" and mi._digest_system_prompt() == mi._DIGEST_SYSTEM_PROMPT


def test_on_adds_rules_with_the_real_project_names_and_keeps_the_owner_rule(monkeypatch):
    _on(monkeypatch)
    p = mi._digest_system_prompt()
    assert p.startswith(mi._DIGEST_SYSTEM_PROMPT) and "ممنوع حذف أو فلترة أي بيانات شخصية" in p and "OpenCode، Zizo Hub" in p and "{projects}" not in p
    monkeypatch.setattr(memory_cards, "projects", lambda: 1 / 0)
    assert "(مفيش)" in mi._digest_system_prompt()


def test_facts_carry_project_and_speaker_and_unknown_projects_are_dropped(monkeypatch):
    _on(monkeypatch)
    got, err = mi.parse_digest_json(_reply([
        {"text": "الخطوات إجبارية", "project": "opencode", "by": "المالك", "about": "Turn Review"},
        {"text": "الأسعار هتزيد", "project": "مشروع اخترعه الموديل", "by": "شخص تاني", "about": "السوق"},
        {"text": "كلام عام", "by": "حد"}, "معلومة بالشكل القديم", {"text": ""}, 5,
    ]))
    assert err is None
    assert got["facts"] == ["[OpenCode] الخطوات إجبارية", "[كلام شخص تاني] الأسعار هتزيد", "[المتكلم مش واضح] كلام عام", "معلومة بالشكل القديم"]
    assert got["fact_details"]["[OpenCode] الخطوات إجبارية"] == {"project": "OpenCode", "by": "المالك", "about": "Turn Review"}
    assert "معلومة بالشكل القديم" not in got["fact_details"]


def test_saved_fact_has_its_details_and_shows_the_day_of_the_voice(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    _on(monkeypatch)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra",))
    archive.append("قررت إن الخطوات في أوبن كود تبقى إجبارية", model="gemini-helium", entry_id="fd_1", when=datetime(2026, 9, 21, 15, 0))
    seen = []

    def _pv(model, sys_p, usr_p):
        seen.append(sys_p)
        return _reply([{"text": "الخطوات إجبارية", "project": "OpenCode", "by": "المالك", "about": "OpenCode"}]), model, 1.0, None

    assert mi.digest_new_entries(pixverse_fn=_pv)["processed"] == 1 and "تفاصيل كل معلومة" in seen[0]
    ev = [e for e in memory.read_events() if e["kind"] == "digest_fact"][0]
    day = "2026-09-21"
    assert ev["extra"]["project"] == "OpenCode" and ev["extra"]["by"] == "المالك" and ev["extra"]["voice_date"] == day
    assert f"[{day}] `#coding` [OpenCode] الخطوات إجبارية" in mi.get_index_context()


def test_off_saves_exactly_what_it_saved_before(tmp_path, monkeypatch):
    _bind_mem_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(config.Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra",))
    archive.append("قررت إن الخطوات تبقى إجبارية", model="gemini-helium", entry_id="fd_2", when=datetime(2026, 9, 21, 15, 0))
    assert mi.digest_new_entries(pixverse_fn=lambda m, s, u: (_reply(["الخطوات إجبارية"]), m, 1.0, None))["processed"] == 1
    ev = [e for e in memory.read_events() if e["kind"] == "digest_fact"][0]
    assert ev["text"] == "الخطوات إجبارية" and set(ev["extra"]) == {"model", "source_path"}
