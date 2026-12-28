# -*- coding: utf-8 -*-
"""T-242 / B-3: كل سطر في تصنيف واحد، والمجموع مطابق، والأصل مابيتلمسش."""
import collections
import datetime
import importlib.util
import json
import os

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
spec = importlib.util.spec_from_file_location("triage_report", os.path.join(ROOT, "tools", "triage_report.py"))
tr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tr)
NOW = datetime.datetime(2026, 12, 28, 18, tzinfo=tr.da._tz()).timestamp()


@pytest.fixture
def files(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    gl, c, s = src / "glossary.json", src / "c.md", src / "s.md"
    gl.write_text(json.dumps({"entries": [{"id": "g_001", "patterns": ["شلبي"], "replacement": "ChatGPT", "status": "confirmed"},
                                          {"id": "g_002", "patterns": ["أداة"], "replacement": "أداة"}]}, ensure_ascii=False), encoding="utf-8")
    cand = ["كلمة جديدة", "كلمة جديدة [؟]", "ChatGPT", "chatgpt", "شلبي", "اداة"]
    c.write_text("# عنوان\n" + "".join(f"- {i:08x} | 2026-12-28 | pending | `{t}` | سياق <!-- key:gl:{i:08x}:pending -->\n" for i, t in enumerate(cand, 1)) + "سطر غريب\n", encoding="utf-8")
    sugg = ["جملة أولى فيها كلام كتير عن البوت والرسائل", "جملة اولى فيها كلام كتير عن البوت والرسائل!", "جملة أولى فيها كلام كتير عن البوت والرسائل كمان", "الاشتراك هينتهي بعد يومين", "حاجة تانية خالص"]
    s.write_text("# عنوان\n" + "".join(f"- {i:08x} | 2026-12-28 | pending | note | {t} <!-- key:sg:{i:08x}:pending -->\n" for i, t in enumerate(sugg, 1)), encoding="utf-8")
    return str(c), str(s), str(gl)


def test_every_row_has_one_class_and_totals_match(files):
    text, rows, ok = tr.report(*files, now=NOW)
    assert ok and "✅ ماتغيرتش" in text and text.count("✅ مطابق") == 2
    assert [r[1] for r in rows["candidate"]] == ["new", "repeat", "same", "repeat", "known", "known", "bad"]        # «اداة» مش مصدر=هدف: الهمزة فرق
    assert dict(collections.Counter(r[1] for r in rows["suggestion"])) == {"new": 2, "repeat": 1, "similar": 1, "deadline": 1}


def test_out_folder_is_never_the_source_folder(files, tmp_path):
    before = {p: tr.sha(p) for p in files}
    with pytest.raises(SystemExit):
        tr.main([files[0], files[1], "--glossary", files[2], "--out", os.path.dirname(files[0])])
    out = tmp_path / "out"
    assert tr.main([files[0], files[1], "--glossary", files[2], "--out", str(out)]) == 0
    assert sorted(os.listdir(out)) == ["triage_report.md", "triage_rows.tsv"] and {p: tr.sha(p) for p in files} == before
    assert len((out / "triage_rows.tsv").read_text(encoding="utf-8-sig").splitlines()) == 1 + 7 + 5
