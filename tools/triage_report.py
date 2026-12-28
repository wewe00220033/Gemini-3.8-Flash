# -*- coding: utf-8 -*-
"""
تقرير فرز مرشحات القاموس والاقتراحات (T-242 / B-3). على الجهاز بس، وقراية بس: مابيعدّلش ولا سطر في الأصل.

    python tools/triage_report.py <glossary_candidates.md> <suggestions.md> [--glossary glossary.json] [--out <فولدر>]

- كل سطر بياخد تصنيف واحد، ومجموع التصنيفات لازم يساوي سطور الملف. لو مش متساوي أو بصمة الأصل اتغيرت: خروج 1.
- «مصدر = هدف»: المرشح مكتوب حرفياً زي ناتج موجود في القاموس. المقارنة على النص الخام بعد NFC بس، من غير توحيد همزات.
- «مكرر»: نفس الكلام بعد توحيد الهمزات والعلامات. «متشابه»: 80% من الكلمات مشتركة مع سطر قبله، ومحتاج عين.
- --out بيكتب triage_report.md وtriage_rows.tsv (سطر لكل صف: التصنيف وأول سطر شبهه)، وممنوع يبقى فولدر الأصل.
"""
import argparse
import collections
import hashlib
import json
import os
import re
import sys
import time
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import deadline_alerts as da  # noqa: E402
import glossary  # noqa: E402

NAMES = {"new": "فريد وجديد", "repeat": "مكرر", "similar": "متشابه مع سطر قبله", "same": "مصدر = هدف", "known": "موجود في القاموس",
         "deadline": "موعد حرج مدفون", "closed": "حالته مش pending", "bad": "سطر مش مفهوم"}
_CAND = re.compile(r"^- ([0-9a-f]+) \| (\d{4}-\d\d-\d\d) \| (\w+) \| `(.*?)` \| (.*?)(?: <!-- key:.*?-->)?\s*$")
SIMILAR = 0.8


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def flat(s):
    return re.sub(r"[\W_]+", " ", glossary.normalize(s)).strip()


def body_lines(path):
    """كل السطور اللي فيها كلام، من غير عنوان الملف. (رقم السطر، النص)"""
    with open(path, encoding="utf-8") as f:
        return [(i, x.rstrip("\r\n")) for i, x in enumerate(f, 1) if x.strip() and not x.startswith("#")]


def triage_candidates(path, gl_path):
    with open(gl_path, encoding="utf-8") as f:
        entries = [e for e in json.load(f)["entries"] if e.get("status", "confirmed") == "confirmed"]
    nfc = lambda s: unicodedata.normalize("NFC", s)
    targets = {nfc(e["replacement"]): e["id"] for e in entries}
    known = {flat(p): e["id"] for e in entries for p in [*e["patterns"], e["replacement"]]}
    rows, seen = [], {}
    for no, line in body_lines(path):
        m = _CAND.match(line)
        if not m:
            rows.append((no, "bad", "", line))
            continue
        cid, _day, status, term = m[1], m[2], m[3], m[4]
        k = flat(term) or term
        if status != "pending":
            cls, ref = "closed", status
        elif k in seen:
            cls, ref = "repeat", seen[k]
        elif nfc(term) in targets:
            cls, ref = "same", targets[nfc(term)]
        elif k in known:
            cls, ref = "known", known[k]
        else:
            cls, ref = "new", ""
        seen.setdefault(k, cid)
        rows.append((no, cls, ref, f"{cid} | {term}"))
    return rows


def triage_suggestions(path, now):
    rows, seen, sets, index, due = [], {}, [], collections.defaultdict(list), []
    for no, line in body_lines(path):
        m = da._ROW.match(line)
        if not m:
            rows.append((no, "bad", "", line))
            continue
        sid, day, status, kind, text = m.groups()
        k, words = flat(text), frozenset(flat(text).split())
        hit = da.detect(text, da.voice_time(day, now)) if status == "pending" else None
        ref = ""
        if status != "pending":
            cls, ref = "closed", status
        elif k in seen:
            cls, ref = "repeat", seen[k]
        elif hit:
            cls = "deadline"
            state = "غامض، يتسأل عنه" if not hit["due"] else ("جاي" if hit["due"] > now else "عدّى")
            ref = state + (f" {time.strftime('%Y-%m-%d %H:%M', time.localtime(hit['due']))}" if hit["due"] else "")
            due.append((sid, day, ref, text))
        else:
            shared = collections.Counter(i for w in words for i in index[w])
            best = max(((n / (len(words) + len(sets[i][1]) - n), i) for i, n in shared.items()), default=(0, 0))
            cls, ref = ("similar", sets[best[1]][0]) if best[0] >= SIMILAR else ("new", "")
        seen.setdefault(k, sid)
        for w in words:
            index[w].append(len(sets))
        sets.append((sid, words))
        rows.append((no, cls, ref, f"{sid} | {kind} | {text}"))
    return rows, due


def report(cand, sugg, gl_path, now=None):
    """(النص، الصفوف، سليم؟)"""
    now = now or time.time()
    before = {p: sha(p) for p in (cand, sugg, gl_path)}
    c = triage_candidates(cand, gl_path)
    s, due = triage_suggestions(sugg, now)
    ok, out = True, ["# تقرير فرز القاموس والاقتراحات (قراية بس)", ""]
    for title, path, rows in (("مرشحات القاموس", cand, c), ("الاقتراحات", sugg, s)):
        total, n = len(body_lines(path)), collections.Counter(r[1] for r in rows)
        good = total == len(rows) == sum(n.values())
        ok &= good
        out += [f"## {title}: {total:,} سطر", "", "| التصنيف | العدد |", "|---|---|"]
        out += [f"| {NAMES[k]} | {n[k]:,} |" for k in NAMES if n[k]]
        out += [f"| **المجموع** | **{sum(n.values()):,}** {'✅ مطابق' if good else '❌ مش مطابق'} |", ""]
    kinds = collections.Counter(r[3].split(" | ")[1] for r in s if r[1] != "bad")
    out += ["أنواع الاقتراحات: " + " · ".join(f"{k} {v:,}" for k, v in kinds.most_common()), "", "## المواعيد الحرجة", ""]
    out += [f"- {sid} | {day} | {ref} | {text}" for sid, day, ref, text in due] or ["- مفيش"]
    same = all(sha(p) == h for p, h in before.items())
    ok &= same
    out += ["", "## بصمة الأصل", "", "✅ ماتغيرتش قبل وبعد" if same else "❌ اتغيرت أثناء الفحص"]
    out += [f"- {os.path.basename(p)}: {h}" for p, h in before.items()]
    return "\n".join(out) + "\n", {"candidate": c, "suggestion": s}, ok


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("candidates")
    ap.add_argument("suggestions")
    ap.add_argument("--glossary", default=os.path.join(ROOT, "glossary.json"))
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.out and os.path.realpath(a.out) in {os.path.dirname(os.path.realpath(p)) for p in (a.candidates, a.suggestions)}:
        ap.error("--out لازم يبقى فولدر غير فولدر الأصل")
    text, rows, ok = report(a.candidates, a.suggestions, a.glossary)
    print(text)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "triage_report.md"), "w", encoding="utf-8") as f:
            f.write(text)
        with open(os.path.join(a.out, "triage_rows.tsv"), "w", encoding="utf-8-sig") as f:
            f.write("الملف\tالسطر\tالتصنيف\tالمرجع\tالنص\n")
            for name, rs in rows.items():
                f.writelines("\t".join([name, str(no), NAMES[cls], ref, txt.replace("\t", " ")]) + "\n" for no, cls, ref, txt in rs)
    return 0 if ok else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
