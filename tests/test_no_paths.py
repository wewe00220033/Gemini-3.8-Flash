# -*- coding: utf-8 -*-
"""T-71: ولا مسار يظهر في الرسالة التالتة، واسم الملف بسويتش. والكلام العادي اللي فيه شرطة مايتلمسش."""
import pytest

import assistant
import config
import guards
import memory_cards as mc
from test_memory_cards import brief, mem  # noqa: F401  (نفس البيئة)

DIR = "D:/Work/مشروع تجربة/ملفات قديمة"
CARD = f"# OpenCode\n- بينطقه: أوبن كود\n- هو إيه: بيئة البرمجة\n- المسار: `{DIR}`\n## قرارات ثابتة\n- [2026-12-22] الخطوات إجبارية\n"


@pytest.fixture
def card(mem):  # noqa: F811
    (mem / "projects" / "opencode.md").write_text(CARD, encoding="utf-8")
    return mem / "projects" / "opencode.md"


@pytest.mark.parametrize("text, clean", [
    ("في OpenCode، في المسار `D:/Work/.Open-Code.io`. بعتلك", "في OpenCode. بعتلك"),
    ("ده مشروع المذاكرة، ومساره `C:/Users/X/التعليم والمتابعة`.", "ده مشروع المذاكرة."),
    ("📌 غالباً OpenCode. مسار OpenCode: D:/Work/x", "📌 غالباً OpenCode."),
    ("📌 المذاكرة — `C:/a/b c`", "📌 المذاكرة"),
    ("سطر\n- المسار: `C:/x/y`\n- تاني", "سطر\n- تاني"),
    (r"افتح C:\Users\X\بروكسي\00_الفهرس.md وعدّله", "افتح 00_الفهرس.md وعدّله"),
    ("شغّل من /home/container/logs وشوف", "شغّل من (مكان مخفي) وشوف"),
    ("المجلد `Work/.opencode/Orchestrator` ده", "المجلد (مكان مخفي) ده"),
    ("[assistant.py](file:///c:/Users/X/assistant.py#L6) فيه", "assistant.py فيه"),
    (r"افتح \\server\share\x", "افتح (مكان مخفي)"),
    (r"%APPDATA%\Code و ~/.config/x", "(مكان مخفي) و (مكان مخفي)"),
    ("`transcripts/ALL.md` تمام", "`ALL.md` تمام"),
])
def test_paths_go_and_the_sentence_survives(text, clean):
    assert guards.strip_paths(text) == clean and guards.strip_paths(clean) == clean


@pytest.mark.parametrize("text", [
    "التقييم 9/10، و3/5 و1/2 و22/12/2026", "(أحمد/محمود) و HN/HF و CI/CD", "اكتب `/now` أو /goal", "OpenCode / Claude / Gemini",
    "افتح http://127.0.0.1:8025/v1 و https://github.com/a/b/blob/main/x.md كده", "owner/repo-3.8", "المسار اللي مشينا فيه غلط", "الساعة 10:30",
    "    ├── فرع أول", "",
])
def test_normal_text_is_untouched(text):
    assert guards.strip_paths(text) == text


def test_model_never_sees_the_path_and_the_card_keeps_it(card):
    _, seen = brief("بص على أوبن كود")
    assert "بيئة البرمجة" in seen["user"] and "المسار" not in seen["user"] and "Work" not in seen["user"]
    assert "مساره" not in seen["system"] and "ممنوع كتابة أي مسار" in seen["system"]
    assert DIR in card.read_text(encoding="utf-8") and mc.known_paths() == [DIR]


@pytest.mark.parametrize("said", ["بص على أوبن كود", f"بص على أوبن كود في {DIR}"])
def test_invented_or_spoken_path_never_comes_out_anywhere(card, said):
    res, _ = brief(said, f"بص على OpenCode، ومساره {DIR}.\n<brief_context>مسار OpenCode: {DIR}</brief_context>\n<brief_note>شوف C:/z/q</brief_note>")
    shown = " ".join(str(res[k]) for k in ("text", "copy_text", "context", "note", "footer"))
    assert "بص على OpenCode." in res["copy_text"] and not any(x in shown for x in ("Work", "D:", "C:", "تجربة", "قديمة"))


def test_fallback_message_has_no_paths_either(card, monkeypatch):
    res = assistant.build_agent_brief(f"بص على أوبن كود في {DIR} وظبّطه", entry_id="v1", use_llm=False)
    assert "Work" not in res["text"] and "وظبّطه" in res["text"]


@pytest.mark.parametrize("mode, out", [
    ("spoken", "حدّث GEMINI.md والملف، وراجع الملف"),
    ("all", "حدّث GEMINI.md وAGENTS.md، وراجع ملف task.json"),
    ("off", "حدّث الملف والملف، وراجع الملف"),
])
def test_file_names_follow_one_switch(card, monkeypatch, mode, out):
    monkeypatch.setattr(config.Config, "BRIEF_FILE_NAMES", mode)
    res, _ = brief("حدّث ملف جيميني", "حدّث C:/k/GEMINI.md وAGENTS.md، وراجع ملف task.json")
    assert res["copy_text"] == out


def test_tool_names_are_not_files():
    text = "استخدم Node.js و Arena.AI و 3.8"
    assert guards.filter_file_names(text, lambda n: False) == text
