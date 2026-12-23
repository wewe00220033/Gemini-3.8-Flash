# -*- coding: utf-8 -*-
"""T-90: التالتة تستنى دورها بدل ما تروح لبديل، ومفيش قص ساكت، وجرد البنود مابيسقطش حاجة."""
import json
import re
import sys
import threading
import time

import pytest

import assistant
import checklist
import delivery
import engines
import guards
import tg_format
from test_tasks_inbox import brief, inbox  # noqa: F401

VOICE = ("عايزك تراجع شاشة الدفع عشان الزرار مابيظهرش على الموبايل. وبعدها ضيف خانة للعنوان في صفحة التسجيل. "
         "والفاتورة لازم تطلع بالجنيه المصري مش بالدولار. وليه التقرير الشهري بياخد نص ساعة لحد ما يفتح؟ "
         "وماتلمسش جدول العملاء القدام خالص. وآخر حاجة جهزلي نسخة احتياطية من قاعدة البيانات قبل ما تبدأ.")
ITEMS = ("- راجع شاشة الدفع: الزرار مابيظهرش على الموبايل\n- ضيف خانة للعنوان في صفحة التسجيل\n- الفاتورة تطلع بالجنيه المصري مش بالدولار\n"
         "- ليه التقرير الشهري بياخد نص ساعة لحد ما يفتح؟\n- ماتلمسش جدول العملاء القدام\n- جهز نسخة احتياطية من قاعدة البيانات قبل ما تبدأ")


@pytest.fixture
def cfg(monkeypatch):
    from config import Config
    for m in (assistant, checklist, engines, delivery):           # ملفات اختبار تانية بتعيد تحميل config
        monkeypatch.setattr(m, "Config", Config)
    monkeypatch.setitem(sys.modules, "engines", engines)
    monkeypatch.setattr(Config, "MESSAGE_CHECKLIST", "on")
    monkeypatch.setattr(Config, "PIXVERSE_POLISH_CMD", "pv")
    monkeypatch.setattr(Config, "LOCAL_POLISH_CMD", "sh")
    monkeypatch.setattr(assistant, "BRIEF_RETRY_GAP", 0)
    return Config


# ---------- التحويل للبديل ----------
class _Proc:
    def __init__(self, out="", err="", rc=0, took=0.0, log=None, name=""):
        self.out, self.err, self.returncode, self.took, self.log, self.name, self.pid = out, err, rc, took, log, name, 0

    def communicate(self, input=None, timeout=None):
        if self.log is not None:
            self.log.append((self.name, timeout))
        time.sleep(self.took)
        return self.out, self.err


def _chain(monkeypatch, procs, log):
    """السلسلة الحقيقية بطابورها الحقيقي، والبرنامج الخارجي بس هو المقلّد."""
    it = iter(procs)

    def popen(cmd, **kw):
        p = next(it)
        p.log, p.name = log, "pixverse" if "pv" in str(cmd) else "shelby"
        return p
    monkeypatch.setattr(engines.subprocess, "Popen", popen)
    return assistant._call_agent_brief_chain("s", "u")


def test_it_waits_for_its_turn_past_the_general_limit(cfg, monkeypatch):
    """لوج 23 ديسمبر: السبك مسك الطابور أطول من المهلة العامة. هنا نفس الحكاية بثواني صغيرة."""
    monkeypatch.setattr(cfg, "LOCAL_LOCK_WAIT_SEC", 0.2)
    lock, log = engines.get_queue_lock("pixverse"), []
    assert lock.acquire(timeout=1)
    threading.Timer(1.0, lock.release).start()
    res = _chain(monkeypatch, [_Proc(out="رسالة جاهزة كاملة من الموديل")], log)
    assert res["provider"] == "pixverse" and res["skipped"] == [] and [n for n, _ in log] == ["pixverse"]


def test_wait_covers_the_longest_stage_and_the_deadline_holds(cfg, monkeypatch):
    assert cfg.AGENT_BRIEF_LOCK_WAIT_SEC > 180 and cfg.LOCAL_LOCK_WAIT_SEC == 45
    seen = []

    def complete(self, name, prov, s, u, **opts):
        seen.append((name, prov, opts))
        return engines.EngineResult("ok", text="رسالة جاهزة كاملة", provider=name, model="m")
    monkeypatch.setattr(engines.LocalCliDriver, "complete", complete)
    t0 = time.monotonic()
    assistant._call_agent_brief_chain("s", "u")
    _, prov, opts = seen[0]
    assert prov["lock_wait_s"] == 200 and 355 < opts["deadline_at"] - t0 < 361       # 60ث محجوزة للبدايل من الـ420


def test_time_spent_waiting_shortens_the_model_time(cfg, monkeypatch):
    log = []
    monkeypatch.setattr(engines.subprocess, "Popen", lambda *a, **k: _Proc(out="رد كامل من الموديل", log=log))
    prov = {"command": "pv", "timeout_s": 180, "input_format": "stdin_delimited", "queue": "t90"}
    engines.LocalCliDriver().complete("pixverse", prov, "s", "u", deadline_at=time.monotonic() + 20)
    engines.LocalCliDriver().complete("pixverse", prov, "s", "u")
    assert 18 < log[0][1] <= 20 and log[1][1] == 180


@pytest.mark.parametrize("err, calls, provider", [
    ("فشل شات PixVerse بعد 4 محاولة: err=5000", ["pixverse", "pixverse"], "pixverse"),
    ("فشل شات PixVerse بعد 0 محاولة: no eligible account", ["pixverse", "shelby"], "shelby"),
])
def test_one_more_try_before_the_fallback(cfg, monkeypatch, err, calls, provider):
    log = []
    res = _chain(monkeypatch, [_Proc(err=err, rc=1), _Proc(out="رسالة جاهزة كاملة من الموديل")], log)
    assert [n for n, _ in log] == calls and res["provider"] == provider


def test_final_message_goes_before_the_brief(cfg):
    import text_assist
    q, order = text_assist._ShelbyQueueCoordinator(), []
    q.acquire()

    def wait(name, priority):
        q.acquire(timeout=5, priority=priority)
        order.append(name)
        q.release()
    ths = []
    for name, p in (("فهرسة", False), ("تالتة", 0.5), ("تالتة2", 0.5), ("سبك", True)):
        ths.append(threading.Thread(target=wait, args=(name, p)))
        ths[-1].start()
        time.sleep(0.05)
    q.release()
    for t in ths:
        t.join(5)
    assert order == ["سبك", "تالتة", "تالتة2", "فهرسة"]


# ---------- القص ----------
def test_long_brief_arrives_whole(cfg, brief):  # noqa: F811
    lines = [f"السطر رقم {i} من رسالة طويلة فيها تفاصيل كتير لازم توصل كلها" for i in range(150)]
    sent = brief("راجع الشغل كله", "\n".join(lines))
    parts = [html_text(m) for m in sent if "السطر رقم" in m]
    third = parts[-3:]
    assert len("\n".join(lines)) > 8000 and all(tg_format.utf16_len(m) <= 4000 for m in sent)
    assert [int(x) for x in re.findall(r"السطر رقم (\d+)", "\n".join(third))] == list(range(150))


def test_a_cut_is_never_silent(cfg, brief, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cfg, "AGENT_BRIEF_MAX_CHARS", 500)
    sent = brief("راجع الشغل كله", "كلمة " * 400)
    assert "الباقي اتقص" in html_text(sent[-1])


def html_text(m):
    import html
    return html.unescape(re.sub(r"</?(?:pre|b|i|code|blockquote)[^>]*>", "", m))


# ---------- الجرد ----------
def test_items_come_numbered_with_one_hidden_code(cfg):
    calls = []
    items = checklist.extract(VOICE, lambda system, text: (calls.append(system), (ITEMS, None))[1])
    assert len(items) == 6 and len(calls) == 1                            # مفيش ناقص = نداء واحد بس
    block = checklist.render(items)
    assert [int(n) for n in re.findall(r"^(\d+)\. ", block, re.M)] == [1, 2, 3, 4, 5, 6]
    assert len(re.findall(r"\[كود: [A-Z0-9]{4}\]", block)) == 1 and "الـ6 بند" in block and "قبل ما تنهي ردك" in block
    assert len({re.search(r"^(\d+)\..*كود", checklist.render(items), re.M).group(1) for _ in range(60)}) >= 4


def test_what_the_model_drops_comes_back_in_his_words(cfg):
    short = "\n".join(x for x in ITEMS.splitlines() if "التقرير" not in x and "العملاء" not in x)
    said = []

    def lazy(system, text):                                               # المراجعة كمان قالت «كامل» غلط
        said.append(text)
        return (short if len(said) == 1 else "كامل"), None
    items = checklist.extract(VOICE, lazy)
    assert len(items) == 6 and any("التقرير الشهري" in x and "بالنص" in x for x in items) and any("العملاء" in x for x in items)
    assert "التقرير الشهري" in said[1].split("جمل شكلها وقعت:")[1] and "شاشة الدفع" not in said[1].split("جمل شكلها وقعت:")[1]


def test_review_adds_what_matters_and_leaves_the_chatter(cfg):
    raw = VOICE + " وأنا امبارح كنت قاعد مع الجيران في البلكونة بنشرب شاي بالنعناع. والسيرفر القديم اتقفل من أسبوع وبقى شغال على الجديد."
    answers = [(ITEMS, None), ("- السيرفر القديم اتقفل من أسبوع والشغل على الجديد", None)]
    items = checklist.extract(raw, lambda system, text: answers.pop(0))
    assert len(items) == 7 and "السيرفر القديم" in items[-1] and not any("نعناع" in x for x in items)


@pytest.mark.parametrize("answer", [(None, "503"), ("", None), ("مش قادر أساعدك في هذا الطلب", None), RuntimeError("x")])
def test_no_model_still_lists_every_sentence(cfg, answer):
    def ask(system, text):
        if isinstance(answer, Exception):
            raise answer
        return answer
    items = checklist.extract(VOICE, ask)
    assert not checklist.missing(VOICE, items) and len(items) >= 6


def test_long_speech_without_stops_is_not_cut(cfg):
    raw = " ".join(f"كلمة{i} مهمة" for i in range(400))
    items = checklist.extract(raw, lambda *a: (None, "x"))
    assert " ".join(items) == raw and max(map(len, items)) <= checklist.ITEM_CAP


def test_paths_stay_out_of_the_list(cfg):
    block = checklist.render(["افتح C:\\Users\\Someone\\Desktop\\notes.txt", "تاني", "تالت"], code="ACEF", at=1)
    assert "Users" not in block and "notes.txt" in block and "2. تاني [كود: ACEF]" in block


def test_slow_model_never_holds_the_message(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "MESSAGE_CHECKLIST_TIMEOUT", -4.7)           # السقف = 0.3ث
    c = checklist.Checklist(VOICE, lambda *a: (time.sleep(3), (ITEMS, None))[1])
    t0 = time.monotonic()
    first = c.block()
    assert time.monotonic() - t0 < 1.5 and "شاشة الدفع" in first
    time.sleep(3.2)
    assert c.block() == first                                             # اللي اتبعت في التانية هو اللي بيتبعت في التالتة


def test_slow_review_sends_the_first_full_list(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "MESSAGE_CHECKLIST_TIMEOUT", -4.5)
    short, n = "\n".join(ITEMS.splitlines()[:3]), []

    def ask(system, text):
        n.append(1)
        time.sleep(0 if len(n) == 1 else 3)
        return short, None
    block = checklist.Checklist(VOICE, ask).block()
    assert len(n) == 2 and "ضيف خانة" in block and "التقرير الشهري" in block and "العملاء" in block


def test_short_voice_and_off_have_no_list(cfg, monkeypatch):
    assert checklist.start("كلمة قصيرة وخلاص") is None
    monkeypatch.setattr(cfg, "MESSAGE_CHECKLIST", "off")
    assert checklist.start(VOICE) is None and checklist.render(["1", "2"]) == ""


# ---------- المسار الحي كله ----------
def _live(brief, monkeypatch, tmp_path, cfg, voice, answer, items=ITEMS):  # noqa: F811
    import pipeline_config
    import pipeline_runner
    from pipeline_runner import CallResult, StageResult
    doc = {"version": 1, "providers": {"f": {"type": "gemini", "model": "m"}}, "display": {"max_chunks_per_output": 0},
           "stages": [{"name": "final", "enabled": True, "prompt": "synthesis", "calls": [{"id": "c", "provider": "f", "label": "سبك"}]}]}
    path = tmp_path / "pipeline.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cfg, "PIPELINE_FILE", str(path))
    monkeypatch.setattr(cfg, "AGENT_BRIEF_PARALLEL_FROM_RAW", True)
    monkeypatch.setattr(delivery.settings, "delivery_mode", lambda: "dual")
    monkeypatch.setattr(delivery.settings, "compare_mode", lambda: "synthesizer")
    monkeypatch.setattr(checklist, "_ask_model", lambda *a: (items, None))
    golden = "النص المنظم للفويس:\n" + "\n".join(f"- {s.strip()}" for s in reversed(voice.split(".")) if s.strip())
    monkeypatch.setattr(pipeline_runner, "run_stage", lambda **k: StageResult(
        k["stage_name"], "ok", [CallResult("c", "f", "m", "ok", golden, elapsed_s=0.1)], final_output=golden))
    pipeline_config.reset_cache()
    before = set(threading.enumerate())
    try:
        sent = brief(voice, answer)
        for th in set(threading.enumerate()) - before:
            th.join(timeout=20)
    finally:
        pipeline_config.reset_cache()
    return sent


def _messages(sent):
    """آخر الرسالة التانية وآخر الرسالة التالتة، كل واحدة بأجزائها."""
    third = next(i for i, m in enumerate(sent) if "تجهيز للوكيل" in m)
    second = max(i for i, m in enumerate(sent[:third]) if "النسخة الذهبية" in m)
    return "".join(map(html_text, sent[second:third])), "".join(map(html_text, sent[third:]))


def test_same_list_ends_both_messages(brief, cfg, monkeypatch, tmp_path):  # noqa: F811
    second, third = _messages(_live(brief, monkeypatch, tmp_path, cfg, VOICE, "الرسالة المتظبطة للوكيل"))
    pick = r"📋 الجرد: .*?هو الأصل\."
    a, b = re.search(pick, second, re.S), re.search(pick, third, re.S)
    assert a and b and a.group(0) == b.group(0) and "الرسالة المتظبطة للوكيل" in third
    assert second.index("النص المنظم") < a.start()


def test_long_list_is_split_between_items(brief, cfg, monkeypatch, tmp_path):  # noqa: F811
    voice = " ".join(f"وعايزك تراجع الشاشة رقم {i} وتظبط الزرار اللي فيها ولونه وحجمه على الموبايل." for i in range(1, 101))
    items = "\n".join(f"- راجع الشاشة رقم {i} وظبط الزرار اللي فيها ولونه وحجمه على الموبايل" for i in range(1, 101))
    sent = _live(brief, monkeypatch, tmp_path, cfg, voice, "رسالة طويلة للوكيل. " * 200, items)
    third = next(i for i, m in enumerate(sent) if "تجهيز للوكيل" in m)
    second = max(i for i, m in enumerate(sent[:third]) if "النسخة الذهبية" in m)
    assert all(tg_format.utf16_len(m) <= 4000 for m in sent[second:])     # الأولى (الخام) بيقسمها المرسل الحقيقي
    for parts in (sent[second:third], sent[third:]):
        got = [x for m in parts for x in html_text(m).splitlines() if re.match(r"\d+\. راجع الشاشة", x)]
        assert len(parts) >= 3 and [int(x.split(".")[0]) for x in got] == list(range(1, 101))
        assert all("على الموبايل" in x for x in got)


def test_split_happens_where_the_list_starts(cfg):
    block = checklist.render([f"بند فيه كلام كتير شوية رقم {i} " * 3 for i in range(25)])
    body = assistant._agent_brief_html("كلام الرسالة نفسها. " * 90 + "\n\n" + block, "تذييل")
    parts = tg_format.html_chunks(body, 3950, checklist.HEAD)
    assert len(parts) == 2 and parts[1].startswith("<pre>" + checklist.HEAD) and html_text(parts[1]).startswith(block)
    assert html_text("".join(parts)) == html_text(body) and all(p.count("<pre>") == p.count("</pre>") == 1 for p in parts)
    assert tg_format.html_chunks(body, 3950) == tg_format.html_chunks(body, 3950, "") and tg_format.html_chunks("قصير", 3950, "ص") == ["قصير"]


def test_the_list_never_enters_memory_or_archive(brief, cfg, monkeypatch, tmp_path):  # noqa: F811
    import archive
    kept = []
    real = archive.append
    monkeypatch.setattr(archive, "append", lambda *a, **k: (kept.append(str(a) + str(k)), real(*a, **k))[1])
    _live(brief, monkeypatch, tmp_path, cfg, VOICE, "الرسالة")
    assert not any("الجرد:" in p.read_text(encoding="utf-8", errors="ignore") for p in tmp_path.rglob("*") if p.is_file() and p.stat().st_size < 10 ** 6)
    assert not any("الجرد:" in k for k in kept) and not any("الجرد:" in u for _, u in brief.calls)


def test_off_is_the_same_as_before(brief, cfg, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(cfg, "MESSAGE_CHECKLIST", "off")
    monkeypatch.setattr(checklist, "extract", lambda *a: pytest.fail("السويتش مقفول"))
    sent = _live(brief, monkeypatch, tmp_path, cfg, VOICE, "الرسالة المتظبطة")
    assert not any("الجرد" in m or "كود:" in m for m in sent) and any("الرسالة المتظبطة" in m for m in sent)
    assert guards.strip_paths("x") == "x"
