# -*- coding: utf-8 -*-
"""T-242 / B-2: ملفات البيانات ماتختفيش ولا تصغر ساكتة، والنسخة المحلية ماتعديش 48 ساعة، والاسترجاع بنفس البصمة."""
import hashlib
import json
import os
import zipfile

import pytest

NOW = 1798470000.0


@pytest.fixture
def data(fresh_env, tmp_path, monkeypatch):
    import backup
    import config
    import state_guard
    for m in (backup, state_guard):
        monkeypatch.setattr(m, "Config", config.Config)
    root = config.Config.DATA_DIR
    files = {
        "memory/events.ndjson": '{"a": 1}\n' * 50, "memory/suggestions.md": "- سطر\n" * 40, "memory/glossary_candidates.md": "- كلمة\n" * 30,
        "state/jobs.ndjson": "{}\n" * 20,
        "state/glossary_hits.json": json.dumps({"schema_version": 1, "hits": {"g_001": 200, "g_002": 65}}),
        "glossary.json": json.dumps({"schema_version": 1, "entries": [{"id": "g_001"}, {"id": "g_002"}]}),
    }
    for rel, text in files.items():
        _put(root, rel, text)
    return root


def _put(root, rel, text):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def test_growth_is_quiet_and_shrink_or_loss_is_loud_until_accepted(data):
    import state_guard as g
    assert g.check(NOW) == {} and g.measure()["#hits"] == 265
    _put(data, "memory/suggestions.md", "- سطر\n" * 41)
    _put(data, "state/jobs.ndjson", "{}\n")                       # بيتضغط لوحده، فالصغر فيه طبيعي
    assert g.check(NOW) == {}
    _put(data, "memory/suggestions.md", "- سطر\n")
    os.remove(os.path.join(data, "memory", "events.ndjson"))
    for _ in range(2):                                             # التحذير مابيختفيش لوحده
        bad = g.check(NOW)
        assert set(bad) == {"memory/suggestions.md", "memory/events.ndjson"} and "اختفى" in bad["memory/events.ndjson"]
    assert len(g.accept(NOW)) == 2 and g.check(NOW) == {}


def test_counter_reset_like_49d28cb_is_loud(data):
    import state_guard as g
    g.check(NOW)
    _put(data, "state/glossary_hits.json", json.dumps({"hits": {"g_001": 100, "g_002": 64}}))
    assert "265 لـ 164" in g.check(NOW)["#hits"]


def test_whole_state_folder_lost_is_loud(data):
    import shutil
    import state_guard as g
    g.check(NOW)
    shutil.rmtree(os.path.join(data, "state"))
    assert {"state/jobs.ndjson", "state/glossary_hits.json"} <= set(g.check(NOW))


def test_corrupt_counters_are_kept_beside_and_reported(data):
    import glossary
    import state_guard as g
    g.check(NOW)
    _put(data, "state/glossary_hits.json", "{تالف")
    assert "مش مقروء" in g.check(NOW)["#hits"]
    glossary.Glossary(os.path.join(data, "glossary.json"))
    assert [f for f in os.listdir(os.path.join(data, "state")) if "glossary_hits" in f and "corrupt" in f]


def test_removing_a_word_from_the_bot_is_not_an_alarm_but_a_lost_word_is(data):
    import state_guard as g
    import glossary
    _put(data, "glossary.json", json.dumps({"schema_version": 1, "entries": [{"id": "g_900", "patterns": ["زعبوط"], "replacement": "Foo", "kind": "spelling", "status": "confirmed"}]}))
    gl = glossary.Glossary(os.path.join(data, "glossary.json"))
    g.check(NOW)
    assert gl.remove("g_900") and g.check(NOW) == {}
    _put(data, "glossary.json", json.dumps({"entries": []}))
    assert "#words" in g.check(NOW)


def test_doctor_fails_on_shrink_and_the_owner_hears_even_if_already_failing(data, monkeypatch):
    import main
    import observability
    said = []
    rt = type("RT", (), {"watchdog": None, "notifier": type("N", (), {"notify": staticmethod(said.append)})})()
    monkeypatch.setattr(main.jobs, "compact_if_needed", lambda: False)
    monkeypatch.setattr(main.logkit, "enforce_retention", lambda: 0)
    reports = [(["t", "❌ مفاتيح: x"], "fail"), (["t", "❌ مفاتيح: x"], "fail"), (["t", "❌ مفاتيح: x", "❌ ملفات البيانات: y"], "fail"), (["t", "✅ كله"], "ok")]
    monkeypatch.setattr(observability, "doctor_report", lambda **k: reports.pop(0))
    monkeypatch.setattr(main, "_DOCTOR_LAST", {"worst": "ok"})
    for _ in range(4):
        main._periodic_doctor(rt)
    assert len(said) == 3 and "ملفات البيانات" in said[1] and "زالت" in said[2]


def test_doctor_line_for_data_files(data):
    import observability
    line = lambda: [x for x in observability.doctor_report(bot_state={"alive": False}, queue=None, check_telegram=False)[0] if "ملفات البيانات" in x][0]
    assert line().startswith("✅")
    _put(data, "memory/events.ndjson", "{}\n")
    assert line().startswith("❌") and "/doctor_ok" in line()


def test_daily_backup_restores_the_same_hash_and_keeps_weekly_files(data):
    import backup
    os.makedirs(backup.backups_dir(), exist_ok=True)
    _put(data, "backups/backup_2026-12-25_0300.zip", "weekly")
    assert backup.daily_due(NOW)
    for day in range(5):
        res = backup.run_daily(now=NOW + day * 86400)
        assert res["ok"], res
        os.utime(res["path"], (NOW + day * 86400,) * 2)
    assert len(backup.list_local("daily")) == 3 and len(backup.list_local("backup")) == 1
    assert not backup.daily_due(NOW + 4 * 86400 + 3600) and backup.daily_due(NOW + 5 * 86400)
    cmp = backup.compare_with_live(res["path"], ("state/glossary_hits.json", "memory/events.ndjson", "memory/suggestions.md", "memory/glossary_candidates.md"))
    assert len(cmp["same"]) == 4 and not cmp["changed"] and not cmp["gone"]
    with zipfile.ZipFile(res["path"]) as z:
        with open(os.path.join(data, "state", "glossary_hits.json"), "rb") as f:
            assert hashlib.sha256(z.read("state/glossary_hits.json")).digest() == hashlib.sha256(f.read()).digest()
    assert backup.restore_test(res["path"])["ok"]


def test_a_failed_daily_backup_keeps_the_old_ones_and_waits_an_hour(data, monkeypatch):
    import backup
    assert backup.run_daily(now=NOW)["ok"]
    monkeypatch.setattr(backup, "build_public_backup", lambda: (_ for _ in ()).throw(OSError("disk")))
    later = NOW + 2 * 86400
    assert not backup.run_daily(now=later)["ok"] and len(backup.list_local("daily")) == 1
    assert not backup.daily_due(later + 60) and backup.daily_due(later + 3601)


def test_daily_backup_stops_while_a_file_is_missing_so_the_good_copy_stays(data):
    import backup
    import state_guard
    assert backup.run_daily(now=NOW)["ok"]
    state_guard.check(NOW)
    os.remove(os.path.join(data, "memory", "events.ndjson"))
    assert not backup.daily_due(NOW + 2 * 86400)
    state_guard.accept(NOW)
    assert backup.daily_due(NOW + 2 * 86400)


def test_doctor_warns_when_the_newest_backup_passes_48_hours(data):
    import backup
    import observability
    line = lambda now: [x for x in observability.doctor_report(bot_state={"alive": False}, queue=None, check_telegram=False, now=now)[0] if "النسخ الاحتياطي" in x][0]
    backup.mark_done(NOW - 5 * 86400, [], ok=True)
    assert line(NOW).startswith("❌") and "48" in line(NOW)
    backup.run_daily(now=NOW)
    assert line(NOW + 47 * 3600).startswith("✅") and line(NOW + 49 * 3600).startswith("❌")


def test_doctor_ok_command(data, monkeypatch):
    import state_guard
    import telegram_bot as tb
    said = []
    monkeypatch.setattr(tb, "send_telegram_message", lambda t, c, text, **k: said.append(text))
    state_guard.check(NOW)
    _put(data, "memory/events.ndjson", "")
    tb.handle_text("T", "1", {"message_id": 1}, "/doctor_ok")
    assert "نقص من" in said[-1] and state_guard.check(NOW) == {}
