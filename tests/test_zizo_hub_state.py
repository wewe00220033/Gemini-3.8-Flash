# -*- coding: utf-8 -*-
"""ملخص مهام Zizo Hub على الاستضافة: الفاصل 5 دقائق، لا رفع بلا تغيير، لا تسريب، وعطله لا يوقف غيره."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]

import active_context_watcher as w  # noqa: E402
import zizo_hub_state as z  # noqa: E402
from test_active_context import _make_db, api  # noqa: E402,F401

T0 = 1_797_920_000.0


def task(n, **kw):
    return {"id": f"T-{n}", "title": f"مهمة رقم {n}", "status": "open", "priority": "medium",
            "created_at": "2026-12-22 10:00", "evidence": "دليل خاص", "notes": [{"text": "ملاحظة خاصة"}],
            "links": [{"url": "https://private.example/x"}], "steps": [{"id": "B-1", "text": "فرع خاص"}], **kw}


def save(path, *tasks):
    path.write_text(json.dumps({"schema_version": 1, "tasks": list(tasks)}, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def hub(tmp_path):
    src, out, sent = tmp_path / "tasks.json", tmp_path / "runtime" / "hub.json", []
    save(src, task(1))
    clock = {"now": T0}

    def send(data):
        sent.append(json.loads(data))
    up = w.HubUploader(str(src), str(out), send)

    def at(seconds, uploader=up):
        """خطوة بساعة افتراضية، ووقت الملف المحلي يتبعها."""
        clock["now"] = T0 + seconds
        size = uploader.step(clock["now"])
        if size:
            os.utime(out, (clock["now"], clock["now"]))
        return size
    at.src, at.out, at.sent, at.up, at.send = src, out, sent, up, send
    return at


# ---------- الفاصل والتغيير ----------
def test_edits_every_second_upload_once_per_five_minutes(hub):
    times = []
    for s in range(0, 1201):
        save(hub.src, task(1, title=f"تعديل {s}"))
        if hub(s):
            times.append(s)
    assert times == [0, 300, 600, 900, 1200]
    assert hub.sent[-1]["tasks"][0]["title"] == "تعديل 1200"          # آخر حالة، لا طابور قديم


def test_last_edit_of_a_burst_still_arrives(hub):
    hub(0)
    save(hub.src, task(1, title="آخر تعديل"))
    assert [s for s in range(1, 700) if hub(s)] == [300] and hub.sent[-1]["tasks"][0]["title"] == "آخر تعديل"


def test_no_change_no_upload(hub):
    assert hub(0) and not any(hub(s) for s in range(60, 7200, 60)) and len(hub.sent) == 1
    save(hub.src, task(1, evidence="دليل جديد", notes=[]))            # تغيّر ما لا يُرفع أصلاً
    assert not hub(8000)


def test_restart_keeps_the_gap_and_the_fingerprint(hub):
    hub(0)
    save(hub.src, task(1, title="بعد التشغيل"))
    again = w.HubUploader(str(hub.src), str(hub.out), hub.send)
    assert not hub(120, again) and hub(301, again)
    assert not w.HubUploader(str(hub.src), str(hub.out), hub.send).step(T0 + 5000)


@pytest.mark.parametrize("after,next_ok", [(None, 306), (900, 906)])
def test_failure_waits_at_least_the_gap_or_what_the_server_asked(hub, after, next_ok):
    def down(_):
        raise w.PushRetry("HTTP 429", after)
    ok, hub.up.send = hub.up.send, down
    with pytest.raises(w.PushRetry):
        hub(0)
    hub.up.send = ok
    assert not hub(299) and not hub((after or 300) - 1) and not hub.out.exists()
    assert hub(next_ok)


def test_permanent_refusal_turns_only_this_upload_off(hub):
    def refuse(_):
        raise w.PushStop("HTTP 403")
    hub.up.send = refuse
    with pytest.raises(w.PushStop):
        hub(0)
    hub.up.send = hub.send
    assert not hub(5000) and hub.sent == []


def test_damaged_local_copy_and_empty_path(hub):
    hub(0)
    hub.out.write_text("{نص", encoding="utf-8")
    os.utime(hub.out, (T0, T0))
    assert not hub(100) and hub(300)
    assert w.HubUploader("", str(hub.out), hub.send).step(T0) == 0


# ---------- الخصوصية ----------
def test_only_five_fields_and_counts_leave(hub):
    save(hub.src, task(1, started_at="2026-12-22 11:00"), task(2, status="deferred", priority="high"),
         task(3, status="done"), task(4, status="missed"), task(5, priority="high", updated_at="2026-12-22 12:30"))
    hub(0)
    p = hub.sent[0]
    assert p["counts"] == {"total": 5, "open": 2, "in_progress": 1, "done": 1, "deferred": 1, "missed": 1}
    assert [(t["id"], t["status"]) for t in p["tasks"]] == [("T-1", "in_progress"), ("T-5", "open"), ("T-2", "deferred")]
    assert all(set(t) == {"id", "title", "status", "priority", "updated_at"} for t in p["tasks"])
    raw = json.dumps(p, ensure_ascii=False)
    assert not any(x in raw for x in ("خاص", "private.example", "evidence", "notes", "B-1", "مهمة رقم 3", "مهمة رقم 4"))


def test_archived_tasks_are_not_sent(hub):
    save(hub.src, task(1), task(2, archived_at="2026-12-23 07:00"))
    hub(0)
    assert hub.sent[0]["counts"]["total"] == 1 and [t["id"] for t in hub.sent[0]["tasks"]] == ["T-1"]


@pytest.mark.parametrize("path", [
    r"C:\Users\Ali Omar\My Files\خطة.txt", "D:/Work/secret plan/a.txt", r"\\server\share\x", "~/.ssh/id_rsa",
    r"%APPDATA%\App\x.json", "/c/Users/ali/x", "/home/ali/.env", r"C:\Program Files (x86)\App\x", "$env:TEMP\\x",
    "file:///C:/Users/ali/x"])
def test_machine_paths_never_leave(path):
    for title in (f"افتح {path}", f"افتح «{path}» بعد الضهر", f"افتح ({path}) بعد الضهر"):
        out = z.clean_title(title)
        assert not any(x in out for x in ("\\", "Users", "Omar", "ali", "secret", "server", "ssh", "home", "Files", ":/", "x86", "App")), out
    assert "بعد الضهر" in z.clean_title(f"افتح «{path}» بعد الضهر") or z.clean_title(f"افتح «{path}» بعد الضهر") == z.HIDDEN


@pytest.mark.parametrize("secret", [
    "ghp_" + "a1B2" * 9, "123456789:" + "AbCd1234_" * 4, "sk-" + "a1b2c3d4" * 3, "password: hunter2",
    "ali@example.com", "0100 123 4567 89", "f" * 40])
def test_secrets_hide_the_whole_title(secret):
    assert z.clean_title(f"غيّر المفتاح {secret} بسرعة") == z.HIDDEN


def test_useful_titles_survive():
    for t in ("OpenCode: فحص بورت :8031", "تعديل tools/active_context_watcher.py", "T-28 و/أو T-29 بنسبة 50%", "مراجعة 24/7 (PERF-01)"):
        assert z.clean_title(t) == t


def test_memory_file_is_never_opened(hub, monkeypatch):
    (hub.src.parent / "memory_notes.json").write_text('{"notes":[{"text":"قاعدة معلقة","status":"pending"}]}', encoding="utf-8")
    import builtins
    opened, real = [], builtins.open
    monkeypatch.setattr(builtins, "open", lambda f, *a, **k: (opened.append(str(f)), real(f, *a, **k))[1])
    hub(0)
    monkeypatch.undo()
    assert not any("memory" in os.path.basename(f) for f in opened) and "معلقة" not in json.dumps(hub.sent, ensure_ascii=False)


def test_gate_refuses_extra_fields_and_private_text():
    good = z.build({"tasks": [task(1)]})
    assert z.check(z.encode(good))
    for change in ({"note": "x"}, {"title": r"افتح C:\x\y"}, {"title": "a@b.com"}, {"status": "done"}, {"updated_at": "x"}):
        bad = json.loads(z.encode(good))
        bad["tasks"][0].update(change)
        bad["sha256"] = z._digest(bad)
        with pytest.raises(ValueError):
            z.check(z.encode(bad))
    with pytest.raises(ValueError):
        z.check(z.encode(dict(good, memory=[])))


def test_huge_list_stays_small_and_says_so():
    p = z.build({"tasks": [task(n, title="كلمة " * 60) for n in range(1, 900)]})
    assert len(z.encode(p)) <= z.MAX_BYTES and p["omitted"] + len(p["tasks"]) == 899 and z.check(z.encode(p))


def test_reads_only_and_never_writes_next_to_the_tasks(hub):
    before = hub.src.read_bytes()
    hub(0)
    assert hub.src.read_bytes() == before and sorted(p.name for p in hub.src.parent.iterdir()) == ["runtime", "tasks.json"]


# ---------- مع باقي المراقب، بسيرفر HTTP حقيقي ----------
def run_main(tmp_path, monkeypatch, src, pulled):
    db = str(tmp_path / "s.db")
    if not os.path.exists(db):
        _make_db(db, [("a", "A", w.time.time() - 60, "")])
    monkeypatch.setattr(w, "read_api_key", lambda: "TOPKEY")
    monkeypatch.setattr(w, "fetch_tasks", lambda *a: pulled.append(1) or [])
    return w.main(["--db", db, "--out", str(tmp_path / "r" / "card.json"), "--push", "--deployment", "d", "--once",
                   "--tasks-out", str(tmp_path / "v.md"), "--hub-tasks", str(src), "--hub-out", str(tmp_path / "r" / "hub.json")])


def test_card_and_summary_go_to_their_own_files(tmp_path, monkeypatch, api):  # noqa: F811
    src, pulled = tmp_path / "tasks.json", []
    save(src, task(1))
    assert run_main(tmp_path, monkeypatch, src, pulled) == 0
    assert [b["path"] for _, _, b in api[0]] == ["/runtime/active_context.json", "/runtime/zizo_hub_state.json"]
    assert z.check(api[0][1][2]["content"].encode("utf-8")) and pulled == [1]


@pytest.mark.parametrize("trouble", ["429", "500", "403", "redirect", "bytes", "bad_json", "no_tasks_key", "missing"])
def test_trouble_here_never_stops_the_card_or_the_voice_tasks(tmp_path, monkeypatch, api, capsys, trouble):  # noqa: F811
    src, pulled = tmp_path / "tasks.json", []
    save(src, task(1))
    if trouble == "bad_json":
        src.write_text("{", encoding="utf-8")
    elif trouble == "no_tasks_key":
        src.write_text("{}", encoding="utf-8")
    elif trouble == "missing":
        src.unlink()
    else:
        code, body = {"redirect": (302, {}), "bytes": (200, {"ok": True, "bytes": 1})}.get(trouble) or (int(trouble), {})
        api[1].extend([(200, {}, None), (code, {"Location": "/x"}, body)])
    assert run_main(tmp_path, monkeypatch, src, pulled) == 0
    assert (tmp_path / "r" / "card.json").exists() and not (tmp_path / "r" / "hub.json").exists() and pulled == [1]
    out = capsys.readouterr().out
    assert "TOPKEY" not in out and "مهمة رقم" not in out and ("ملخص المهام" in out) == (trouble != "missing")


def test_card_asked_to_wait_so_no_extra_request(tmp_path, monkeypatch, api):  # noqa: F811
    src = tmp_path / "tasks.json"
    save(src, task(1))
    api[1].append((429, {"Retry-After": "60"}, {}))
    assert run_main(tmp_path, monkeypatch, src, []) == 2 and len(api[0]) == 1
