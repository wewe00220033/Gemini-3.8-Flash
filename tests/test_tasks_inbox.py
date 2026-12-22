# -*- coding: utf-8 -*-
"""«سجل مهمة: ...»: الالتقاط، الحفظ قبل الإرسال، وسحب الكمبيوتر بلا تكرار ولا مسح."""
import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import active_context_watcher as w  # noqa: E402
import delivery  # noqa: E402
import store  # noqa: E402
import tasks_inbox as t  # noqa: E402


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    from config import Config
    monkeypatch.setattr(Config, "MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setattr(delivery.settings, "delivery_mode", lambda: "raw_only")
    return tmp_path / "memory" / "tasks.ndjson"


@pytest.mark.parametrize("text,expected", [
    ("سجل مهمة: كلم أحمد بكرة", ["كلم أحمد بكرة"]),
    ("سجّل مهمة، اشتري راوتر", ["اشتري راوتر"]),
    ("طيب، سجل لي مهمة جديدة أراجع العقد", ["أراجع العقد"]),
    ("ضيف مهمه اتصل بالدكتور", ["اتصل بالدكتور"]),
    ("سجل task: fix bot", ["fix bot"]),
    ("سجل المهمة دي: نظف الجهاز. وبعدها اقفله", ["نظف الجهاز. وبعدها اقفله"]),
    ("الجو حر. وسجل مهمة: ادفع النت. سجل مهمة تانية: كلم البنك", ["ادفع النت.", "كلم البنك"]),
    ("النهارده زحمة، سجل مهمة: كلم البنك", ["كلم البنك"]),
])
def test_command_is_understood(text, expected):
    assert t.parse(text) == expected


@pytest.mark.parametrize("text", [
    "لما أقول سجل مهمة يحفظها", "الميزة اسمها «سجل مهمة: كذا»", "لو قلت لك، سجل مهمة يبقى تحفظ",
    "سجل المهام المفتوحة", "سجل مهام المشروع فين", "متسجلش مهمة", "سجل مهمة:", "اكتب مهمة جداً",
    "احفظ في الذاكرة: اسم ابني", "", None,
])
def test_talking_about_tasks_saves_nothing(text):
    assert t.parse(text) == []


def test_capture_is_append_only_deduplicated_and_survives_a_torn_line(inbox):
    first = t.capture("سجل مهمة: أ", "e1", ts=100)
    assert t.capture("سجل مهمة: أ", "e1") == [dict(first[0], ts=pytest.approx(__import__("time").time(), abs=5))]
    before = inbox.read_bytes()
    inbox.write_bytes(before + b'{"id":"V-to')
    t.capture("سجل مهمة: ب", "e2")
    assert inbox.read_bytes().startswith(before)
    assert [r["text"] for r in store.read_json_lines(str(inbox))] == ["أ", "ب"]


class _Sender:
    def __init__(self, on_send=None):
        self.sent, self.on_send = [], on_send

    def send_text(self, text, *a, **k):
        if self.on_send:
            self.on_send()
        self.sent.append(text)
        return len(self.sent)

    def __getattr__(self, name):
        return lambda *a, **k: None


def _deliver(sender, text="سجل مهمة: كلم أحمد <بكرة>", **kw):
    return delivery.deliver(text, "m", "K", {"elapsed": 1.0}, sender, title_fn=lambda *a, **k: None, **kw)


def test_voice_task_is_on_disk_before_anything_is_sent(inbox):
    s = _Sender(on_send=lambda: (_ for _ in ()).throw(AssertionError("أُرسل قبل الحفظ")) if not inbox.exists() else None)
    _deliver(s)
    assert "كلم أحمد" in inbox.read_text(encoding="utf-8")
    assert any("اتسجلت المهمة ✅" in m and "&lt;بكرة&gt;" in m for m in s.sent[1:])


def test_redelivery_does_not_save_or_confirm_again(inbox):
    s = _Sender()
    _deliver(s, archive_entry=False)
    assert not inbox.exists() and not any("اتسجلت" in m for m in s.sent)


def test_failed_save_is_reported_and_transcript_still_arrives(inbox, monkeypatch):
    monkeypatch.setattr(t.store, "append_json_line", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    s = _Sender()
    _deliver(s)
    assert any("الحفظ فشل" in m for m in s.sent) and len(s.sent) >= 2


def test_typed_task(inbox, monkeypatch):
    import telegram_bot as tb
    out = []
    monkeypatch.setattr(tb, "send_telegram_message", lambda tok, c, text, **k: out.append(text))
    assert tb._capture_text_task("T", "1", {"message_id": 5}, "سجل مهمة: كلم أحمد")
    assert "اتسجلت" in out[0]
    assert not tb._capture_text_task("T", "1", {"message_id": 6, "forward_date": 1}, "سجل مهمة: كلم أحمد")
    assert not tb._capture_text_task("T", "1", {"message_id": 7}, "سجل مهمة: المفتاح AIza" + "Sy" + "A1b2C3d4E5" * 3 + "xyz")
    assert not tb._capture_text_task("T", "1", {"message_id": 8}, "كلام ملصوق طويل.\nسجل مهمة: كذا")
    assert len(store.read_json_lines(str(inbox))) == 1


# ---------- الكمبيوتر ----------
@pytest.fixture
def remote(monkeypatch):
    """يقلّد files.read: صفحات بالأسطر، و404 لو الملف غير موجود."""
    state = {"lines": None, "code": None}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
            assert q["path"] == "/memory/tasks.ndjson"
            code = state["code"] or (404 if state["lines"] is None else 200)
            off, page = int(q["offset"]), int(q["limit"])
            part = (state["lines"] or [])[off:off + page]
            raw = json.dumps({"content": "\n".join(part), "lines": len(part),
                              "hasMore": off + page < len(state["lines"] or [])}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(w, "API_BASE", f"http://127.0.0.1:{srv.server_port}/d/")
    monkeypatch.setattr(w, "TASKS_PAGE", 2)
    yield state
    srv.shutdown()
    srv.server_close()


def _line(i):
    return json.dumps({"id": f"V-{i:08x}", "text": f"مهمة {i}", "ts": 1_797_920_000}, ensure_ascii=False)


def test_pull_reads_all_pages_and_skips_broken_lines(remote):
    assert w.fetch_tasks("d", "K") == []
    remote["lines"] = [_line(1), "{broken", _line(2), _line(3), ""]
    assert [x["text"] for x in w.fetch_tasks("d", "K")] == ["مهمة 1", "مهمة 2", "مهمة 3"]


@pytest.mark.parametrize("code", [401, 403, 429, 500])
def test_pull_failure_is_retryable(remote, code):
    remote["code"] = code
    with pytest.raises(w.PushRetry):
        w.fetch_tasks("d", "K")


def test_merge_keeps_owner_edits_and_never_resurrects_deleted(tmp_path):
    out = tmp_path / "hub" / "مهام.md"
    tasks = [json.loads(_line(i)) for i in (1, 2)]
    assert w.merge_tasks(tasks, str(out)) == 2 and w.merge_tasks(tasks, str(out)) == 0
    text = out.read_text(encoding="utf-8")
    assert text.count("- [ ] ") == 2
    kept = "\n".join(x for x in text.splitlines() if "V-00000002" not in x).replace("- [ ]", "- [x]")
    out.write_text(kept, encoding="utf-8")            # خلّص الأولى ومسح الثانية، وبلا سطر أخير
    assert w.merge_tasks(tasks + [json.loads(_line(3))], str(out)) == 1
    final = out.read_text(encoding="utf-8").splitlines()
    assert final[:len(kept.splitlines())] == kept.splitlines()
    assert "V-00000002" not in "\n".join(final) and final[-1].startswith("- [ ] مهمة 3")
