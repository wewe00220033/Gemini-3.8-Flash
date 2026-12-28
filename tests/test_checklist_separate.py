# -*- coding: utf-8 -*-
"""T-232: التجهيز رسالة، والجرد وقالب الرد رسالة رابعة لوحدهم رداً عليها."""
import re

import pytest

import assistant
import checklist
import tg_format
from test_checklist import ITEMS, VOICE, _live, _messages, brief, cfg, html_text, inbox  # noqa: F401

LONG = [f"بند فيه كلام كتير شوية رقم {i} " * 4 for i in range(40)]


class Sender:
    """بيحفظ كل رسالة: (الرقم، رد على إيه، النص)."""

    def __init__(self, fail_after=None):
        self.out, self.gone, self.fail_after = [], [], fail_after

    def send_text(self, text, reply_to=None, parse_mode=None, **k):
        if self.fail_after is not None and len(self.out) >= self.fail_after:
            raise RuntimeError("net")
        self.out.append((100 + len(self.out), reply_to, text))
        return self.out[-1][0]

    def delete_text(self, mid):
        self.gone.append(mid)


class Block:
    HEAD = checklist.HEAD

    def __init__(self, items):
        self._b = checklist.render(items) if items else ""

    def block(self):
        return self._b

    def add_to(self, text):
        return f"{text}\n\n{self._b}" if self._b else text


def _send(monkeypatch, text, items, separate=True, sender=None, replace=True):
    monkeypatch.setattr(assistant.Config, "CHECKLIST_SEPARATE", separate)
    monkeypatch.setattr(assistant.Config, "AGENT_BRIEF_ENABLED", True)
    monkeypatch.setattr(assistant, "_agent_brief_replace_enabled", lambda: replace)
    monkeypatch.setattr(assistant, "build_agent_brief", lambda *a, **k: {"ok": True, "text": text, "copy_text": text, "footer": "⚡ PixVerse · astra | ⏱️ 12.3ث"})
    s = sender or Sender()
    mid = assistant.send_agent_brief(chat_id="1", entry_id="e", raw_text="خام", sender=s, reply_to_id=50, checklist=Block(items) if items is not None else None)
    assert all(tg_format.utf16_len(t) <= 4000 and t.count("<pre>") == t.count("</pre>") for _, _, t in s.out)
    return mid, s.out


def test_short_voice_brief_alone_then_list_as_a_reply(monkeypatch):
    mid, out = _send(monkeypatch, "رسالة الوكيل", ["أول", "تاني", "تالت"])
    (m3, r3, t3), (m4, r4, t4) = out
    assert mid == m3 and r3 == 50 and r4 == m3
    assert t3 == "<b>🧭 تجهيز للوكيل</b>\n<pre>رسالة الوكيل</pre>"                                # صافي، ومن غير تذييل
    inside, after = html_text(t4).split("هو الأصل.")
    assert "📋 الجرد: 3 بند" in inside and "رسالة الوكيل" not in t4 and t4.count("<pre>") == 1
    assert "PixVerse" in after and "PixVerse" not in inside


@pytest.mark.parametrize("text, items", [("كلام طويل للوكيل. " * 400, ["أول", "تاني", "تالت"]), ("قصير", LONG), ("كلام طويل للوكيل. " * 400, LONG)], ids=["brief", "list", "both"])
def test_long_ones_split_on_their_own_and_nothing_is_lost(monkeypatch, text, items):
    _, out = _send(monkeypatch, text, items)
    at = next(i for i, (_, _, t) in enumerate(out) if "📋 الجرد وقالب الرد" in t)
    first, second = "".join(html_text(t) for _, _, t in out[:at]), "".join(html_text(t) for _, _, t in out[at:])
    assert "الجرد" not in first and "رتّب ردك" not in first and text.strip() in first
    assert [int(x) for x in re.findall(r"^(\d+)\. ", second, re.M)] == list(range(1, len(items) + 1))
    assert "هو الأصل." in second and "PixVerse" in second and out[at][1] == out[0][0]
    assert len(out) > 2


def test_a_list_too_long_leaves_the_template_in_one_piece(monkeypatch):
    items = [f"بند رقم {i} " + "كلام " * 14 for i in range(42)]
    _, out = _send(monkeypatch, "قصير", items)
    last = html_text(out[-1][2])
    assert last.startswith(checklist.TEMPLATE_HEAD) and "المراجعة الذاتية" in last


@pytest.mark.parametrize("items", [None, []])
def test_no_list_means_three_messages_and_the_footer_stays(monkeypatch, items):
    _, out = _send(monkeypatch, "رسالة الوكيل", items)
    assert len(out) == 1 and "PixVerse" in out[0][2] and "الجرد" not in out[0][2]


def test_the_switch_puts_them_back_together(monkeypatch):
    _, out = _send(monkeypatch, "رسالة الوكيل", ["أول", "تاني", "تالت"], separate=False)
    (_, _, t), = out
    assert t.index("رسالة الوكيل") < t.index("📋 الجرد: 3 بند") < t.index("PixVerse")


def test_a_failed_fourth_message_never_breaks_the_third(monkeypatch):
    mid, out = _send(monkeypatch, "رسالة الوكيل", ["أول", "تاني", "تالت"], sender=Sender(fail_after=1))
    assert mid == 100 and len(out) == 1


def test_edit_mode_sends_the_list_too(monkeypatch):
    s = Sender()
    s.edited = []
    s.edit_text = lambda mid, text, mode=None: s.edited.append((mid, text)) or True
    real = assistant.build_agent_brief

    def slow(*a, on_progress=None, **k):
        on_progress("⏳")
        return {"ok": True, "text": "رسالة", "copy_text": "رسالة", "footer": "ف"}
    monkeypatch.setattr(assistant, "_agent_brief_replace_enabled", lambda: False)
    monkeypatch.setattr(assistant, "build_agent_brief", slow)
    monkeypatch.setattr(assistant.Config, "CHECKLIST_SEPARATE", True)
    mid = assistant.send_agent_brief(chat_id="1", entry_id="e", raw_text="خ", sender=s, reply_to_id=50, checklist=Block(["أ ب", "ت ث", "ج ح"]))
    assert real and mid == 100 and s.edited[-1][0] == 100 and "الجرد" not in s.edited[-1][1] and s.out[-1][1] == 100 and "📋 الجرد: 3" in s.out[-1][2]


def test_live_path_second_message_unchanged_and_four_messages(brief, cfg, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(cfg, "CHECKLIST_SEPARATE", True)
    sent = _live(brief, monkeypatch, tmp_path, cfg, VOICE, "الرسالة المتظبطة للوكيل")
    second, _ = _messages(sent)
    i = next(i for i, m in enumerate(sent) if "تجهيز للوكيل" in m)
    assert "الجرد" not in sent[i] and "📋 الجرد: 6 بند" in sent[i + 1] and "📋 الجرد: 6 بند" in second
    pick = lambda t: re.search(r"📋 الجرد: \d.*?هو الأصل\.", t, re.S).group(0)
    assert pick(second) == pick(html_text(sent[i + 1]))


def test_panel_switch_is_wired():
    import panel
    assert panel.SET_CONFIG_ATTR["checklist_separate"] == "CHECKLIST_SEPARATE" and panel.validate_setting("checklist_separate", "off") == (True, False)
