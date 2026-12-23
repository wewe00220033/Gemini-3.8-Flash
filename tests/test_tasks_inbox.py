# -*- coding: utf-8 -*-
"""«سجل مهمة: ...»: الالتقاط، الحفظ قبل الإرسال، وسحب الكمبيوتر بلا تكرار ولا مسح."""
import json
import os
import sys
import threading
import time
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
    ("سجل المهمة أراجع ملف كذا بكرة", ["أراجع ملف كذا بكرة"]),
    ("ضيف المهمة: كلم البنك", ["كلم البنك"]),
    ("سجل التاسك كلم البنك", ["كلم البنك"]),
])
def test_command_is_understood(text, expected):
    assert t.parse(text) == expected
    assert t.maybe(text)              # كل أمر صريح لازم يفتح بوابة الموديل


@pytest.mark.parametrize("text", [
    "لما أقول سجل مهمة يحفظها", "الميزة اسمها «سجل مهمة: كذا»", "لو قلت لك، سجل مهمة يبقى تحفظ",
    "سجل المهام المفتوحة", "سجل مهام المشروع فين", "متسجلش مهمة", "سجل مهمة:", "اكتب مهمة جداً",
    "احفظ في الذاكرة: اسم ابني", "سجل المهمة دي في السجل وكمل", "سجل المهمة في الملف", "سجلت المهمة خلاص", "", None,
])
def test_talking_about_tasks_saves_nothing(text):
    assert t.parse(text) == []


def _rows(inbox):
    return store.read_json_lines(str(inbox))


def _texts(inbox):
    return [r["text"] for r in _rows(inbox) if r.get("id")]


ASK = "سجل المهمة أراجع ملف كذا بكرة. وبالمناسبة قولي إيه رأيك في موضوع تاني؟"


def test_append_only_and_deduplicated_and_survives_a_torn_line(inbox):
    first = t.capture("سجل مهمة: أ", "e1", ts=100)
    assert [r["id"] for r in t.capture("سجل مهمة: أ", "e1")] == [first[0]["id"]]
    before = inbox.read_bytes()
    inbox.write_bytes(before + b'{"id":"V-to')
    t.capture("سجل مهمة: ب", "e2")
    assert inbox.read_bytes().startswith(before)
    assert _texts(inbox) == ["أ", "ب"]


def test_model_boundaries_win_and_settle_happens_once(inbox):
    assert t.hold(ASK, "s1") and t.hold(ASK, "s1")
    assert len(_rows(inbox)) == 1 and _texts(inbox) == []             # المعلّق ليس مهمة
    ack, note = t.settle(ASK, "s1", ["أراجع ملف كذا بكرة"])
    assert ack == "📝 اتسجلت المهمة ✅\n• أراجع ملف كذا بكرة" and not note
    assert t.settle(ASK, "s1") == ("", "") and t.settle(ASK, "s1", ["غيرها"]) == ("", "")
    assert _texts(inbox) == ["أراجع ملف كذا بكرة"]


def test_fallback_keeps_everything_and_says_so(inbox):
    ack, _ = t.settle(ASK, "s1", None)
    assert _texts(inbox) == [ASK.replace("سجل المهمة ", "")] and "كلام زيادة" in ack


def test_model_rejecting_an_explicit_command_is_visible_not_silent(inbox):
    t.hold(ASK, "s1")
    ack, note = t.settle(ASK, "s1", [])
    assert not ack and "ماسجلتش" in note
    assert _texts(inbox) == [] and t.recover() == []


def test_words_the_owner_never_said_never_replace_an_explicit_task(inbox):
    ack, _ = t.settle(ASK, "s1", [], doubtful=True)
    assert "اتسجلت" in ack and _texts(inbox)[0].startswith("أراجع ملف كذا بكرة")
    ack, note = t.settle("عايزك تسجل لي مهمة", "s2", [], doubtful=True)
    assert not ack and "ماسجلتهاش" in note


def test_ordinary_voice_writes_nothing(inbox):
    text = "النهارده الجو حلو وعايز أراجع الكود"
    assert not t.hold(text, "s1") and t.settle(text, "s1", None) == ("", "") and t.settle(text, "s1", []) == ("", "")
    assert not inbox.exists() and not t.maybe(text)


def test_restart_recovers_only_drafts_left_by_the_previous_run(inbox):
    t.hold(ASK, "old", ts=t._STARTED - 30)
    t.hold("سجل مهمة: خلصت", "done", ts=t._STARTED - 60)
    t.settle("سجل مهمة: خلصت", "done", ["خلصت"])
    t.hold("سجل مهمة: شغالة دلوقتي", "live")
    assert [r["source"] for r in t.recover()] == ["old"]
    assert t.recover() == []


# ---------- الرسالة التالتة ----------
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


@pytest.fixture
def brief(inbox, monkeypatch, tmp_path):
    """delivery.deliver الحقيقي مع موديل مقلّد للرسالة التالتة فقط."""
    import active_context
    import assistant
    import memory
    import memory_index
    from config import Config
    monkeypatch.setattr(Config, "AGENT_BRIEF_ENABLED", True)
    monkeypatch.setattr(Config, "AGENT_BRIEF_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(Config, "SMART_PARTNER_ENABLED", False)
    monkeypatch.setattr(Config, "ACTIVE_CONTEXT_MODE", "off")
    monkeypatch.setattr(memory, "auto_owner_context", lambda *a, **k: "المالك بيشتغل على Falcon-9 مع كريم")
    monkeypatch.setattr(memory_index, "get_index_context", lambda **k: "")
    monkeypatch.setattr(memory_index, "search", lambda *a, **k: [])
    calls = []

    def run(text, reply, sender=None, **kw):
        def chain(system, user, **_):
            calls.append((system, user))
            if isinstance(reply, Exception):
                raise reply
            return {"text": reply, "provider": "pixverse", "model": "m", "elapsed_s": 1.0, "skipped": []}
        monkeypatch.setattr(assistant, "_call_agent_brief_chain", chain)
        s = sender or _Sender()
        delivery.deliver(text, "m", "K", {"elapsed": 1.0}, s, reply_to_id=5, title_fn=lambda *a, **k: None,
                         thread_meta={"chat_id": "1", "msg_id": 5}, **kw)
        return s.sent
    run.calls, run.active_context = calls, active_context
    return run


def test_voice_saves_only_the_task_and_hides_the_tag(brief, inbox):
    sent = brief(ASK, "راجع ملف كذا بكرة، وقولي رأيك.\n<task>أراجع ملف كذا بكرة</task>\n<suggestion>note :: حاجة</suggestion>")
    assert _texts(inbox) == ["أراجع ملف كذا بكرة"]
    assert any(m == "📝 اتسجلت المهمة ✅\n• أراجع ملف كذا بكرة" for m in sent)
    third = [m for m in sent if "تجهيز للوكيل" in m]
    assert len(third) == 1 and "وقولي رأيك" in third[0] and "task&gt;" not in third[0] and "<task" not in third[0]


@pytest.mark.parametrize("reply,expected,acks", [
    ("تمام.\n<task>أراجع ملف كذا بكرة</task>", "أراجع ملف كذا بكرة", 1),
    ("", ASK.replace("سجل المهمة ", ""), 1),
])
def test_live_pipeline_path_with_parallel_brief(brief, inbox, monkeypatch, tmp_path, reply, expected, acks):
    """نفس مسار السيرفر الحي: السبك في الخلفية، والرسالة التالتة تتجهز بالتوازي من الخام."""
    import pipeline_config
    import pipeline_runner
    from config import Config
    from pipeline_runner import CallResult, StageResult
    doc = {"version": 1, "providers": {"f": {"type": "gemini", "model": "m"}},
           "stages": [{"name": "final", "enabled": True, "prompt": "synthesis",
                       "calls": [{"id": "c", "provider": "f", "label": "سبك"}]}]}
    path = tmp_path / "pipeline.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(Config, "PIPELINE_FILE", str(path))
    monkeypatch.setattr(Config, "AGENT_BRIEF_PARALLEL_FROM_RAW", True)
    monkeypatch.setattr(delivery.settings, "delivery_mode", lambda: "dual")
    monkeypatch.setattr(delivery.settings, "compare_mode", lambda: "synthesizer")
    monkeypatch.setattr(pipeline_runner, "run_stage", lambda **k: StageResult(
        k["stage_name"], "ok", [CallResult("c", "f", "m", "ok", "النص المنظم للفويس", elapsed_s=0.1)],
        final_output="النص المنظم للفويس"))
    pipeline_config.reset_cache()
    before = set(threading.enumerate())
    try:
        sent = brief(ASK, reply)
        for th in set(threading.enumerate()) - before:
            while th.ident is None:                                        # ظهر في القايمة قبل ما يبدأ فعلاً
                time.sleep(0.01)
            th.join(timeout=20)
    finally:
        pipeline_config.reset_cache()
    assert _texts(inbox) == [expected] and any("النص المنظم للفويس" in m for m in sent)
    assert sum("اتسجلت المهمة" in m for m in sent) == acks and len(brief.calls) == 1


def test_modes_without_a_third_message_use_the_fallback(brief, inbox, monkeypatch):
    from config import Config
    monkeypatch.setattr(Config, "LOCAL_POLISH_CMD", "x")
    monkeypatch.setattr(delivery.settings, "delivery_mode", lambda: "dual")
    monkeypatch.setattr(delivery.settings, "compare_mode", lambda: "merged")
    monkeypatch.setattr(delivery, "_deliver_merged", lambda *a, **k: threading.current_thread())
    brief(ASK, "لا تُستخدم", polish_fn=lambda *a, **k: ("منظم", None))
    assert _texts(inbox) == [ASK.replace("سجل المهمة ", "")] and brief.calls == []


def test_voice_with_two_tasks(brief, inbox):
    brief("سجل مهمة كلم البنك. وعايزك تسجل كمان مهمة إني أدفع النت", "تمام.\n<task>كلم البنك</task>\n<task>أدفع النت</task>")
    assert _texts(inbox) == ["كلم البنك", "أدفع النت"]


def test_talking_about_the_feature_saves_nothing(brief, inbox):
    sent = brief("بيقول لي ابعت فويس فيه «سجل المهمة»، مثلاً: سجل المهمة أراجع ملف كذا. بس دي عايزين نعدلها", "عدّل الميزة.")
    assert not inbox.exists() and not any("اتسجلت" in m for m in sent)


@pytest.mark.parametrize("leaked", ["أراجع ملف كذا مع كريم على Falcon-9", "إرسال التقرير النهائي للعميل الجديد صباحاً"])
def test_words_from_memory_never_enter_a_task(brief, inbox, leaked):
    brief(ASK, f"تمام.\n<task>{leaked}</task>")
    assert _texts(inbox) == [ASK.replace("سجل المهمة ", "")]


def test_words_from_the_pc_card_never_enter_a_task(brief, inbox, monkeypatch):
    from config import Config
    ac = brief.active_context
    chat = {"source": "antigravity", "id": "c", "title": "خطة الصواريخ", "project": "", "terms": ["Bot-Hosting"],
            "tier": "active", "age_s": 60, "idle_s": 60}
    monkeypatch.setattr(Config, "ACTIVE_CONTEXT_MODE", "full")
    monkeypatch.setattr(ac, "select_relevant", lambda *a, **k: (chat, 1))
    brief(ASK, "تمام.\n<task>أراجع ملف كذا بكرة ضمن خطة الصواريخ</task>")
    assert "الصواريخ" in brief.calls[0][1] and "الصواريخ" not in inbox.read_text(encoding="utf-8")


@pytest.mark.parametrize("reply", [RuntimeError("timeout"), ""])
def test_failed_third_message_falls_back_to_the_explicit_command(brief, inbox, reply):
    sent = brief(ASK, reply)
    assert _texts(inbox) == [ASK.replace("سجل المهمة ", "")]
    assert sum("اتسجلت المهمة" in m for m in sent) == 1


def test_draft_is_on_disk_before_anything_is_sent(brief, inbox):
    def check():
        assert inbox.exists(), "أُرسل قبل الحفظ"
    brief(ASK, "تمام.\n<task>أراجع ملف كذا بكرة</task>", sender=_Sender(on_send=check))


def test_prompt_is_untouched_unless_a_task_is_mentioned(brief, inbox):
    import assistant
    out = brief("اشرحلي وسم HTML", "المتن.\n<task>مش مهمة</task>")
    assert brief.calls[0][0] == assistant.SYSTEM_AGENT_BRIEF and not inbox.exists()
    assert any("مش مهمة" in m for m in out)                         # كلام عن الوسم نفسه لا يُحذف
    brief(ASK, "تمام.")
    assert brief.calls[-1][0] == assistant.SYSTEM_AGENT_BRIEF + assistant.AGENT_BRIEF_TASK_RULES


def test_redelivery_does_not_save_or_confirm_again(brief, inbox):
    sent = brief(ASK, "تمام.\n<task>أراجع ملف كذا بكرة</task>", archive_entry=False)
    assert not inbox.exists() and not any("اتسجلت" in m for m in sent)


def test_failed_save_is_reported_and_transcript_still_arrives(brief, inbox, monkeypatch):
    monkeypatch.setattr(t, "_append", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    sent = brief(ASK, "تمام.\n<task>أراجع ملف كذا بكرة</task>")
    assert any("الحفظ فشل" in m for m in sent) and any("تجهيز للوكيل" in m for m in sent)


def test_names_said_in_arabic_letters_may_be_written_in_latin():
    import assistant
    assert assistant._task_is_grounded("أراجع مشروع GitHub بكرة", "سجل مهمة أراجع مشروع جيت هاب بكرة")
    assert not assistant._task_is_grounded("أراجع مشروع Falcon بكرة", "سجل مهمة أراجع مشروع كلود بكرة")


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
    remote["lines"] = [_line(1), "{broken", '{"source":"s","ts":1,"pending":["مسودة"]}', '{"source":"s","closed":"not_a_task","ts":1}', _line(2), _line(3), ""]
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
