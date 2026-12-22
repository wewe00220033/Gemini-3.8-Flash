# -*- coding: utf-8 -*-
"""T-54: «عندي إيه مفتوح؟» يترد عليها من ملخص المهام، من غير موديل، ومن غير ما كلام المالك للوكلاء يتفهم غلط."""
import json

import pytest

import assistant
import config
import delivery
import tasks_answer as ta
import telegram_bot


def _state(path, tasks, **more):
    path.write_text(json.dumps({"schema": "zizo_hub_state/v1", "counts": {}, "tasks": tasks, "omitted": 0, "generated_at": "2026-12-23 00:53", **more}, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def hub(tmp_path, monkeypatch):
    p = tmp_path / "zizo_hub_state.json"
    monkeypatch.setattr(config.Config, "ZIZO_HUB_STATE_FILE", str(p))
    _state(p, [
        {"id": "T-1", "title": "شغل ماشي", "status": "in_progress", "priority": "medium"},
        {"id": "T-2", "title": "قرار الاشتراك <b>", "status": "open", "priority": "high"},
        {"id": "T-3", "title": r"نراجع C:\Users\x\secret\notes.md و:8029/:8030", "status": "open", "priority": "low"},
    ] + [{"id": f"T-{n}", "title": f"متأجلة {n}", "status": "deferred", "priority": "low"} for n in range(10, 17)])
    return p


@pytest.mark.parametrize("text,want", [
    ("عندي إيه مفتوح؟", "all"), ("طيب بص يا صديقي، عندي ايه مفتوح دلوقتي؟", "all"), ("قول لي إيه المهام المفتوحة", "all"),
    ("المهام المفتوحة", "all"), ("🗣️1: عندي إيه مفتوح؟", "all"), ("ورايا إيه النهارده؟", "all"), ("عندي كام مهمة؟", "all"), ("إيه اللي فاضل عندي؟", "all"),
    ("يا بوت وريني التاسكات اللي فاضلة", "all"), ("إيه المتأجل عندي؟", "deferred"), ("إيه المهام المؤجلة", "deferred"), ("إيه المهام الشغالة", "in_progress"),
])
def test_real_questions(text, want):
    assert ta.asked(text) == want


@pytest.mark.parametrize("text", [
    "", "تمام", "قول لي كده إيه اللي فاضل تاني", "كمّل المهام المفتوحة", "سجل مهمة: أراجع المهام المفتوحة", "خلص كل المهام اللي فاضلة",
    "البرنامج ده مفتوح المصدر ولا إيه", "عندي مشكلة في المهام المفتوحة", "الملف مفتوح عندي", "إيه المهام اللي الوكيل نفذها", "عندي سؤال",
])
def test_everything_else_is_left_alone(text):
    assert ta.asked(text) == ""


def test_switch_turns_it_off(monkeypatch):
    monkeypatch.setattr(config.Config, "TASKS_ANSWER_ENABLED", False)
    assert ta.asked("عندي إيه مفتوح؟") == ""


def test_reply_lists_tasks_without_paths(hub):
    out = ta.reply()
    assert "شغل ماشي (T-1)" in out and "❗ قرار الاشتراك &lt;b&gt; (T-2)" in out and "2026-12-23 00:53" in out
    assert "Users" not in out and "secret" not in out and "\\" not in out
    assert out.index("شغالة دلوقتي") < out.index("لسه ما بدأتش (2)") < out.index("متأجلة (7)") and "و2 كمان" in out
    late = ta.reply("deferred")
    assert late.count("•") == 7 and "شغل ماشي" not in late


def test_missing_or_broken_file_says_so(hub):
    hub.write_text("{", encoding="utf-8")
    assert ta.reply() == ta._MISSING
    hub.write_text('{"schema": "x"}', encoding="utf-8")
    assert ta.reply() == ta._MISSING
    hub.unlink()
    assert ta.reply() == ta._MISSING
    _state(hub, [], omitted=3)
    assert "مفيش حاجة هنا" in ta.reply() and "3 مهمة كمان" in ta.reply()


class _Sender:
    edit_text = None

    def __init__(self):
        self.sent = []

    def send_text(self, text, reply_to=None, parse_mode=None, **kw):
        self.sent.append((text, reply_to, parse_mode))
        return 77


def test_voice_question_answers_once_and_skips_the_model(hub, monkeypatch):
    monkeypatch.setattr(config.Config, "MEMORY_ENABLED", False)
    monkeypatch.setattr(assistant, "on_voice_turn_complete", lambda **k: pytest.fail("نداء موديل زيادة"))
    s = _Sender()
    delivery._sync_autothread_result("1", {"thread_id": None, "count": 3}, "e1", raw_text="عندي إيه مفتوح؟", intent="ask_bot", sender=s, reply_anchor=5)
    assert len(s.sent) == 1 and "شغل ماشي" in s.sent[0][0] and s.sent[0][1:] == (5, "HTML")


def test_typed_question_answers_and_forwarded_text_does_not(hub, monkeypatch):
    s = _Sender()
    monkeypatch.setattr(telegram_bot, "make_sender", lambda *a, **k: s)
    assert telegram_bot._answer_tasks_question("t", "1", {"message_id": 9}, "عندي إيه مفتوح؟") is True and s.sent[0][1] == 9
    assert telegram_bot._answer_tasks_question("t", "1", {"message_id": 9, "forward_date": 1}, "عندي إيه مفتوح؟") is False
    assert telegram_bot._answer_tasks_question("t", "1", {"message_id": 9}, "كمّل الشغل") is False and len(s.sent) == 1
