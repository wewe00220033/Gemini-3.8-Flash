# -*- coding: utf-8 -*-
"""T-242 / B-5: بوابة القاموس. لو قاعدة جديدة كسرت حاجة، النشر يقف هنا. محلي بس، ومفيش سطر منها على البوت."""
import importlib.util
import json
import os

import pytest

import glossary

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
LIVE = os.path.join(ROOT, "glossary.json")
spec = importlib.util.spec_from_file_location("glossary_gate", os.path.join(ROOT, "tools", "glossary_gate.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.fixture(scope="module")
def g(tmp_path_factory):
    p = tmp_path_factory.mktemp("gl") / "glossary.json"
    with open(LIVE, encoding="utf-8") as f:
        p.write_text(f.read(), encoding="utf-8")
    return glossary.Glossary(str(p))


def test_live_glossary_passes_the_gate():
    assert gate.check(LIVE) == []


def _e(i, pats, rep):
    return {"id": f"g_9{i}", "patterns": pats, "replacement": rep, "kind": "spelling", "scope": "both", "status": "confirmed", "context_rules": []}


@pytest.mark.parametrize("entries, kind", [
    ([_e(1, ["زعبوط"], "Foo"), _e(2, ["زعبوط"], "Bar")], "clash"),
    ([_e(1, ["زعبوط"], "فرقوع"), _e(2, ["فرقوع"], "Bar")], "chain"),
    ([_e(1, ["زعبوط"], "فرقوع"), _e(2, ["فرقوع"], "زعبوط")], "chain"),
    ([_e(1, ["6 زعبوط"], "GPT-6 زعبوط")], "unstable"),
    ([_e(1, ["زعبوط"], "Foo"), _e(1, ["فرقوع"], "Bar")], "shape"),
], ids=["same phrase", "A-B-C", "cycle", "not idempotent", "same id"])
def test_the_gate_catches_each_kind(tmp_path, entries, kind):
    with open(LIVE, encoding="utf-8") as f:
        doc = json.load(f)
    doc["entries"] = doc["entries"][:3] + entries
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    before = p.read_bytes()
    assert kind in {k for k, _i, _w in gate.check(str(p))} and p.read_bytes() == before


# حالات سلبية دائمة: كل سطر هنا اتقال فعلاً أو اتكسر قبل كده
@pytest.mark.parametrize("text, want", [
    ("شغّل كود هيلث كلوب", "شغّل code-hillclimb"),                  # g_160 ماتاخدش اللي بتاع g_181
    ("شغّل هيلث كلوب", "شغّل design-hillclimb"),
    ("رحت هيلث كلوب جنب النادي", None),
    ("استخدم دوكو", "استخدم Doko"),                              # g_182 مش محرك البحث g_163
    ("افتح دوك دوك جو", "افتح DuckDuckGo"),
    ("استخدم GPT-6 Luna", None),                                 # g_165: كانت بتبقى GPT-GPT-6 Luna
    ("غيّر موديل", "غيّر Model"),
    ("جرّب موديلات", "جرّب Models"),
    ("الـ Model والـ Models", None),
    ("موديل عربية", None),
], ids=range(10))
def test_permanent_cases(g, text, want):
    for target in ("raw", "polished"):
        once = g.apply(text, target, False)[0]
        assert once == (want or text) and g.apply(once, target, False)[0] == once
