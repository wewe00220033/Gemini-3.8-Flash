# -*- coding: utf-8 -*-
"""T-242 / B-4: المواعيد الحرجة جوه الاقتراحات. الأمثلة سطور حقيقية من suggestions.md."""
import datetime
import json
import os

import pytest

import deadline_alerts as da

H = 3600
TRIAL = "وردت رسالة يوم 27 ديسمبر الساعة 10:23 مساءً نصها: «تنتهي فترة تجربتك المجانية للبرنامج خلال 3 أيام»."


def ts(y, mo, d, h=12, m=0):
    return datetime.datetime(y, mo, d, h, m, tzinfo=da._tz()).timestamp()


AT = ts(2026, 12, 28, 13, 19)
DUE = ts(2026, 12, 30, 22, 23)


@pytest.fixture
def box(fresh_env, monkeypatch):
    import config
    import memory
    monkeypatch.setattr(da, "Config", config.Config)
    os.makedirs(os.path.join(config.Config.DATA_DIR, "state"), exist_ok=True)
    os.makedirs(os.path.dirname(memory.suggestions_path()), exist_ok=True)
    out = []
    return type("B", (), {"out": out, "send": staticmethod(lambda t, m: out.append((t, m)) or len(out)), "sugg": memory.suggestions_path()})


def rows(path, *items):
    with open(path, "w", encoding="utf-8") as f:
        f.write("# عنوان\n" + "".join(f"- {i:08x} | {day} | pending | note | {text} <!-- key:sg:{i:08x}:pending -->\n" for i, (day, text) in enumerate(items, 1)))


@pytest.mark.parametrize("text, due", [
    (TRIAL, DUE),
    ("الاشتراك هينتهي بعد يومين", AT + 2 * 86400),
    ("فاتورة الاستضافة آخر موعد لها 31 ديسمبر الساعة 6 مساءً", ts(2026, 12, 31, 18)),
    ("التجربة المجانية بتنتهي بكرة", AT + 86400),
    ("تجديد الدومين يوم 5/1", ts(2027, 1, 5, 23, 59)),
    ("هيتخصم الاشتراك خلال ٤٨ ساعة", AT + 48 * H),
    ("الاشتراك قرب ينتهي، آخر موعد 2027-01-03", ts(2027, 1, 3, 23, 59)),
], ids=range(7))
def test_understood_deadline(text, due):
    assert da.detect(text, AT) == {"due": due}


@pytest.mark.parametrize("text", [
    "ذكر زيزو أن الفترة التجريبية المجانية لـ Opus قاربت على الانتهاء، وقدّر المتبقي بيوم أو يومين تقريباً.",
    "بتاريخ 2026-12-22، توجد حصة استخدام كبيرة متبقية لدى Opus، لكن الأيام المتبقية للاستفادة منها أوشكت على الانتهاء.",
    "آخر موعد لدفع الفاتورة يوم الخميس",
    "الاشتراك هينتهي بعد شهر",
], ids=range(4))
def test_vague_deadline_is_a_question_not_a_guess(text):
    assert da.detect(text, AT) == {"due": None}


@pytest.mark.parametrize("text", [
    "النموذج التجاري المقترح لنظام الكاشير يشمل التحميل والتفعيل عبر الإنترنت وتجربة مجانية لمدة أسبوع، ثم اشتراكًا سنويًا مدفوعًا.",
    "نصف ساعة أو ساعة أو ساعتان أمثلة لمدد التشغيل الممكنة، مع إمكانية الإغلاق التلقائي بعد انتهاء المدة.",
    "ذكر المالك أن الكوتا المتبقية لديه تقترب من الصفر وأن موعد التجديد قريب.",
    "أجّل المتحدث الكشف عن سبب إلغاء الاشتراكات إلى ما بعد انتهاء فلترة Google، ولم يذكر السبب الفعلي في هذا المدخل.",
    "اختبار استمرارية الذاكرة عند الانتقال بين وكيلين مختلفين بسبب انتهاء حصة الاستخدام أو الرصيد أو الاشتراك.",
    "بحسب المتحدث، قد يُخصم دولار للتحقق من البطاقة لكل حساب أو عملية تفعيل، وقد يُسترد خلال 24 ساعة مع احتمال وجود رسوم.",
    "الجلسة الحالية أوشكت على الانتهاء، والمالك غير متأكد من إمكانية إرسال رسالة أخرى.",
    "لغيت الاشتراك اللي هينتهي بعد يومين",
    "الاشتراك انتهى يوم 3 ديسمبر، وكان هينتهي بدري",
], ids=range(9))
def test_ordinary_talk_never_alerts(text):
    assert da.detect(text, AT) is None


def test_now_then_24h_then_6h_then_silence_and_restart_never_repeats(box):
    rows(box.sugg)
    assert da.note([TRIAL], AT, "v1", now=AT) == 1 and da.note([TRIAL], AT, "v1", now=AT) == 0
    sent = []
    t = AT
    while t < DUE + 40 * H:                                       # كل نداء بيقرا الحالة من القرص، فهو زي بوت اشتغل من جديد
        if da.tick(box.send, t):
            sent.append(round((DUE - t) / H, 1))
        t += 600
    assert len(sent) == 3 and sent[0] > 50 and 23.8 <= sent[1] <= 24 and 5.8 <= sent[2] <= 6
    assert "10:23" in box.out[0][0] and TRIAL in box.out[0][0]


def test_close_deadline_sends_one_message_not_three(box):
    rows(box.sugg)
    da.note(["الاشتراك هينتهي بعد 5 ساعات"], AT, now=AT)
    assert da.tick(box.send, AT) == 1 and da.tick(box.send, AT + H) == 0


def test_failed_send_is_retried_after_five_minutes_and_not_lost(box):
    rows(box.sugg)
    da.note([TRIAL], AT, now=AT)
    calls = []
    assert da.tick(lambda *a: calls.append(1), AT) == 0 and da.tick(box.send, AT + 60) == 0 and da.tick(box.send, AT + 301) == 1 and len(calls) == 1


def test_done_button_stops_and_vague_answer_sets_the_date(box):
    rows(box.sugg)
    da.note([TRIAL], AT, now=AT)
    da.tick(box.send, AT)
    key = box.out[0][1]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
    assert "مش هفكّرك" in da.answer("done", key, AT) and da.tick(box.send, DUE - H) == 0
    da.note(["التجربة المجانية قربت تنتهي"], AT, now=AT)
    da.tick(box.send, AT)
    assert "مش هخمّنه" in box.out[-1][0]
    assert "اتسجّل" in da.answer("3", box.out[-1][1]["inline_keyboard"][0][1]["callback_data"].split(":")[2], AT)
    assert da.tick(box.send, AT + H) == 0 and da.tick(box.send, AT + 2 * 86400 + 60) == 1
    assert da.answer("done", "مفيش").startswith("الموعد ده مش")


def test_first_run_is_one_combined_message_and_never_again(box):
    rows(box.sugg, ("2026-12-21", "الفترة التجريبية المجانية قاربت على الانتهاء"), ("2026-12-01", "الاشتراك هينتهي 5 يناير"),
         ("2026-12-28", TRIAL), ("2026-12-28", "فاتورة الاستضافة آخر موعد لها 31 ديسمبر الساعة 6 مساءً"), ("2026-12-27", "الاشتراك هينتهي بعد 3 ساعات"))
    with open(box.sugg, "rb") as f:
        before = f.read()
    assert da.tick(box.send, AT) == 1
    text, markup = box.out[0]
    assert "10:23" in text and "31 ديسمبر" in text and "قاربت" not in text and "5 يناير" not in text and "3 ساعات" not in text
    assert len(markup["inline_keyboard"]) == 2 and da.tick(box.send, AT + 60) == 0
    with open(box.sugg, "rb") as f:
        assert f.read() == before


def test_real_history_gives_one_message_for_the_trial(box):
    rows(box.sugg, ("2026-12-21", "ذكر زيزو أن الفترة التجريبية المجانية لـ Opus قاربت على الانتهاء، وقدّر المتبقي بيوم أو يومين تقريباً."), ("2026-12-28", TRIAL))
    assert da.tick(box.send, AT) == 1 and TRIAL in box.out[0][0] and "Opus" not in box.out[0][0]


def test_archive_voices_with_passed_deadlines_are_silent(box):
    rows(box.sugg)
    assert da.note(["الاشتراك هينتهي بعد يومين", "التجربة المجانية قربت تنتهي"], AT - 10 * 86400, now=AT) == 0


def test_one_voice_with_a_clear_and_a_vague_line_alerts_once(box):
    rows(box.sugg)
    assert da.note([TRIAL, "التجربة المجانية قربت تنتهي", "تجربتك المجانية هتنتهي يوم 30 ديسمبر الساعة 10:23 مساءً"], AT, now=AT) == 1


def test_switch_off_and_corrupt_state(box, monkeypatch):
    rows(box.sugg)
    monkeypatch.setattr(da.Config, "DEADLINE_ALERTS", False)
    assert da.note([TRIAL], AT, now=AT) == 0 and da.tick(box.send, AT) == 0
    monkeypatch.setattr(da.Config, "DEADLINE_ALERTS", True)
    with open(da._path(), "w", encoding="utf-8") as f:
        f.write("{تالف")
    assert da.note([TRIAL], AT, now=AT) == 1


def test_buttons_reach_the_bot(box, monkeypatch):
    import telegram_bot as tb
    rows(box.sugg)
    da.note([TRIAL], AT, now=AT)
    da.tick(box.send, AT)
    data = box.out[0][1]["inline_keyboard"][0][0]["callback_data"]
    assert len(data.encode()) <= 64
    edits = []
    monkeypatch.setattr(tb, "_edit_panel", lambda *a, **k: edits.append(a))
    monkeypatch.setattr(tb, "_http_post", lambda *a, **k: None)
    tb.handle_callback("T", {"id": "c", "data": data, "message": {"message_id": 5, "chat": {"id": 1}}})
    assert edits and "مش هفكّرك" in edits[0][3] and list(json.load(open(da._path(), encoding="utf-8"))["items"].values())[0]["done"]
