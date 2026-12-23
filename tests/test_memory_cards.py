# -*- coding: utf-8 -*-
"""بطاقات الرسالة التالتة (T-59): المشروع الصح يوصل، القديم مايضيعش، والوسم المقطوع مايظهرش."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import archive  # noqa: E402
import assistant  # noqa: E402
import config  # noqa: E402
import memory  # noqa: E402
import memory_cards as mc  # noqa: E402
import memory_index  # noqa: E402
from test_memory_index import _bind_mem_paths  # noqa: E402

HUB = "# Zizo Hub\n- بينطقه: زيزو هاب، زيزوهب\n- هو إيه: سجل المهام\n## قرارات ثابتة\n- [2026-12-21] من غير نت\n"
BOT = "# بوت التفريغ\n- بينطقه: البوت، بوت التليجرام\n- هو إيه: بيفرّغ الفويسات\n"


@pytest.fixture
def mem(tmp_path, monkeypatch):
    mem_dir, _ = _bind_mem_paths(monkeypatch, tmp_path)
    for m in (mc, archive, assistant, memory_index, memory):      # ملفات اختبار تانية بتعيد تحميل config
        monkeypatch.setattr(m, "Config", config.Config)
    (mem_dir / "projects").mkdir(parents=True)
    (mem_dir / "projects" / "zizo_hub.md").write_text(HUB, encoding="utf-8")
    (mem_dir / "projects" / "bot.md").write_text(BOT, encoding="utf-8")
    (mem_dir / "OWNER_CARD.md").write_text("بيحب المختصر", encoding="utf-8")
    monkeypatch.setattr(config.Config, "MEMORY_CARDS_MODE", "on")
    return mem_dir


def brief(text, answer="الرد", entry_id="v1", **kw):
    seen = {}

    def llm(system, user, use_search=False):
        seen.update(system=system, user=user)
        return answer, None

    return assistant.build_agent_brief(text, entry_id=entry_id, generate_fn=llm, **kw), seen


@pytest.mark.parametrize("said, names", [
    ("ضيف خانة في زيزو هاب", ["Zizo Hub"]),
    ("افتح الـ Zizo Hub وشوف", ["Zizo Hub"]),
    ("عايز أعدّل في البوت وفي زيزو هاب، البوت الأول", ["بوت التفريغ", "Zizo Hub"]),
    ("وبالبوت كمان", ["بوت التفريغ"]),
    ("التابوت القديم", []),
    ("زيزو راح الشغل", []),
])
def test_project_is_picked_by_the_names_he_says(mem, said, names):
    assert [c["name"] for c in mc.pick(said)] == names


def test_unnamed_project_comes_from_the_last_message_and_is_marked_unsure(mem):
    got = mc.pick("كمّل اللي كنا فيه", ["سؤال عن الجو", "صلّح البوت", "ضيف في زيزو هاب"])
    assert [(c["name"], c["sure"]) for c in got] == [("بوت التفريغ", False)] and mc.show(got[0]).startswith("(غالباً")
    assert mc.pick("كمّل", ["الجو حر"]) == []


def test_brief_gets_owner_project_and_recent_messages(mem):
    archive.append("ذاكرت مع الولد درس العلوم", entry_id="old1", polished="ذاكرت مع الولد درس العلوم")
    archive.append("ضيف خانة في زيزو هاب", entry_id="v1")
    res, seen = brief("ضيف خانة في زيزو هاب")
    ref = seen["user"].split("[/MEMORY_REFERENCE]")[0]
    assert res["ok"] and "بيحب المختصر" in ref and "من غير نت" in ref and "درس العلوم" in ref
    assert "بيفرّغ الفويسات" not in ref                          # مشروع تاني ما اتذكرش
    assert ref.count("ضيف خانة في زيزو هاب") == 0                # الفويس الحالي مش «رسالة قديمة»
    assert "بطاقات الذاكرة" in seen["system"]


def test_talking_about_one_project_never_touches_another(mem):
    before = (mem / "projects" / "bot.md").read_bytes()
    for i in range(5):
        brief("ضيف خانة في زيزو هاب", f"خانة رقم {i}", entry_id=f"e{i}")
    brief("ضيف خانة في زيزو هاب", "خانة رقم 4", entry_id="e4")   # نفس الفويس تاني
    text = (mem / "projects" / "zizo_hub.md").read_text(encoding="utf-8")
    assert text.startswith(HUB.rstrip()) and [text.count(f"خانة رقم {i} ") for i in range(5)] == [1] * 5
    assert (mem / "projects" / "bot.md").read_bytes() == before
    shown = mc.show(mc.pick("زيزو هاب")[0])
    assert "خانة رقم 4" in shown and "خانة رقم 1" not in shown and "<!--" not in shown and "من غير نت" in shown


def test_unsure_project_is_not_written_to(mem):
    archive.append("صلّح البوت", entry_id="old")
    before = (mem / "projects" / "bot.md").read_bytes()
    brief("كمّل اللي كنا فيه", entry_id="v2")
    assert (mem / "projects" / "bot.md").read_bytes() == before


def test_off_is_the_same_as_before(mem, monkeypatch):
    monkeypatch.setattr(config.Config, "MEMORY_CARDS_MODE", "off")
    before = (mem / "projects" / "zizo_hub.md").read_bytes()
    _, seen = brief("ضيف خانة في زيزو هاب")
    assert "بطاقة المشروع" not in seen["user"] and "بطاقات الذاكرة" not in seen["system"]
    assert (mem / "projects" / "zizo_hub.md").read_bytes() == before


def test_broken_cards_do_not_stop_the_message(mem, monkeypatch):
    monkeypatch.setattr(mc, "projects", lambda: 1 / 0)
    res, seen = brief("ضيف خانة في زيزو هاب", "وصلت")
    assert res["copy_text"] == "وصلت" and "بطاقة" not in seen["user"]


@pytest.mark.parametrize("tail, suggestions", [
    ("\n\n<suggestion>conflict :: ضرورة الت", 0),                                              # اللي ظهر للمالك: رد مقطوع
    ("\n\n<suggestion>note :: كاملة</suggestion>\n<suggestion>conflict :: ضرورة الت", 1),
    ("\n\n<suggestion>note :: نسي يقفلها\n<glossary_candidate>Fable :: موديل</glossary_candidate>", 1),
    ("\n\n<suggestion>note :: كاملة</suggestion>\n<sugges", 1),
    ("\n\n<brief_note>ملاحظة مقطو", 0),
    ("\n\n<suggestion>note :: كاملة</suggestion>\n</", 1),
])
def test_unclosed_tag_never_reaches_the_owner(mem, tail, suggestions):
    res, _ = brief("ضيف خانة", "المتن كامل." + tail)
    assert res["copy_text"] == "المتن كامل." and res["new_suggestions"] == suggestions and "<" not in res["text"]


def test_tag_named_inside_the_message_stays(mem):
    body = "الوسم <suggestion> بيظهر في آخر الرسالة.\n\nشيله."
    assert brief("كلام", body)[0]["copy_text"] == body
    assert brief("كلام", "أول.\n<suggestion>note :: س\n\nباقي المتن.")[0]["copy_text"] == "أول.\n\nباقي المتن."


def test_search_uses_the_whole_voice(mem):
    filler = "بص يا صديقي دلوقتي عايز اقولك حاجة مهمة جدا"
    for i in range(30):
        memory_index.commit_entry(f"f{i}", f"{filler} رقم {i}", date="2026-12-01")
    memory_index.commit_entry("hit1", f"{filler} عن كهربا المطبخ والسباك", date="2026-11-15")
    memory_index.commit_entry("hit2", f"{filler} كهربا المطبخ فصلت", date="2026-11-16")
    voice = f"{filler} " * 12 + "كهربا المطبخ"
    assert {h["entry_id"] for h in memory_index.search_voice(voice, limit=2)} == {"hit1", "hit2"}
    got = memory_index.search_voice(voice, limit=2, skip_entry_id="hit2")
    assert got[0]["entry_id"] == "hit1" and "كهربا المطبخ" in got[0]["snippet"] and got[0]["date"] == "2026-11-15"
    assert memory_index.search_voice("") == []


def test_failed_new_search_uses_the_old_one_and_keeps_the_index(mem, monkeypatch):
    memory_index.commit_entry("one", "كهربا المطبخ فصلت", date="2026-11-16")
    memory_index.commit_entry("two", "كهربا المطبخ رجعت", date="2026-11-17")
    monkeypatch.setattr(memory_index.math, "log", lambda x: (_ for _ in ()).throw(memory_index.sqlite3.OperationalError("no temp space")))
    quarantined = []
    monkeypatch.setattr(memory_index.store, "quarantine_corrupt", quarantined.append)
    assert {h["entry_id"] for h in memory_index.search_voice("كهربا المطبخ")} == {"one", "two"} and not quarantined


def test_continue_follows_the_newest_message_not_the_oldest(mem):
    archive.append("ظبّط زيزو هاب", entry_id="o1", polished="[نسخة ذهبية مسبوكة] 📌 ظبّط زيزو هاب")
    archive.append("بص على بوت التفريغ", entry_id="o2", polished="بص على بوت التفريغ")
    got = mc.recent_messages("v1")
    assert [b for _, _, b in got] == ["بص على بوت التفريغ", "ظبّط زيزو هاب"]
    picked = mc.pick("كمّل اللي كنا فيه", [f"{t} {b}" for _, t, b in got])
    assert [(c["sure"], "بوت" in c["name"]) for c in picked] == [(False, True)]


def test_fallback_names_the_project_without_unrelated_snippets(mem):
    hit = [{"date": "2026-01-01", "snippet": "كلام قديم مالوش علاقة"}]
    out = assistant._fallback_agent_brief("كمّل", "", hit, "غالباً Zizo Hub")
    assert "غالباً Zizo Hub" in out and "مالوش علاقة" not in out and out.endswith("كمّل")
    assert "السياق" not in assistant._fallback_agent_brief("كمّل", "", hit, "")
    assert "مالوش علاقة" in assistant._fallback_agent_brief("كمّل", "", hit)          # المقفول زي ما كان


@pytest.mark.parametrize("said, shown", [("طب كمّل على اللي كنا فيه", True), ("الجو حر النهارده", False)])
def test_guessed_project_is_shown_only_when_he_says_continue(mem, said, shown):
    archive.append("ظبّط زيزو هاب", entry_id="o1", polished="ظبّط زيزو هاب")
    assert ("📌 غالباً Zizo Hub" in brief(said)[0]["text"]) is shown


def test_model_end_mark_never_reaches_him(mem):
    assert "<|" not in brief("ضيف خانة في زيزو هاب", "الرد كامل.<|end|>")[0]["text"]
    assert "اكتب <|x|> كده" in brief("ضيف خانة في زيزو هاب", "اكتب <|x|> كده في الملف")[0]["text"]


def test_switch_is_saved_and_comes_back_after_restart(mem, monkeypatch):
    import panel
    import settings
    saved = {}
    monkeypatch.setattr(panel, "Config", config.Config)
    monkeypatch.setattr(settings, "set_value", lambda k, v: saved.__setitem__(k, v))
    monkeypatch.setattr(settings, "get", lambda k, default=None: saved.get(k, default))
    panel.apply_setting("memory_cards_mode", "off")
    assert not mc.enabled() and saved["memory_cards_mode"] == "off"
    saved["memory_cards_mode"] = "on"
    panel.apply_persisted_overrides()
    assert mc.enabled() and panel.validate_setting("memory_cards_mode", "yes")[0] is False


# ---------------------------------------------------------------- معلومات قديمة عن موضوع الفويس (T-82)
def _facts(mem, *rows):
    import json
    rows = [(f"x{i}", "2026-12-01", t) for i, t in enumerate(["المالك بيحب الشرح البسيط", "تحديث البرنامج كل أسبوع", "مراجعة الملفات قبل الرفع"] * 5)] + list(rows)
    for v, d, t in rows:
        t = t.split(" مدتها")[0]                                         # نتايج البحث بتجيب كلام الفويس، والمعلومة نفسها مش فيه
        memory_index._safe_sqlite_op(lambda c, v=v, d=d, t=t: (memory_index._upsert_doc_row(
            c, entry_id=v, source_path="x", date=d, kind="voice", topic="notes", content_sha1="", snippet=t, norm_text=memory_index._norm_arabic(t), updated_at=1.0), c.commit()))
    (mem / "events.ndjson").write_text("".join(json.dumps(
        {"kind": "digest_fact", "source_entry_id": v, "ts": i, "text": t}, ensure_ascii=False, separators=(",", ":")) + "\n" for i, (v, d, t) in enumerate(rows)), encoding="utf-8")


KITCHEN = ("k1", "2026-12-05", "بطولة نادي الشطرنج مدتها أربعين يوم للأولاد")
AGAIN = ("k2", "2026-12-06", "بطولة نادي الشطرنج")                      # كلمة في فويس واحد بس مابتتحسبش: غالباً غلطة تفريغ


def test_topic_without_a_card_brings_its_old_facts(mem, monkeypatch):
    _facts(mem, AGAIN, KITCHEN)
    said = "عايز ورقة متابعة لبطولة نادي الشطرنج"
    assert "معلومات قديمة" not in brief(said)[1]["user"]                 # السويتش مقفول
    monkeypatch.setattr(config.Config, "MEMORY_RELATED_FACTS", "on")
    assert "- [2026-12-05] بطولة نادي الشطرنج مدتها أربعين يوم" in brief(said)[1]["user"]
    assert "معلومات قديمة" not in brief("إيه أخبار الجو النهارده يا صديقي")[1]["user"]


def test_related_facts_skip_the_same_voice_and_what_is_known(mem):
    _facts(mem, AGAIN, KITCHEN)
    said = "بطولة نادي الشطرنج"
    assert "2026-12-05" in [f["date"] for f in memory_index.related_facts(said, skip_entry_id="k2")]
    assert memory_index.related_facts(said, skip_entry_id="k1") and "2026-12-05" not in [f["date"] for f in memory_index.related_facts(said, skip_entry_id="k1")]
    assert memory_index.related_facts(said, known=KITCHEN[2]) == []
    assert memory_index.related_facts("") == []


def test_replaced_lines_stay_in_the_file_only(mem):
    p = mem / "projects" / "zizo_hub.md"
    p.write_text(HUB.replace("## السجل", "") + "\n- قديم «مُستبدَل 2026-12-23 بـ: جديد»\n- جديد\n", encoding="utf-8")
    body = [c for c in mc.projects() if c["name"] == "Zizo Hub"][0]["body"]
    assert "- جديد" in body and "قديم" not in body and "قديم" in p.read_text(encoding="utf-8")
