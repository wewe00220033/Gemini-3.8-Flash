# -*- coding: utf-8 -*-
"""Round 13 RAM & safety invariant tests (Opus 5.5 + Astra + Fable + Carbon)."""
import json
import os
import threading
import pytest

from config import Config
import jobs
import memory
import memory_index


@pytest.fixture
def tmp_env(tmp_path, monkeypatch):
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    tx_dir = tmp_path / "transcripts"
    tx_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "MEMORY_DIR", str(mem_dir))
    monkeypatch.setattr(Config, "MEMORY_EVENTS_FILE", str(mem_dir / "events.ndjson"))
    monkeypatch.setattr(Config, "MEMORY_INDEX_FILE", str(mem_dir / "MEMORY_INDEX.md"))
    monkeypatch.setattr(Config, "MEMORY_STATE_FILE", str(mem_dir / "state.json"))
    monkeypatch.setattr(Config, "MEMORY_SUGGESTIONS_FILE", str(mem_dir / "suggestions.md"))
    monkeypatch.setattr(Config, "MEMORY_GLOSSARY_CANDIDATES_FILE", str(mem_dir / "glossary_candidates.md"))
    monkeypatch.setattr(Config, "MEMORY_DIGEST_LOG_FILE", str(mem_dir / "digest_log.ndjson"))
    monkeypatch.setattr(Config, "MEMORY_FTS_DB", str(state_dir / "memory_fts.db"))
    monkeypatch.setattr(Config, "JOBS_FILE", str(state_dir / "jobs.ndjson"))
    memory.reset_state()
    jobs._invalidate_cache()
    yield tmp_path
    memory.reset_state()
    jobs._invalidate_cache()


def test_invariant_1_append_only_and_torn_line_guard(tmp_env):
    ep = memory.events_path()
    # Write a torn line with no trailing newline
    with open(ep, "w", encoding="utf-8") as f:
        f.write('{"v":1,"event_id":"broken')
    ev1 = memory.append_event("voice", "أهلاً بك", source_entry_id="e1")
    ev2 = memory.append_event("voice", "رسالة ثانية", source_entry_id="e2")
    assert ev1["duplicate"] is False
    assert ev2["duplicate"] is False
    rows = memory.read_events()
    assert len(rows) == 2
    assert rows[0]["event_id"] == ev1["event_id"]
    assert rows[1]["event_id"] == ev2["event_id"]
    assert rows[0]["source_entry_id"] == "e1"


def test_invariant_2_keyset_dedup_across_restart_and_review_md(tmp_env):
    r1 = memory.append_event("explicit_memory", "قاعدة Reuse-First دائمة", source_entry_id="s1")
    assert r1["duplicate"] is False
    # Simulate process restart clearing in-memory key-set cache
    memory.reset_state()
    r2 = memory.append_event("explicit_memory", "قاعدة Reuse-First دائمة", source_entry_id="s1")
    assert r2["duplicate"] is True
    assert len(memory.read_events()) == 1

    assert memory.append_suggestion("note", "اقتراح واحد", source_entry_id="s1") is True
    memory.reset_state()
    assert memory.append_suggestion("note", "اقتراح واحد", source_entry_id="s1") is False

    assert memory.append_glossary_candidate("PixVerse", "ctx", source_entry_id="s1") is True
    memory.reset_state()
    assert memory.append_glossary_candidate("PixVerse", "ctx", source_entry_id="s1") is False


def test_invariant_3_concurrent_writes_no_corruption(tmp_env):
    errors = []

    def writer(tag, n):
        try:
            for i in range(n):
                jobs.record(f"j-{tag}-{i}", "received", file_id=f"f-{i}", text=f"نص {tag} {i}")
                jobs.record(f"j-{tag}-{i}", "sent", polished_text=f"منظم {tag} {i}")
                memory.append_event("voice", f"حدث {tag} رقم {i}", source_entry_id=f"ev-{tag}-{i}")
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=writer, args=("a", 80))
    t2 = threading.Thread(target=writer, args=("b", 80))
    t1.start(); t2.start()
    t1.join(); t2.join()
    assert not errors

    # Verify zero torn/corrupt lines
    with open(Config.JOBS_FILE, "r", encoding="utf-8") as f:
        job_lines = [ln for ln in f if ln.strip()]
    assert len(job_lines) == 320
    for ln in job_lines:
        assert isinstance(json.loads(ln), dict)

    assert len(memory.read_events()) == 160
    # Verify metadata-only cache never retains heavy texts
    meta = jobs.load_state_meta()
    assert len(meta) == 160
    sample = next(iter(meta.values()))
    assert "text" not in sample
    assert "polished_text" not in sample
    assert sample.get("_has_text") is True


def test_jobs_find_recent_result_reads_heavy_fields_from_disk(tmp_env):
    jobs.record("j1", "received", file_id="F1", file_unique_id="UQ1")
    jobs.record("j1", "transcribed", text="النص الخام التجريبي")
    jobs.record("j1", "sent", polished_text="النص المنظم التجريبي")
    res = jobs.find_recent_result("UQ1")
    assert res is not None
    assert res["text"] == "النص الخام التجريبي"
    assert res["polished_text"] == "النص المنظم التجريبي"


def test_digest_rebuilds_index_once_and_single_all_md_scan(tmp_env, monkeypatch):
    import archive
    assert archive.append("نص أول للمراجعة", entry_id="a1")
    assert archive.append("نص ثان للمراجعة", entry_id="a2")
    assert archive.append("نص ثالث للمراجعة", entry_id="a3")
    rebuild_calls = {"n": 0}
    orig_rebuild = memory_index.rebuild_memory_index

    def spy_rebuild(*args, **kwargs):
        rebuild_calls["n"] += 1
        return orig_rebuild(*args, **kwargs)

    scan_calls = {"n": 0}
    orig_scan = memory_index._scan_all_md_entries

    def spy_scan(*args, **kwargs):
        scan_calls["n"] += 1
        return orig_scan(*args, **kwargs)

    monkeypatch.setattr(memory_index, "rebuild_memory_index", spy_rebuild)
    monkeypatch.setattr(memory_index, "_scan_all_md_entries", spy_scan)

    def fake_pv(model, sys_p, usr_p):
        return (
            json.dumps({
                "status": "noop",
                "summary": "اختبار",
                "topic": "notes",
                "facts": [],
                "glossary_candidates": [],
                "suggestions": [],
                "reason": "مراجعة اختبارية",
            }, ensure_ascii=False),
            model,
            0.1,
            None,
        )

    res = memory_index.digest_new_entries(max_items=3, pixverse_fn=fake_pv, require_llm=True)
    assert res["ok"] is True
    assert res["processed"] == 3
    assert rebuild_calls["n"] == 1
    assert scan_calls["n"] == 1


def test_pixverse_queues_unified_to_single_queue():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    a_txt = (root / "assistant.py").read_text(encoding="utf-8")
    m_txt = (root / "memory_index.py").read_text(encoding="utf-8")
    assert '"queue": "pixverse_brief"' not in a_txt
    assert '"queue": "pixverse_digest"' not in m_txt
    assert '"queue": "pixverse"' in a_txt
    assert '"queue": "pixverse"' in m_txt
