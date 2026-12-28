# -*- coding: utf-8 -*-
"""اختبارات فصل عدّادات القاموس (hits) إلى state/glossary_hits.json خارج Git (T-236)."""

import json
import logging
import os
import shutil

from glossary import Glossary

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def _copy_glossary(tmp_path, reset_hits=True):
    gl_path = tmp_path / "glossary.json"
    shutil.copy2(os.path.join(ROOT, "glossary.json"), gl_path)
    if reset_hits:
        doc = json.loads(gl_path.read_text(encoding="utf-8"))
        for e in doc.get("entries", []):
            e["hits"] = 0
        gl_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return gl_path


def test_apply_updates_sidecar_without_touching_glossary_json(tmp_path):
    gl_path = _copy_glossary(tmp_path, reset_hits=True)
    g = Glossary(str(gl_path))

    before_bytes = gl_path.read_bytes()
    before_mtime = gl_path.stat().st_mtime_ns

    out, n = g.apply("شلبي شلبي", target="polished", count_hits=True)
    assert n == 2 and "ChatGPT" in out
    assert g.find("g_001")["hits"] == 2

    # glossary.json على القرص لم يُلمس نهائياً
    assert gl_path.read_bytes() == before_bytes
    assert gl_path.stat().st_mtime_ns == before_mtime

    side_path = tmp_path / "state" / "glossary_hits.json"
    assert side_path.is_file()
    side = json.loads(side_path.read_text(encoding="utf-8"))
    assert side["schema_version"] == 1
    assert side["hits"]["g_001"] == 2

    g2 = Glossary(str(gl_path))
    assert g2.find("g_001")["hits"] == 2


def test_git_pull_and_restart_preserve_hits_from_sidecar(tmp_path):
    gl_path = _copy_glossary(tmp_path, reset_hits=True)
    g = Glossary(str(gl_path))

    _, n = g.apply("شلبي شلبي شلبي", target="polished", count_hits=True)
    assert n == 3 and g.find("g_001")["hits"] == 3

    # محاكاة git pull: إعادة كتابة glossary.json بالكامل بـ hits=0 وإضافة مدخل جديد
    doc = json.loads(gl_path.read_text(encoding="utf-8"))
    for e in doc["entries"]:
        e["hits"] = 0
    doc["entries"].append({
        "id": "g_custom_999",
        "patterns": ["تيست_بول"],
        "replacement": "TestPull",
        "kind": "spelling",
        "scope": "both",
        "status": "confirmed",
        "context_rules": [],
        "hits": 0,
        "created": "2026-12-28T12:55:00Z",
    })
    gl_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 1) محاكاة التحديث الكسول على النسخة القائمة
    assert g.maybe_reload(force=True) is True
    assert g.find("g_001")["hits"] == 3
    assert g.apply("تيست_بول", target="polished", count_hits=False)[0] == "TestPull"

    # 2) محاكاة Restart وتحميل نسخة جديدة
    g2 = Glossary(str(gl_path))
    assert g2.find("g_001")["hits"] == 3
    assert g2.apply("تيست_بول", target="polished", count_hits=False)[0] == "TestPull"


def test_migrates_existing_hits_from_glossary_json_then_survives_git_pull(tmp_path):
    gl_path = _copy_glossary(tmp_path, reset_hits=True)
    doc = json.loads(gl_path.read_text(encoding="utf-8"))
    for e in doc["entries"]:
        if e["id"] == "g_001":
            e["hits"] = 200
        elif e["id"] == "g_008":
            e["hits"] = 65
    gl_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    side_path = tmp_path / "state" / "glossary_hits.json"
    assert not side_path.exists()

    g = Glossary(str(gl_path))
    assert side_path.is_file()
    assert sum(e.get("hits", 0) for e in g.doc["entries"]) == 265

    # محاكاة git pull يصفر كل hits في glossary.json
    for e in doc["entries"]:
        e["hits"] = 0
    gl_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    g2 = Glossary(str(gl_path))
    assert g2.find("g_001")["hits"] == 200
    assert g2.find("g_008")["hits"] == 65
    assert sum(e.get("hits", 0) for e in g2.doc["entries"]) == 265


def test_corrupt_sidecar_does_not_crash_and_falls_back_to_glossary_json(tmp_path, caplog):
    gl_path = _copy_glossary(tmp_path, reset_hits=True)
    doc = json.loads(gl_path.read_text(encoding="utf-8"))
    for e in doc["entries"]:
        if e["id"] == "g_001":
            e["hits"] = 7
    gl_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    side_dir = tmp_path / "state"
    side_dir.mkdir(parents=True, exist_ok=True)
    (side_dir / "glossary_hits.json").write_text("{bad json", encoding="utf-8")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="alsami.glossary"):
        g = Glossary(str(gl_path))

    assert g.find("g_001")["hits"] == 7
    assert any("تعذر قراءة عدّادات القاموس" in r.message for r in caplog.records)
