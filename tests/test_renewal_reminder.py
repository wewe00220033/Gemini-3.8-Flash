# -*- coding: utf-8 -*-
"""T-214: تذكير تجديد الاستضافة. دورة 25 ساعة، والتكرار كل ساعة، والزراير، والـ Restart."""
import importlib
import os

import pytest

import config
import renewal_reminder as rr
from config import Config

H = 3600
T0 = rr.FIRST


@pytest.fixture
def box(monkeypatch, tmp_path):
    """شات وهمي: الرسايل اللي ظاهرة فيه {رقم: (نص، زراير)}."""
    monkeypatch.setattr(config, "Config", Config)                       # ملفات اختبار تانية بتعيد تحميل config
    monkeypatch.setattr(rr, "Config", Config)
    monkeypatch.setattr(Config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "RENEWAL_REMINDER", True)
    monkeypatch.setattr(Config, "RENEWAL_EVERY_MIN", 1500)

    class Box:
        chat, n, down = {}, 0, False

        def send(self, text, markup):
            if self.down:
                return None
            self.n += 1
            self.chat[self.n] = (text, markup)
            return self.n

        def run(self, start, end, step=30):
            asked, t = [], start
            while t <= end:
                if rr.tick(self.send, lambda mid: self.chat.pop(mid, None), t):
                    asked.append(t)
                t += step
            return asked
    b = Box()
    b.chat = {}
    return b


def _data(markup):
    return [x.get("callback_data") or x["url"] for row in markup["inline_keyboard"] for x in row]


def test_first_question_comes_25_hours_after_the_renewal_he_confirmed(box):
    import datetime
    assert datetime.datetime.fromtimestamp(T0, datetime.timezone.utc).isoformat() == "2026-12-27T09:17:00+00:00"          # 11:17 القاهرة
    assert box.run(T0, T0 + 25 * H - 30) == [] and not box.chat
    assert box.run(T0 + 25 * H, T0 + 25 * H + 60) == [T0 + 25 * H]
    (text, markup), = box.chat.values()
    assert _data(markup) == [rr.URL, "rn:yes", "rn:no"]
    assert "الأحد 27/12 الساعة 11:17 ص" in text and "فاضل 2 يوم و23 ساعة، لحد الخميس 31/12 الساعة 11:17 ص" in text


def test_it_repeats_every_hour_with_one_question_in_the_chat_until_yes(box):
    asked = box.run(T0 + 25 * H, T0 + 30 * H)
    assert [round((t - T0) / H, 2) for t in asked] == [25, 26, 27, 28, 29, 30] and len(box.chat) == 1          # القديم اتمسح
    text, fresh = rr.renewed(T0 + 30 * H + 600)
    assert fresh and "الجمعة 1/1" in text                                                       # 4 أيام جداد
    assert box.run(T0 + 30 * H + 630, T0 + 55 * H + 570) == []
    assert box.run(T0 + 55 * H + 600, T0 + 55 * H + 700) == [T0 + 55 * H + 600]


def test_not_yet_means_an_hour_from_the_press(box):
    box.run(T0 + 25 * H, T0 + 25 * H)
    assert "الساعة 1:57 م" in rr.later(T0 + 25 * H + 40 * 60) and rr.due_at() == T0 + 26 * H + 40 * 60
    assert box.run(T0 + 25 * H + 41 * 60, T0 + 27 * H) == [T0 + 26 * H + 40 * 60]


def test_not_yet_on_an_old_message_after_a_renewal_changes_nothing(box):
    box.run(T0 + 25 * H, T0 + 25 * H)
    rr.renewed(T0 + 25 * H + 60)
    due = rr.due_at()
    rr.later(T0 + 25 * H + 120)
    assert rr.due_at() == due


def test_double_tap_is_one_renewal_and_an_early_one_counts(box):
    assert rr.renewed(T0 + 26 * H)[1] is True and rr.renewed(T0 + 26 * H + 5)[1] is False
    assert rr.due_at() == T0 + 51 * H
    assert rr.renewed(T0 + 51 * H - H)[1] is True and rr.due_at() == T0 + 75 * H                 # بدري من اللوحة قبل السؤال


def test_a_restart_keeps_the_hour_and_the_open_question(box):
    box.run(T0 + 25 * H, T0 + 25 * H)
    importlib.reload(rr)
    assert box.run(T0 + 25 * H + 30, T0 + 26 * H - 30) == [] and box.run(T0 + 26 * H, T0 + 26 * H) == [T0 + 26 * H]
    assert len(box.chat) == 1
    rr.renewed(T0 + 26 * H + 60)
    importlib.reload(rr)
    assert rr.due_at() == T0 + 51 * H + 60


def test_a_bot_that_was_off_asks_once_when_it_is_back(box):
    assert box.run(T0 + 60 * H, T0 + 60 * H + 600) == [T0 + 60 * H]


def test_telegram_down_tries_again_in_five_minutes_and_keeps_the_old_question(box):
    box.run(T0 + 25 * H, T0 + 25 * H)
    box.down = True
    assert box.run(T0 + 26 * H, T0 + 26 * H + 240) == [] and len(box.chat) == 1
    box.down = False
    assert box.run(T0 + 26 * H + 270, T0 + 26 * H + 600) == [T0 + 26 * H + 300]


def test_yes_while_the_question_is_on_its_way_removes_it(box):
    def send(text, markup):
        rr.renewed(T0 + 25 * H + 1)
        return box.send(text, markup)
    rr.tick(send, lambda mid: box.chat.pop(mid, None), T0 + 25 * H)
    assert box.chat == {} and rr.due_at() == T0 + 50 * H + 1


@pytest.mark.parametrize("bad", ["", "{", "[]", '{"last": "x", "ask_at": null}', '{"last": true}'])
def test_a_broken_file_asks_instead_of_staying_silent(box, bad):
    os.makedirs(os.path.dirname(rr._path()), exist_ok=True)
    open(rr._path(), "w", encoding="utf-8").write(bad)
    assert box.run(T0 + 90 * H, T0 + 90 * H) == [T0 + 90 * H]


def test_the_words_get_stronger_near_the_end(box):
    d = {"last": T0}
    assert "⏳ فاضل 1 يوم و1 ساعة" in rr.left_line(d, T0 + 71 * H) and "⚠️ فاضل 23 ساعة" in rr.left_line(d, T0 + 73 * H)
    assert "⚠️ فاضل 30 دقيقة" in rr.left_line(d, T0 + 95.5 * H)
    assert "🚨" in rr.left_line(d, T0 + 97 * H) and "2 يوم و23 ساعة سماح" in rr.left_line(d, T0 + 97 * H)
    assert "بص بنفسك" in rr.left_line(d, T0 + 200 * H)


def test_switch_and_duration_work_at_once(box, monkeypatch):
    monkeypatch.setattr(Config, "RENEWAL_EVERY_MIN", 1450)
    assert box.run(T0 + 24 * H, T0 + 25 * H)[0] == T0 + 24 * H + 600                           # 24 ساعة و10 دقايق
    monkeypatch.setattr(Config, "RENEWAL_REMINDER", False)
    assert box.run(T0 + 30 * H, T0 + 40 * H) == [] and "التذكير مقفول" in rr.screen(T0 + 40 * H)[0]


# ---------- الزراير نفسها في البوت ----------
@pytest.fixture
def bot(box, monkeypatch):
    import telegram_bot
    posts = []

    class R:
        status_code, text = 200, ""

        def json(self):
            return {"ok": True, "result": {"message_id": 70 + len(posts)}}
    monkeypatch.setattr(telegram_bot, "_tg_post", lambda token, method, payload=None, **k: posts.append((method, payload)) or R())
    monkeypatch.setattr(rr.time, "time", lambda: T0 + 25 * H + 300)

    def press(data):
        posts.clear()
        note = telegram_bot.handle_callback("T", {"id": "c", "data": data, "message": {"message_id": 5, "chat": {"id": 1}}})
        edits = [p for m, p in posts if m == "editMessageText"]
        assert [m for m, _ in posts].count("answerCallbackQuery") == 1
        return note, edits[-1] if edits else None
    return press


def test_buttons_yes_and_not_yet(bot):
    note, edit = bot("rn:no")
    assert "بعد ساعة" in note and _data(edit["reply_markup"]) == [rr.URL, "rn:yes"] and rr.due_at() == T0 + 26 * H + 300
    note, edit = bot("rn:yes")
    assert "اتسجّل" in note and edit["reply_markup"] == {"inline_keyboard": []} and rr.due_at() == T0 + 50 * H + 300


def test_panel_screen_early_renewal_duration_and_switch(bot, monkeypatch):
    import panel
    saved = {}
    monkeypatch.setattr(panel, "apply_setting", lambda k, v: saved.__setitem__(k, v) or setattr(Config, panel.SET_CONFIG_ATTR[k], v))
    _, edit = bot("rn:show")
    assert "تجديد الاستضافة" in edit["text"] and "rn:early" in _data(edit["reply_markup"])
    _, edit = bot("rn:every:1450")
    assert saved == {"renewal_every_min": 1450} and any(x["text"].startswith("◉ 24س") for r in edit["reply_markup"]["inline_keyboard"] for x in r)
    assert "المدى" in bot("rn:every:60")[0] and Config.RENEWAL_EVERY_MIN == 1450                 # قبل 24 ساعة الموقع قافل التجديد
    bot("rn:off")
    assert Config.RENEWAL_REMINDER is False
    bot("rn:on")
    assert "اتسجّل" in bot("rn:early")[0] and rr._load()["last"] == T0 + 25 * H + 300


def test_the_loop_sends_through_telegram_and_never_raises(box, monkeypatch):
    import types

    import main
    sent, gone = [], []
    monkeypatch.setattr(main.telegram_bot, "send_html_get_id", lambda t, c, text, reply_markup=None: sent.append((c, text, reply_markup)) or 9)
    monkeypatch.setattr(main.telegram_bot, "delete_message", lambda t, c, mid: gone.append(mid))
    rt = types.SimpleNamespace(chat_id="77")
    assert main._renewal_tick(rt, "", T0 + 25 * H) is False and main._renewal_tick(rt, "T", T0 + 25 * H) is True
    assert main._renewal_tick(rt, "T", T0 + 26 * H) is True and gone == [9] and sent[0][0] == "77" and len(sent) == 2
    monkeypatch.setattr(rr, "tick", lambda *a: 1 / 0)
    assert main._renewal_tick(rt, "T") is False
