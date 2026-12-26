# -*- coding: utf-8 -*-
"""المراجعة الدورية للذاكرة (T-82): حَكَم أساسي واحتياطي، حارس على كل تعديل، ورجوع كامل."""
import json
import os
import re
import time

import pytest

import config
import memory_cards as mc
import memory_council as council
import memory_index
from test_memory_cards import mem  # noqa: F401  (نفس بيئة البطاقات)

ASTRA, FABLE = "gpt-6.3-astra", "claude-fable-5-2"
CARD = """# Zizo Hub
- بينطقه: زيزو هاب
- هو إيه: تطبيق المهام
- المسار: `D:/x/hub`

## قرارات ثابتة
- [2026-12-10] المهام بتتكتب بالإيد

## آخر نقطة
- [2026-12-20] شاشة المهام خلصت

## السجل
- [2026-12-20] كلام قديم <!--v0-->"""


@pytest.fixture
def box(mem, monkeypatch):  # noqa: F811
    monkeypatch.setattr(council, "Config", config.Config)
    for k, v in {"MEMORY_COUNCIL_MODE": "review", "MEMORY_COUNCIL_EVERY": 3, "MEMORY_COUNCIL_TIMEOUT": 5.0}.items():
        monkeypatch.setattr(config.Config, k, v, raising=False)
    (mem / "projects" / "zizo_hub.md").write_text(CARD, encoding="utf-8")
    (mem / "OWNER_CARD.md").write_text("- **مين:** زيزو، مصري\n- **الشغل:** محل ورد", encoding="utf-8")
    now = time.time()
    rows = [("v1", "2026-12-21", "المالك", "المهام في Zizo Hub تتسجل لوحدها"),
            ("v2", "2026-12-22", "المالك", "المالك بدأ يبيع هدايا بجانب الورد"),
            ("v3", "2026-12-23", "شخص تاني", "شغل المتكلم سواق"),
            ("v4", "2026-12-21", "المالك", "مشروع ورشة النجارة محتاج منشار"),
            ("v5", "2026-12-22", "المالك", "مشروع ورشة النجارة اتفق فيه على اللون الأبيض"),
            ("v6", "2026-12-23", "المالك", "ورشة النجارة هتتسلم آخر الشهر")]
    with open(config.Config.MEMORY_EVENTS_FILE, "w", encoding="utf-8") as f:
        for i, (v, d, by, t) in enumerate(rows):
            f.write(json.dumps({"kind": "digest_fact", "source_entry_id": v, "status": "active", "date": d, "ts": now - 100 + i, "text": t,
                                "extra": {"by": by, "voice_date": d}}, ensure_ascii=False, separators=(",", ":")) + "\n")
    return mem


AUTO = {"op": "replace", "card": "zizo_hub", "old": ["zizo_hub.2"], "text": "المهام بتتسجل لوحدها", "facts": ["F1"]}
WORK = {"op": "replace", "card": "OWNER_CARD", "old": ["OWNER_CARD.2"], "text": "محل ورد وبيع هدايا", "facts": ["F2"]}


def answer(*changes, questions=()):
    return json.dumps({"changes": list(changes), "questions": list(questions)}, ensure_ascii=False)


KEEP_ALL = object()


def models(calls=None, final=None, **behave):
    """behave: astra / fable / judge_fable / judge_astra = نص الرد أو استثناء. final: اللي المراجعين اقترحوه، والحَكَم بياخده كله."""
    def ask(model, system, user, timeout, queue=""):
        key = ("judge_" if "إنت الحَكَم" in system else "") + ("fable" if model == FABLE else "astra")
        if calls is not None:
            calls.append((key, user))
        out = behave.get(key, KEEP_ALL if key.startswith("judge_") else final or answer(AUTO))
        if out is KEEP_ALL:                                              # كل اللي اقترحه المراجع الأول
            out = json.dumps({"keep": re.findall(r"^(1\.\d+) ", user, re.M)})
        if isinstance(out, Exception):
            raise out
        return out
    return ask


def card(box):
    return (box / "projects" / "zizo_hub.md").read_text(encoding="utf-8")


def test_fable_is_the_judge_and_sees_both_without_names(box):
    calls = []
    run = council.run_once(models(calls))
    assert run["judge"] == FABLE and sorted(k for k, _ in calls) == ["astra", "fable", "judge_fable"]
    said = calls[-1][1]
    assert "المراجع رقم 1" in said and "المراجع رقم 2" in said and "Astra" not in said and "Fable" not in said


@pytest.mark.parametrize("broken", [TimeoutError("late"), RuntimeError("down"), "آسف مش هقدر", '{"keep": "x"}', '{"keep": ["1.1"', '{"keep": ["9.9"]}', '{"changes": []}', ""])
def test_astra_judges_when_fable_fails(box, broken):
    run = council.run_once(models(judge_fable=broken))
    assert run["judge"] == ASTRA and run["status"] == "waiting" and len(run["changes"]) == 1
    assert "Astra، لأن Fable ماردش" in council.report(run)
    log = [json.loads(x) for x in (box / "council" / "log.ndjson").read_text(encoding="utf-8").splitlines()]
    assert [(x["model"], x["ok"]) for x in log if x["role"] == "حُكم"] == [(FABLE, False), (ASTRA, True)]


def test_one_proposer_down_the_other_is_enough(box):
    run = council.run_once(models(fable=RuntimeError("down")))
    assert run["proposers"] == [ASTRA] and run["judge"] == FABLE and run["changes"]


@pytest.mark.parametrize("down", [{"astra": OSError(), "fable": OSError()}, {"judge_fable": OSError(), "judge_astra": OSError()}])
def test_nobody_answered_nothing_changes_and_facts_wait(box, down):
    before = card(box)
    run = council.run_once(models(**down))
    assert run["status"] == "failed" and not run["changes"] and card(box) == before
    assert "cursor" not in council._state() and not council.due()
    assert council.due(time.time() + council.RETRY + 5)                  # نفس المعلومات بتتراجع بعدها


def test_proposal_writes_nothing_until_approved(box):
    before = card(box)
    run = council.run_once(models())
    assert card(box) == before and run["status"] == "waiting"
    assert council.apply(run["id"])["status"] == "applied"
    text = card(box)
    assert "- [2026-12-21] المهام بتتسجل لوحدها\n" in text
    assert "- [2026-12-10] المهام بتتكتب بالإيد «مُستبدَل" in text        # القديم لسه في الملف
    shown = mc.show({**mc.pick("زيزو هاب")[0], "sure": True})
    assert "لوحدها" in shown and "بالإيد" not in shown                  # والموديل مابيشوفوش
    assert (box / "council" / "backup" / run["id"] / "zizo_hub.md").read_text(encoding="utf-8") == before
    assert council.apply(run["id"]) == {}                                # ضغطة تانية مابتكتبش مرتين


def test_undo_brings_back_exactly_what_the_model_saw(box):
    seen = mc.show({**mc.pick("زيزو هاب")[0], "sure": True}), mc.owner_card()
    run = council.run_once(models(final=answer(AUTO, WORK)))
    council.apply(run["id"])
    assert "هدايا" in mc.owner_card() and "**الشغل:** محل ورد\n" not in mc.owner_card() + "\n"
    mc.note([{**mc.pick("زيزو هاب")[0], "sure": True}], "كلام جديد", "v9", "2026-12-23")
    assert council.undo(run["id"])["status"] == "applied"
    now = mc.show({**mc.pick("زيزو هاب")[0], "sure": True})
    assert now.split("\nآخر كلام")[0] == seen[0].split("\nآخر كلام")[0] and "كلام جديد" in now
    assert mc.owner_card() == seen[1] and "رجوع عن التعديل" in card(box)
    assert council.undo(run["id"]) == {}


def test_what_he_refused_does_not_come_back(box):
    run = council.run_once(models())
    council.skip(run["id"])
    assert "بالإيد" in card(box) and "مُستبدَل" not in card(box)
    council._save_state(cursor=0.0, tried=0)
    again = council.run_once(models())
    assert not again["changes"] and again["refused"][0]["why"] == "المالك رفضها قبل كده"


@pytest.mark.parametrize("change, why", [
    ({**AUTO, "facts": []}, "تسنده"),
    ({**AUTO, "facts": ["F99"]}, "تسنده"),
    ({**AUTO, "old": ["zizo_hub.77"]}, "مش موجود"),
    ({**AUTO, "card": "nope"}, "مش موجود"),
    ({**AUTO, "text": "المهام بتتسجل لوحدها في Notion"}, "Notion"),
    ({**AUTO, "text": "المهام بتتسجل كل 45 دقيقة"}, "45"),
    ({**AUTO, "text": "المهام في D:/x/hub/tasks.json"}, "مسار"),
    ({**AUTO, "text": "ك" * 230}, "أطول"),
    ({"op": "add", "card": "OWNER_CARD", "text": "**الشغل:** سواق", "facts": ["F3"]}, "بنفسه"),
    ({"op": "add", "card": "zizo_hub", "section": "ممنوع", "text": "شغل السواق", "facts": ["F3"]}, "بنفسه"),
    ({"op": "add", "card": "zizo_hub", "section": "آخر نقطة", "text": "شاشة المهام خلصت", "facts": ["F1"]}, "مكتوبة أصلاً"),
    ({"op": "add", "card": "zizo_hub", "section": "أي حاجة", "text": "المهام لوحدها", "facts": ["F1"]}, "القسم"),
    ({"op": "delete", "card": "zizo_hub", "old": ["zizo_hub.1"], "facts": ["F1"]}, "تسنده"),
    ({"op": "new_card", "name": "سواق", "aliases": ["سواق"], "what": "شغل", "lines": [], "facts": ["F3"]}, "3 فويسات"),
])
def test_the_code_refuses_what_has_no_proof(box, change, why):
    run = council.run_once(models(final=answer(change)))
    assert not run["changes"] and why in run["refused"][0]["why"] and run["status"] == "nothing"


def test_older_words_do_not_beat_a_newer_decision(box):
    (box / "projects" / "zizo_hub.md").write_text(CARD.replace("2026-12-10", "2026-12-22"), encoding="utf-8")
    run = council.run_once(models())
    assert not run["changes"] and "أحدث" in run["refused"][0]["why"]


def test_new_project_gets_a_card_and_undo_retires_it(box):
    new = {"op": "new_card", "name": "ورشة النجارة", "aliases": ["ورشة النجارة", "زيزو هاب", "كلمة ماتقالتش"], "what": "تجهيز الورشة",
           "lines": [{"section": "آخر نقطة", "text": "اللون الأبيض"}, {"section": "آخر نقطة", "text": "السعر 9000"}], "facts": ["F4", "F5", "F6"]}
    run = council.run_once(models(final=answer(new)))
    assert run["changes"][0]["aliases"] == ["ورشة النجارة"] and len(run["changes"][0]["lines"]) == 1
    council.apply(run["id"])
    assert [c["name"] for c in mc.pick("إيه أخبار ورشة النجارة؟")] == ["ورشة النجارة"]
    council.undo(run["id"])
    assert mc.pick("إيه أخبار ورشة النجارة؟") == [] and any(n.endswith(".undone") for n in os.listdir(box / "projects"))


def test_a_line_changed_after_the_proposal_is_left_alone(box):
    run = council.run_once(models())
    mine = card(box).replace("بالإيد", "بالإيد بس")
    (box / "projects" / "zizo_hub.md").write_text(mine, encoding="utf-8")
    assert council.apply(run["id"])["changes"][0]["done"] is False and card(box) == mine


@pytest.mark.parametrize("mode, sent, wrote", [("off", 0, False), ("review", 1, False), ("auto", 1, True)])
def test_the_switch(box, monkeypatch, mode, sent, wrote):
    monkeypatch.setattr(config.Config, "MEMORY_COUNCIL_MODE", mode)
    monkeypatch.setattr(council, "_ask_model", models())
    out = []
    council.cycle(lambda text, markup: out.append((text, markup)))
    assert len(out) == sent and ("مُستبدَل" in card(box)) is wrote
    council.cycle(lambda *a: out.append(a))
    assert len(out) == sent                                              # مابيعيدش على طول


def test_waits_for_enough_new_voices_or_a_week(box, monkeypatch):
    monkeypatch.setattr(config.Config, "MEMORY_COUNCIL_EVERY", 40)
    council._save_state(finished=time.time())
    assert not council.due()
    council._save_state(finished=time.time() - council.WEEK - 5)
    assert council.due()


def test_buttons_work_from_telegram(box, monkeypatch):
    import panel
    import telegram_bot
    run, sent = council.run_once(models()), []
    monkeypatch.setattr(telegram_bot, "_edit_panel", lambda *a: sent.append(a[3]))
    monkeypatch.setattr(telegram_bot, "edit_telegram_reply_markup", lambda *a, **k: sent.append(None))
    for markup in (council.buttons(run), council.buttons({**run, "status": "applied"})):
        for b in [b for row in markup["inline_keyboard"] for b in row]:
            assert panel.parity_key(b["callback_data"]) in panel.COMMAND_PARITY and len(b["callback_data"]) <= 64
    telegram_bot._dispatch_callback("t", 1, 2, f"mc:ok:{run['id']}")
    assert "حدّثت ذاكرتك" in sent[0] and "لوحدها" in card(box)
    telegram_bot._dispatch_callback("t", 1, 2, f"mc:un:{run['id']}")
    assert "رجوع عن التعديل" in card(box)
    assert "قبل كده" in telegram_bot._dispatch_callback("t", 1, 2, "mc:ok:../../x")


@pytest.mark.parametrize("reply, fine", [(("{}", FABLE, 1.0, None), True), (("{}", ASTRA, 1.0, None), False), ((None, FABLE, 1.0, "timeout"), False)])
def test_only_the_asked_model_counts(box, monkeypatch, reply, fine):
    seen = {}
    monkeypatch.setattr(memory_index, "_default_pixverse_digest_caller", lambda m, s, u, **kw: seen.update(kw) or reply)
    if fine:
        assert council._ask_model(FABLE, "s", "u", 7.0) == "{}" and seen == {"queue": "", "timeout_s": 7.0}
    else:
        with pytest.raises(RuntimeError):
            council._ask_model(FABLE, "s", "u", 7.0)


@pytest.mark.parametrize("tight, extra", [(True, []), (False, [FABLE])])
def test_only_one_extra_lane_and_only_with_free_memory(box, monkeypatch, tight, extra):
    monkeypatch.setattr(council, "_tight_memory", lambda: tight)
    lanes, fake = [], models()
    council.run_once(lambda m, s, u, t, q="": lanes.append((m, q)) or fake(m, s, u, t))
    assert [m for m, q in lanes if q] == extra and len(lanes) == 3       # والحَكَم دايماً في طابور البوت


def test_the_judge_picks_by_number_and_can_fix_the_words(box):
    two = answer({**AUTO, "text": "المهام بتتسجل"}, WORK)
    run = council.run_once(models(astra=answer(AUTO), fable=two, judge_fable='كلام {"keep": ["2.1", "2.1"], "edit": {"2.1": "المهام بتتسجل لوحدها"}, "questions": ["تكمّل؟"]}'))
    assert [c["new"] for c in run["changes"]] == ["- [2026-12-21] المهام بتتسجل لوحدها"] and run["questions"] == ["تكمّل؟"]


def test_a_cut_answer_is_not_half_accepted(box):
    run = council.run_once(models(astra=answer(AUTO)[:-9], fable=answer(AUTO)))
    assert run["proposers"] == [FABLE]


def test_the_voice_count_is_not_cut_by_the_facts_cap(box, monkeypatch):
    """T-191: فويسات طويلة طلّعت معلومات كتير: السقف بيقص اللي بيتبعت للموديل، مش عدد الفويسات."""
    monkeypatch.setattr(config.Config, "MEMORY_COUNCIL_EVERY", 40)
    facts = [{"ts": 100.0 + i, "source_entry_id": f"v{i // 6}", "text": f"معلومة {i}"} for i in range(41 * 6)]
    monkeypatch.setattr(council.memory_index, "_iter_facts", lambda: iter(facts))
    council._save_state(cursor=1.0, finished=time.time())
    assert len({f["voice"] for f in council.new_facts(1.0)}) < 40 and len(council.new_facts(1.0)) == council.MAX_FACTS
    assert council.due()
