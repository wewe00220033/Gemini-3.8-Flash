# -*- coding: utf-8 -*-
"""T-233: قاموس الكلمات اليومية. الجمل من فويسات المالك الحقيقية، ومعاها جمل عادية ماينفعش تتغير."""
import json
import os
import shutil

import pytest

import glossary

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def gl(tmp_path_factory):
    p = tmp_path_factory.mktemp("g") / "glossary.json"
    shutil.copy(os.path.join(ROOT, "glossary.json"), p)
    return glossary.Glossary(str(p))


@pytest.mark.parametrize("said, want", [
    ("شغّل مهارة كود هيلث كلوب على المشروع", "شغّل مهارة code-hillclimb على المشروع"),
    ("كود هيل كلايمب مش ديزاين هيل كلايمب", "code-hillclimb مش design-hillclimb"),
    ("المهارة اسمها هيلث كلوب بتاع الديزاين", "المهارة اسمها design-hillclimb بتاع الديزاين"),
    ("مزود دوكو على بورت 8027", "مزود Doko على"),
    ("الدوكو بتاع البطة بينشئ صور", "الـ Doko بتاع البطة بينشئ صور"),
    ("ابحث على داك داك جو", "ابحث على DuckDuckGo"),
    ("افتح زيزو هوب وسجل المهمة", "افتح Zizo Hub وسجل المهمة"),
    ("مزود اسمه نود جي بي تي", "مزود اسمه NoteGPT"),
    ("استخدم NodeGPT", "استخدم NoteGPT"),
    ("رافع على بوت هوستنج", "رافع على Bot-Hosting"),
    ("الراوتر Huawei GH 630، يعني", "الراوتر Huawei HG630 V2، يعني"),
    ("تحكيم زي أوكستر", "تحكيم زي Orchestrator"),
    ("بورت 31 بتاع no keep", "بتاع NoKeep"),
    ("كلود ميثوس بتاع السيبراني", "Claude Mythos بتاع السيبراني"),
    ("برنامج وورك بادي", "برنامج WorkBuddy"),
    ("برنامج ورك بادي", "برنامج WorkBuddy"),
])
def test_both_messages(gl, said, want):
    for target in ("raw", "polished"):
        assert want in gl.apply(said, target, False)[0]


@pytest.mark.parametrize("said, want", [
    ("تطبيق بودي فيه الأيقونة", "تطبيق WorkBuddy فيه الأيقونة"),
    ("واللي هو Sol 6.1، اختبره", "واللي هو GPT-6.1 Sol، اختبره"),
    ("جرب 6.2 سول", "جرب GPT-6.2 Sol"),
    ("جرب كيمي كي 3.2 فلاش", "جرب Kimi K3.2 Flash"),
])
def test_golden_only(gl, said, want):
    assert gl.apply(said, "polished", False)[0] == want
    assert "GPT-6" not in gl.apply(said, "raw", False)[0] and "WorkBuddy" not in gl.apply(said, "raw", False)[0]


@pytest.mark.parametrize("said", [
    "رحتي عند بطة؟", "أنا بادي من قبلكم بخمس أيام", "بودي أقولك حاجة", "رحت الجيم في هيلث كلوب جنب النادي", "دي عربية كابريول حمرا", "زيزو زيزو زيزو",
    "الورك بيوجعني", "زرع شجر على هوستنج", "GPT-6.1 Sol", "ChatGPT Astra", "Huawei HG630 V2", "Kimi K3.2 Flash", "Claude Mythos", "code-hillclimb", "NoteGPT", "Zizo Hub", "Bot-Hosting", "InfinAll",
])
def test_these_stay_as_they_are(gl, said):
    for target in ("raw", "polished"):
        assert gl.apply(said, target, False)[0] == said


def test_applying_twice_changes_nothing_more(gl):
    for e in gl.entries():
        if int(e["id"][2:]) >= 181:
            for p in e["patterns"]:
                once = gl.apply(f"تطبيق {p}", "polished", False)[0]
                assert gl.apply(once, "polished", False)[0] == once, p


def test_ids_and_new_patterns_are_unique():
    es = json.load(open(os.path.join(ROOT, "glossary.json"), encoding="utf-8"))["entries"]
    assert len({e["id"] for e in es}) == len(es) == 253 and all(e["hits"] == 0 for e in es if int(e["id"][2:]) >= 181)
    new = {glossary.normalize(p) for e in es if int(e["id"][2:]) >= 181 for p in e["patterns"]}
    # «وانك» عن قصد: Rank جوه FUT (g_141)، و«رنك» برّاه (T-248)
    assert new & {glossary.normalize(p) for e in es if int(e["id"][2:]) < 181 for p in e["patterns"]} == {"وانك"}
