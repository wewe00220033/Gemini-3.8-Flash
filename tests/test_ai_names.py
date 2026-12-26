# -*- coding: utf-8 -*-
"""T-180: اسم مزود أو منصة أو موديل ماتقالش في الفويس مايظهرش في الرسالة التالتة. واسم قاله المالك بأي نطق مابيتشالش."""
import shutil

import pytest

import ai_names
import assistant
import config
import glossary
import memory_cards as mc
from test_memory_cards import brief, mem  # noqa: F401  (نفس البيئة)
from test_vad_and_glossary_v2 import ROOT

CARD = "# OpenCode\n- بينطقه: أوبن كود\n- هو إيه: بيئة البرمجة، والصور فيها من Arena.AI\n## قرارات ثابتة\n- [2026-12-22] الخطوات إجبارية\n"


@pytest.fixture
def gl(tmp_path, monkeypatch):
    """قاموس المشروع الحقيقي، نسخة مؤقتة."""
    path = tmp_path / "gl_real.json"
    shutil.copy2(ROOT / "glossary.json", path)
    g = glossary.Glossary(str(path))
    monkeypatch.setattr(glossary, "get_glossary", lambda: g)
    return g


def strip(said, text, **kw):
    return ai_names.strip_unspoken(text, ai_names.Said(said, **kw))


@pytest.mark.parametrize("text, clean", [
    ("موضوع الصور في OpenCode، بتاع Arena.AI، وتخليه Script", "موضوع الصور في OpenCode، وتخليه Script"),          # تسريب حقيقي 2026-12-24
    ("لو مشكلة إن Claude Code مش بيرد سببها الـ Proxy", "لو مشكلة إن الأداة مش بيرد سببها الـ Proxy"),             # تسريب حقيقي 2026-12-23
    ("يا Claude، راجع الملف", "راجع الملف"),
    ("جرّب على منصة Arena.AI وقولي", "جرّب على المنصة وقولي"),
    ("المنصة (Arena.AI) مش شغالة", "المنصة مش شغالة"),
    ("قارن بين OpenCode وArena.AI وDeepSeek في السرعة", "قارن بين OpenCode في السرعة"),
    ("شغّل Arena.AI وOpenCode", "شغّل OpenCode"),
    ("ابعته لـ Claude، وبـ Kimi K3 كمان", "ابعته للموديل، وبالموديل كمان"),
    ("خلي الـ Claude Opus 5.5 يراجع", "خلي الموديل يراجع"),
    ("سطر أول\n- جرّب NewThing.ai\nسطر تالت", "سطر أول\n- جرّب الأداة\nسطر تالت"),                                 # اسم مش في القايمة، شكله معروف
])
def test_unspoken_names_go_and_the_sentence_survives(gl, text, clean):
    assert strip("بص على أوبن كود", text)[0] == clean
    assert strip("بص على أوبن كود", clean) == (clean, [])


@pytest.mark.parametrize("said, name", [
    ("جرّب أرينا في الموديل", "Arena.AI"), ("كلم شلبي", "ChatGPT"), ("شات جي بي تي", "ChatGPT"), ("جي بي تي", "GPT-6.3"), ("نوت جي بي تي", "NoteGPT"),
    ("دور على هاجن فيس", "Hugging Face"), ("في هاكن فيس", "Hugging Face"), ("اللايت ال ال ام", "LiteLLM"), ("زي زد اي", "Z.AI"), ("اللي هو جي ال ام", "GLM"),
    ("يو اس اي دوت اي اي", "USE.AI"), ("ال اوبن اي اي", "OpenAI"), ("كاربون رفض", "Gemini Carbon"), ("انت وفابيل", "Claude Fable"), ("استره جامد", "ChatGPT Astra"),
    ("جروك", "Grok"), ("كيميك 3", "Kimi K3"), ("كيميكي 3", "Kimi K3"), ("هاجم فيس", "Hugging Face"), ("زي اوبن كود", "Open Code"), ("ميوز ديسك توب", "Muse Desktop"), ("Opus بس", "Claude Opus 5.5"), ("بيكي فيرس", "PixVerse"), ("ويسبر", "Whisper"),
])
def test_a_name_he_said_in_any_way_is_never_touched(gl, said, name):
    text = f"استخدم {name} في الشغل"
    assert strip(said, text) == (text, [])


@pytest.mark.parametrize("said, name", [
    ("قارنها بسرعة", "Arena.AI"), ("ورينا الشغل", "Arena.AI"), ("بعد ما قرينا الملف", "Arena.AI"), ("لما تخلص كلامنا", "Llama"), ("كله كويس", "Codex"), ("زي اي حد", "Z.AI"),
    ("جي بي تي", "NoteGPT"), ("الكود بتاعي", "Claude Code"), ("انت بقى", "Anthropic"),
])
def test_near_sounding_words_do_not_count_as_the_name(gl, said, name):
    assert strip(said, f"استخدم {name}")[1] == [name]


def test_a_refused_nickname_comes_back_as_he_said_it(gl):
    assert strip("حرك الماوس على الزرار", "حرّك الـ Muse AI على الزرار") == ("حرّك الماوس على الزرار", ["Muse AI"])


def test_other_text_and_links_are_untouched(gl):
    text = "ارفعه على GitHub وافتح https://arena.ai/chat وشغّل الـ Script في  Settings ،كده"
    assert strip("أي كلام", text) == (text, [])


def test_memory_name_never_reaches_the_message_the_card_or_the_footer_of_copy(mem, gl):  # noqa: F811
    card = mem / "projects" / "opencode.md"
    card.write_text(CARD, encoding="utf-8")
    res, seen = brief("قارن السرعة في أوبن كود", "قارن السرعة في OpenCode وArena.AI.\n<brief_context>OpenCode مع Arena.AI</brief_context>\n<brief_note>Arena.AI منصة</brief_note>")
    assert "Arena.AI" in seen["user"] and "لم ينطقه المالك" in seen["system"]                  # الذاكرة وصلت للفهم، والقاعدة وصلت معاها
    assert res["copy_text"] == "قارن السرعة في OpenCode." and "Arena" not in res["context"] + res["note"]
    assert res["unspoken_names"] == ["Arena.AI"] and "🚫 اسم ماقلتوش واتشال: Arena.AI" in res["footer"]
    assert "Arena" not in card.read_text(encoding="utf-8").split(mc.LOG_HEADER)[1]              # وإلا يرجع من البطاقة في الفويس اللي بعده


def test_a_spoken_name_stays_in_the_message(mem, gl):  # noqa: F811
    res, _ = brief("جرّب الموديل على أرينا", "جرّب الموديل على Arena.AI")
    assert res["copy_text"] == "جرّب الموديل على Arena.AI" and res["unspoken_names"] == [] and "🚫" not in res["text"]


def test_his_own_words_are_not_filtered_when_no_model_answered(gl, monkeypatch, tmp_path):
    res = assistant.build_agent_brief("كلم Claude وخليه يكمل", use_llm=False, record_review=False)
    assert "كلم Claude وخليه يكمل" in res["copy_text"]


@pytest.mark.parametrize("said, polished", [
    ("افتح ماوس إيه آي", "افتح Muse AI"), ("الماوس اي اي", "الـ Muse AI"), ("ماوس إمبر", "Muse Ember"), ("ميوز وندر", "Muse Wonder"),
    ("جرّب أداة ماوس دي", "جرّب أداة Muse AI دي"), ("ماوس بتاع فيسبوك", "Muse AI بتاع فيسبوك"), ("نعملها بماوس على الفيسبوك", "نعملها بـ Muse AI على الفيسبوك"),
    # ماوس الكمبيوتر، والقاموس، والوكيل اللي اسمه ماوس
    ("كليك بالماوس على فيسبوك", None), ("بيحرك الماوس لوحده", None), ("سكرول اللي هو بالماوس اطلع وانزل", None), ("هشغل الازرار والماوس", None),
    ("عايز اشتري ماوس وكيبورد", None), ("الماوس وقف وانا فاتح فيسبوك", None), ("القاموس بتاع فيسبوك", None), ("وكيل اسمه ماوس وطوني وشات", None),
])
def test_muse_ai_and_the_computer_mouse(gl, said, polished):
    assert gl.apply(said, target="polished", count_hits=False)[0] == (polished or said)


def test_the_raw_message_keeps_a_lone_mouse_as_spoken(gl):
    assert gl.apply("ماوس بتاع فيسبوك", target="raw", count_hits=False)[0] == "ماوس بتاع فيسبوك"
    assert gl.apply("ماوس اي اي", target="raw", count_hits=False)[0] == "Muse AI"


@pytest.mark.parametrize("said, polished", [
    ("في اوبن كود. طيب كمان حاجة صغيرة خالص بعيد عن كل ده: خش انت ومارينا كلموا بعض", "Arena.AI"), ("مش أرينا، فكك منها، شوف مزود تاني", "Arena.AI"),
    ("سافرنا مارينا في الصيف", None), ("ارينا الشغل ده", None), ("عايزك أرينا بين Fable وOpus في اوبن كود", None), ("أرينا بينهم في السرعة، وقول أنهي سيرفر أحسن", None),
    ("ورينا وقارنها وقرينا في اوبن كود", None), ("روحنا مارينا الساحل ومعانا وكيل عقارات", None),
])
def test_arena_needs_a_platform_context(gl, said, polished):
    assert ("Arena.AI" in gl.apply(said, target="polished", count_hits=False)[0]) == bool(polished)
