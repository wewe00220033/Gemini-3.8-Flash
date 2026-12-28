# -*- coding: utf-8 -*-
"""
بوابة القاموس (T-242 / B-5): بتفحص glossary.json قبل أي نشر. على الجهاز بس، والبوت مابيستوردهاش.

    python tools/glossary_gate.py [glossary.json] [glossary_local.json]      خروج 0 = سليم، 1 = فيه مشكلة

الملف التاني اختياري: نسخة من state/glossary_local.json بتاع السيرفر، عشان كلمات البوت تتفحص مع نسخة Git قبل النشر.

- clash: نفس اللفظ في قاعدتين مؤكدتين.   - chain: الناتج نفسه قاعدة تانية بتغيّره (A->B->C، ومنها الدايرة A->B->A).
- unstable: تطبيق القاموس مرتين بيدّي غير مرة واحدة.   - shape: id مكرر، أو قاعدة من غير لفظ أو ناتج.
"""
import collections
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import glossary  # noqa: E402

# نفس اللفظ في قاعدتين عن قصد، والسياق بيفرّق بينهم
# Guest في الألعاب وGist في البرمجة؛ و«وانك» Rank جوه FUT و«رنك» برّاه (T-248)
ON_PURPOSE = {glossary.normalize(w) for w in ("جيست", "وانك")}
FRAMES = ("{}", "استخدم {} دلوقتي", "عن الـ {}، وبعدها")


def check(path: str, local: str = None) -> list:
    """[(النوع، id، الشرح)]. الملف الأصلي بيتقري بس: الشغل كله على نسخة مؤقتة."""
    tmp = tempfile.mkdtemp(prefix="gate_")
    try:
        copy = os.path.join(tmp, "glossary.json")
        shutil.copyfile(path, copy)
        if local:
            os.makedirs(os.path.join(tmp, "state"))
            shutil.copyfile(local, os.path.join(tmp, "state", "glossary_local.json"))
        g = glossary.Glossary(copy)
        rows, out = [e for e in g.entries(False) if e.get("status", "confirmed") == "confirmed"], []
        for i, c in collections.Counter(e.get("id") for e in g.entries(False)).items():
            if c > 1 or not i:
                out.append(("shape", i, f"id مكرر {c} مرة"))
        owner = collections.defaultdict(list)
        for e in rows:
            pats = [p for p in e.get("patterns") or [] if str(p).strip()]
            if not pats or not str(e.get("replacement") or "").strip():
                out.append(("shape", e.get("id"), "من غير لفظ أو ناتج"))
            for k in {glossary.normalize(p) for p in pats}:
                owner[k].append(e["id"])
        out += [("clash", "+".join(ids), k) for k, ids in owner.items() if len(ids) > 1 and k not in ON_PURPOSE]
        for e in rows:
            for target in ("raw", "polished"):
                rep = e["replacement"]
                got = g.apply(rep, target, False)[0]
                if got != rep:
                    out.append(("chain", e["id"], f"{target}: {rep} -> {got}"))
                for p in e["patterns"]:
                    for frame in FRAMES:
                        once = g.apply(frame.format(p), target, False)[0]
                        twice = g.apply(once, target, False)[0]
                        if once != twice:
                            out.append(("unstable", e["id"], f"{target}: {once} -> {twice}"))
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    bad = check(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "glossary.json"), *sys.argv[2:3])
    for kind, i, why in bad:
        print(f"❌ {kind} [{i}] {why}")
    print("✅ القاموس سليم" if not bad else f"{len(bad)} مشكلة")
    sys.exit(1 if bad else 0)
