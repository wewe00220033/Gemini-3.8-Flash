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


def test_a_brief_over_the_old_cap_arrives_whole(cfg, brief):  # noqa: F811
    """T-98: أكتر من 12,000 حرف (السقف القديم) بتوصل كلها رسايل نظيفة: كل سطر مرة واحدة، ومفيش سطر اتكسر بين رسالتين."""
    lines = [f"السطر رقم {i} من رسالة طويلة جداً فيها تفاصيل كتير لازم توصل كلها للوكيل" for i in range(300)]
    sent = brief(VOICE, "\n".join(lines))
    third = sent[next(i for i, m in enumerate(sent) if "تجهيز للوكيل" in m):]
    text = "\n".join(html_text(m) for m in third)
    assert len("\n".join(lines)) > 20000 and "الباقي اتقص" not in text and len(third) >= 6
    assert all(tg_format.utf16_len(m) <= 4000 and m.count("<pre>") == m.count("</pre>") == 1 for m in third)
    assert [x for x in text.splitlines() if "السطر رقم" in x] == lines


def test_the_safety_cap_stops_a_loop_and_grows_with_the_voice(cfg, monkeypatch):
    """لوب من الموديل بيقف عند السقف، والفويس اللي كلامه أطول من السقف مابيتقصش."""
    build = lambda raw, answer: assistant.build_agent_brief(raw, generate_fn=lambda *a, **k: (answer, None), record_review=False)["copy_text"]  # noqa: E731
    assert cfg.AGENT_BRIEF_MAX_CHARS == 40000
    looped = build("راجع الشغل كله", "نفس الجملة تاني وتالت. " * 5000)
    assert len(looped) <= 40100 and looped.endswith("كمّل من الخام]")
    monkeypatch.setattr(cfg, "AGENT_BRIEF_MAX_CHARS", 500)
    voice = "راجع الشغل كله واحدة واحدة. " * 100
    assert "اتقص" not in build(voice, voice) and len(build(voice, voice)) > 2500


def html_text(m):
    import html
    return html.unescape(re.sub(r"</?(?:pre|b|i|code|blockquote)[^>]*>", "", m))


# ---------- الجرد ----------
def test_items_come_numbered_with_one_hidden_code(cfg):
    calls = []
    items = checklist.extract(VOICE, lambda system, text: (calls.append(system), (ITEMS, None))[1])
    assert len(items) == 6 and calls == [checklist.SYSTEM_ITEMS, checklist.SYSTEM_TIDY]                            # مفيش ناقص = مفيش مراجعة
    block = checklist.render(items)
    assert [int(n) for n in re.findall(r"^(\d+)\. ", block, re.M)] == [1, 2, 3, 4, 5, 6]
    assert len(re.findall(r"\[كود: [A-Z0-9]{4}\]", block)) == 1 and "الـ6 بند" in block and "رتّب ردك كده" in block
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
    assert checklist.start(VOICE) is None and checklist.render(["بند لوحده"]) == ""


# ---------- T-94: السؤال الواحد بند واحد، والأسماء والأرقام مابتقعش ----------
ASKING = ("طيب في نقطة كمان مهمة. نظام Orion كان نازل قبل كده على السيرفر القديم، ماشي؟ وفي طريقة تانية نزلت، لو بحثت على موقع GitHub هتلاقي شرحها. "
          "المهم عايز أعرف بقى هل كان نفس التقرير يتعمل عليه برضه ونشغل Script... Script عليه فقط؟ ولا كان لازم... ولا كان برضه هيضطر يتعمل على الشبكة كلها؟ "
          "أنا مش عايز على الشبكة كلها، أنا عايز على الـ Script-ات زي ما إنت عملت كده. حلو جداً.")
INFO = "- نظام Orion كان نازل على السيرفر القديم، وفي طريقة تانية شرحها على GitHub"


@pytest.mark.parametrize("answer", [
    INFO + "\n- هل كان نفس التقرير يتعمل عليه ونشغل Script عليه فقط؟\n+ ولا كان هيضطر يتعمل على الشبكة كلها؟\n+ أنا مش عايز على الشبكة كلها، عايز على الـ Script-ات",
    INFO + "\n- هل كان نفس التقرير يتعمل عليه ونشغل Script عليه فقط؟\n+ ولا كان هيضطر يتعمل على الشبكة كلها؟\n- أنا مش عايز على الشبكة كلها، أنا عايز على الـ Script-ات",
    INFO + "\n- هل التقرير ده كان ممكن يشتغل على Script لوحده، ولا لازم يتطبق على الشبكة بالكامل؟ أنا عايزه على الـ Scripts بس",       # الموديل لمّها وأعاد الصياغة
])
def test_a_question_keeps_its_choices_and_never_bounces_back(cfg, answer):
    calls = []
    items = checklist.extract(ASKING, lambda system, text: (calls.append(1), (answer if len(calls) == 1 else "كامل", None))[1])
    assert len(items) == 2 and len(calls) == (2 if "بالكامل" in answer else 1) and "الشبكة" in items[1] and "Script" in items[1] and not any("بالنص" in x for x in items)


@pytest.mark.parametrize("review", [("", "timeout"), None, ("كامل", None)])
def test_a_request_with_no_trace_is_never_lost(cfg, review):
    """شبكة الأمان زي ما هي: المراجعة وقعت أو قالت «كامل» غلط، والطلب اللي مالوش أي أثر بينزل بكلامه."""
    said = []
    items = checklist.extract(VOICE, lambda *a: (said.append(1), (ITEMS.replace(ITEMS.splitlines()[3] + "\n", ""), None) if len(said) == 1 else review)[1])
    assert len(said) == 3 and sum("(من كلامي بالنص)" in x for x in items) == 1


def test_a_new_request_after_a_question_stays_alone(cfg):
    lines = ["- ليه التقرير الشهري بيتأخر؟", "- راجع زرار التقرير الشهري في شاشة الموبايل", "- ماتلمسش جدول العملاء", "- هو التقرير بيروح للمدير؟", "- عايزك تراجع التقرير", "- ليه الزرار مخفي؟", "- راجع الزرار"]
    assert checklist._join_choice(checklist._read_items(("\n".join(lines), None))) == [x[2:] for x in lines]
    long = "- " + "كلمة " * 70 + "؟\n+ " + "تكملة " * 30
    assert len(checklist._read_items((long, None))) == 2                    # التكملة ماتعدّيش طول البند


def test_a_dropped_name_or_number_goes_back_once_and_lands_in_its_item(cfg):
    raw = VOICE + " وخلي المهلة 3.5 ثانية وشغل الاختبارات على Playwright."
    said, first = [], ITEMS + "\n- ظبط المهلة وشغل الاختبارات"

    def ask(system, text):
        said.append(text)
        if system == checklist.SYSTEM_TIDY:
            return "سليم", None
        return (first if len(said) == 1 else "- [7] ظبط المهلة على 3.5 ثانية وشغل الاختبارات على Playwright\n- [2] ضيف خانة"), None
    items = checklist.extract(raw, ask)
    assert len(said) == 3 and "Playwright" in said[1].split("مش ظاهرة في الجرد:")[1] and "3.5" in said[1].split("مش ظاهرة في الجرد:")[1]
    assert len(items) == 7 and "3.5" in items[6] and "Playwright" in items[6]
    assert items[1] == "ضيف خانة للعنوان في صفحة التسجيل"                    # تكميل بيقصّ البند القديم مابيتقبلش


def test_a_very_long_voice_is_listed_in_parts_and_a_failed_part_is_not_lost(cfg):
    raw = " ".join(f"وعايزك تراجع الشاشة رقم {i} وتظبط الزرار بتاع{'ابتثجحخدذرزسشصضطظعغفقكلمنهوي'[i % 28] * 3}{i} اللي فيها ولونه وحجمه على الموبايل." for i in range(1, 121))
    parts = checklist._parts(raw)
    assert len(parts) == 3 and " ".join("\n".join(parts).split()) == raw and max(len(x.split()) for x in parts) < 800 and checklist._parts(VOICE) == [VOICE]
    asked = []

    def ask(system, text):
        nums = [int(x) for x in re.findall(r"الشاشة رقم (\d+)", text)]
        asked.append(nums)
        return ("" if 60 in nums and len(nums) < 100 else "\n".join(f"- راجع الشاشة رقم {i} وظبط زرارها على الموبايل" for i in nums) if len(nums) < 100 else "كامل"), None
    items = checklist.extract(raw, ask)
    assert len(asked) in (3, 4) and all(any(re.search(rf"رقم {i}(?!\d)", x) for x in items) for i in range(1, 121))


def test_a_completed_item_longer_than_one_item_keeps_the_question_whole(cfg):
    old = "هو التنبيه هيروح للمدير بس؟ ولا هيوصل للشركة كلها؟ أنا مش عايزه للشركة كلها، عايزه للمدير."
    extra = "التنبيهات بقت بتوصل متأخر من بعد التحديث الأخير على السيرفر. " + "وموقعهم كاتب طريقة جديدة ليها بالصور والخطوات والأمثلة. " * 5
    done, new = checklist._apply_review([old, "ضيف خانة"], (f"- [1] {extra} {old}\n- بند جديد", None))
    assert done[0] == old and done[-1] == "ضيف خانة" and new == ["بند جديد"] and len(done) == 3 and "متأخر" in done[1] and "بالصور" in done[1] and "المدير" not in done[1]


def test_a_completion_without_the_item_itself_loses_nothing(cfg):
    """المراجعة ساعات بتكتب الناقص لوحده وقبله رقم البند: القديم بيفضل والناقص بينزل بعده، و«ماشي؟» مابتتكتبش."""
    done, new = checklist._apply_review(["في طرق تانية نزلت من غير محاكاة"], ("- [1] نظام Orion كان نازل قبل كده على السيرفر، ماشي؟", None))
    assert done == ["في طرق تانية نزلت من غير محاكاة", "نظام Orion كان نازل قبل كده على السيرفر"] and new == []
    old = "عايز أعرف قبل ما يشيلوا النظام، هل كان نفس التقرير يتعمل عليه؟ ولا على الشبكة كلها؟"
    done, _ = checklist._apply_review([old], ("- [1] في طريقة تانية نزلت شرحها على GitHub، وعايز أعرف قبل ما يشيلوا النظام، هل كان نفس التقرير يتعمل عليه؟", None))
    assert done == [old, "في طريقة تانية نزلت شرحها على GitHub"]               # السؤال مابيتكررش في بند تاني
    assert checklist._clean("- هو كده تمام؟") == "هو كده تمام؟"


@pytest.mark.parametrize("raw, item", [
    ("شغل الـ Scripts على GitHub", "شغّل الـ Script-ات على Github"), ("المهلة ٣.٥ ثانية", "المهلة 3.5 ثانية"), ("التقييم 9/10", "التقييم 9/10"), ("استنى 3 ساعات", "استنى تلات ساعات"),
    ("المبلغ 1,000 جنيه", "المبلغ 1000 جنيه"), ("على OpenCode Desktop", "على Opencode desktop"), ("يوم 23.", "يوم 23"), ("🗣️1: راجع الشاشة\n🗣️2: تمام", "راجع الشاشة"),
])
def test_the_same_name_in_another_shape_is_no_alarm(cfg, raw, item):
    assert checklist.unseen(raw, [item]) == []


def test_a_really_missing_name_or_number_is_seen(cfg):
    assert checklist.unseen("شغل VPN على 25 جهاز بنسبة 3.5 على Render", ["شغل الجهاز على 35 بنسبة 5"]) == ["VPN", "25", "3.5", "Render"]


def test_an_item_that_was_never_said_is_dropped(cfg):
    items = checklist.extract(VOICE, lambda *a: (ITEMS + "\n- السفينة وصلت المينا امبارح بالليل", None))
    assert len(items) == 6 and not any("السفينة" in x for x in items)


@pytest.mark.parametrize("n, places", [(2, {2}), (3, {2}), (4, {2, 3}), (6, {2, 3, 4, 5})])
def test_the_code_hides_in_the_middle(cfg, n, places):
    items = [f"بند {i}" for i in range(n)]
    assert {int(re.search(r"^(\d+)\..*كود", checklist.render(items), re.M).group(1)) for _ in range(120)} == places


def test_the_closing_note_has_a_state_for_questions(cfg):
    assert "اتجاوب عليه" in checklist.render(["1", "2", "3"]) and checklist.TEMPLATE.count("، أو ") == 4


def test_the_reply_order_is_asked_for_and_never_looks_like_an_item(cfg):
    """العناوين والأسئلة من غير أرقام: رقم في أول السطر بيتحسب رد على بند عند حارس OpenCode (T-180)."""
    t = checklist.render(["بند", "بند", "بند"]).split("\n\n")[1]
    order = ["🫒 الزتونة", "🔢 البنود", "👈 إنت تعمل إيه دلوقتي؟", "💡 اقتراحات", "❓ أسئلة محتاجة قرارك", "🔍 المراجعة الذاتية"]
    assert [t.index(x) for x in order] == sorted(t.index(x) for x in order)
    assert not re.search(r"^\W*\d", t, re.M) and "الجرد:" not in t and "[كود:" not in t
    assert "(موصى به)" in t and "مفيش حاجة مطلوبة منك دلوقتي" in t and t.count("{") == 0


# ---------- T-94: مهلة الرسالة التانية لوحدها ----------
@pytest.mark.parametrize("mode, provider", [("normal", "shelby"), ("long", "pixverse")])
def test_the_final_wait_is_its_own_switch(cfg, monkeypatch, mode, provider):
    """الطابور ممسوك ثانية: بالمهلة العامة بيروح للبديل، وبالإعداد الجديد بيستنى دوره. والبديل مهلته زي ما هي."""
    import pipeline_runner
    monkeypatch.setattr(cfg, "FINAL_LOCK_WAIT_SEC", 5.0)
    calls = [{"provider": "pixverse", "priority": True}, {"provider": "shelby", "only_if_previous_failed": True}]
    if mode == "long":
        calls = delivery._final_queue_calls(calls)
    waits = []
    real = engines._effective_lock_wait
    monkeypatch.setattr(engines, "_effective_lock_wait", lambda p, t, o: (waits.append(p.get("lock_wait_s")), real(p, t, o))[1])
    monkeypatch.setattr(engines.subprocess, "Popen", lambda cmd, **kw: _Proc(out="رد كامل من الموديل"))
    base = {"type": "local_cli", "input_format": "stdin_delimited", "timeout_s": 20, "lock_wait_s": 0.2}
    lock = engines.get_queue_lock("pixverse")
    assert lock.acquire(timeout=1)
    threading.Timer(1.0, lock.release).start()
    res = pipeline_runner.run_stage(stage_name="final", stage_config={"name": "final", "calls": calls}, inputs={"raw": "x"}, deadline_s=30, system_prompt="s", user_prompt="u",
                                    providers={"pixverse": dict(base, command="pv", queue="pixverse"), "shelby": dict(base, command="sh", queue="gpu94")})
    time.sleep(1.1 if mode == "normal" else 0)
    assert [c.provider for c in res.calls if c.status == "ok"] == [provider] and waits[0] == (5.0 if mode == "long" else 0.2) and set(waits[1:]) <= {0.2}


@pytest.mark.parametrize("extra, second", [({"lock_wait_s": 180.0}, 45), ({}, 45)])
def test_the_long_wait_happens_once(monkeypatch, extra, second):
    """المحرك وقع بالمهلة بعد ما استنى دوره: الإعادة بالانتظار العادي، عشان يفضل وقت للبديل."""
    import pipeline_runner
    waits = []
    monkeypatch.setattr(engines, "complete", lambda name, p, *a, **k: (waits.append(p.get("lock_wait_s")), engines.EngineResult("retry_same", error="تجاوز مهلة المحرك المحلي"))[1])
    pipeline_runner.run_stage(stage_name="final", stage_config={"name": "final", "calls": [dict(provider="pixverse", **extra)]}, inputs={"raw": "x"}, deadline_s=30,
                              system_prompt="s", user_prompt="u", default_retry_s=0.01, providers={"pixverse": {"type": "local_cli", "command": "pv", "lock_wait_s": 45}})
    assert waits == [extra.get("lock_wait_s", 45), second]


def test_the_final_wait_is_closed_by_default(cfg):
    import panel
    assert cfg.FINAL_QUEUE_WAIT == "normal" and cfg.FINAL_LOCK_WAIT_SEC == 180 and cfg.LOCAL_LOCK_WAIT_SEC == 45
    assert delivery._final_queue_calls([{"provider": "p"}]) == [{"provider": "p", "lock_wait_s": 180.0}]
    assert panel.SET_CONFIG_ATTR["final_queue_wait"] == "FINAL_QUEUE_WAIT" and panel.SET_WHITELIST["final_queue_wait"][1] == ("normal", "long")


# ---------- المسار الحي كله ----------
def _live(brief, monkeypatch, tmp_path, cfg, voice, answer, items=ITEMS, calls=({"id": "c", "provider": "f", "label": "سبك"},), limits=None):  # noqa: F811
    import pipeline_config
    import pipeline_runner
    from pipeline_runner import CallResult, StageResult
    doc = {"version": 1, "providers": {"f": {"type": "gemini", "model": "m"}}, "display": {"max_chunks_per_output": 0},
           "stages": [{"name": "final", "enabled": True, "prompt": "synthesis", "calls": list(calls)}]}
    path = tmp_path / "pipeline.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cfg, "PIPELINE_FILE", str(path))
    monkeypatch.setattr(cfg, "AGENT_BRIEF_PARALLEL_FROM_RAW", True)
    monkeypatch.setattr(delivery.settings, "delivery_mode", lambda: "dual")
    monkeypatch.setattr(delivery.settings, "compare_mode", lambda: "synthesizer")
    monkeypatch.setattr(checklist, "_ask_model", lambda *a: (items, None))
    golden = "النص المنظم للفويس:\n" + "\n".join(f"- {s.strip()}" for s in reversed(voice.split(".")) if s.strip())
    monkeypatch.setattr(pipeline_runner, "run_stage", lambda **k: (limits.append(k["deadline_s"]) if limits is not None else None) or StageResult(
        k["stage_name"], "ok", [CallResult("c", "f", "m", "ok", golden, elapsed_s=0.1)], final_output=golden))
    pipeline_config.reset_cache()
    before = set(threading.enumerate())
    try:
        sent = brief(voice, answer)
        for th in set(threading.enumerate()) - before:
            while th.ident is None:                                        # ظهر في القايمة قبل ما يبدأ فعلاً
                time.sleep(0.01)
            th.join(timeout=20)
    finally:
        pipeline_config.reset_cache()
    return sent


@pytest.mark.parametrize("mode, waits", [("normal", [None, None]), ("long", [180.0, None])])
def test_the_live_path_reads_the_final_wait_switch(brief, cfg, monkeypatch, tmp_path, mode, waits):  # noqa: F811
    import pipeline_config
    seen, limits, real = [], [], pipeline_config.stage_deadline_sec
    monkeypatch.setattr(cfg, "FINAL_QUEUE_WAIT", mode)
    monkeypatch.setattr(pipeline_config, "stage_deadline_sec", lambda st, p: (seen.append([c.get("lock_wait_s") for c in st["calls"]]), real(st, p))[1])
    _live(brief, monkeypatch, tmp_path, cfg, VOICE, "الرسالة", calls=[{"id": "c", "provider": "f", "label": "سبك"}, {"id": "d", "provider": "f", "only_if_previous_failed": True}], limits=limits)
    assert waits in seen and ([180.0, None] in seen) == (mode == "long")
    assert limits == [pytest.approx(120 + (180 - 45 if mode == "long" else 0), abs=1)]       # الانتظار الزيادة مش من وقت البدايل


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


# ---------- T-98: نسخة من الجرد على السيرفر ----------
def _saved(cfg, name="checklists.ndjson"):
    import os

    import store
    return store.read_json_lines(os.path.join(cfg.DATA_DIR, "state", name))


@pytest.fixture
def data(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    return cfg


def test_the_sent_list_is_saved_once_with_its_job(data):
    c = checklist.Checklist(VOICE, lambda *a: (ITEMS, None), job="job7")
    second, third = c.add_to("التانية"), c.add_to("التالتة")
    row, = _saved(data)                                                    # الرسالتين جرد واحد = سطر واحد
    assert (row["job"], row["n"], len(row["items"])) == ("job7", 6, 6) and re.match(r"\d{4}-\d\d-\d\d \d\d:", row["at"])
    assert "\n".join(row["items"]) in second and "\n".join(row["items"]) in third                       # بالحرف زي ما اتبعت
    assert sum(f"[كود: {row['code']}]" in x for x in row["items"]) == 1 and [x.split(".")[0] for x in row["items"]] == list("123456")


def test_no_list_means_no_line_and_a_full_disk_never_stops_the_message(data, monkeypatch):
    import store
    assert checklist.Checklist("بند واحد بس", lambda *a: ("- بند واحد بس", None)).block() == "" and _saved(data) == []
    monkeypatch.setattr(store, "append_json_line", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    assert "📋 الجرد: 6 بند" in checklist.Checklist(VOICE, lambda *a: (ITEMS, None)).block()


def test_the_file_of_lists_never_grows_forever(data, monkeypatch):
    monkeypatch.setattr(checklist, "STORE_MAX", 2000)
    for i in range(12):
        checklist.Checklist(VOICE, lambda *a: (ITEMS, None), job=f"j{i}").block()
    old, new = _saved(data, "checklists.1.ndjson"), _saved(data)
    assert old and new and [r["job"] for r in old + new] == [f"j{i}" for i in range(12 - len(old + new), 12)] and new[-1]["job"] == "j11"


def test_the_live_path_saves_the_list_outside_the_memory(brief, data, monkeypatch, tmp_path):  # noqa: F811
    import os
    second, _third = _messages(_live(brief, monkeypatch, tmp_path, data, VOICE, "الرسالة المتظبطة للوكيل"))
    row, = _saved(data)
    assert "\n".join(row["items"]) in second and row["job"]
    for folder, _d, files in os.walk(data.MEMORY_DIR):
        for f in files:
            assert row["code"] not in open(os.path.join(folder, f), encoding="utf-8", errors="ignore").read(), f


# ---------- T-98: المدح والمعلومة العامة والمكرر مش بنود ----------
MIXED = ["راجع شاشة الدفع على الموبايل", "الجرد وصل إمبارح 18 بند والشكل جميل جداً", "السيرفر الجديد شغال على Python 3.12", "انقل التقرير على السيرفر الجديد",
         "شوف التقرير ناقصه إيه ويتحسن إزاي", "شوف إيه اللي محتاج تحسين في التقرير", "انقل التقرير على السيرفر"]


def _tidied(answer, items=MIXED):
    return checklist._tidy(items, (answer, None))


def test_praise_goes_out_facts_join_their_request_and_repeats_become_one(cfg):
    items, out = _tidied("- 2 كلام\n- 3 يشرح 4\n- 6 زي 5\n- 7 زي 4")
    assert items == [MIXED[0], f"{MIXED[3]} ({MIXED[2]})", f"{MIXED[4]} (وكمان: محتاج تحسين)"]        # المكرر اللي فيه كلام زيادة كلامه بيفضل
    assert out == [MIXED[1], MIXED[6]]


def test_a_repeat_keeps_the_fuller_wording(cfg):
    short, full = "شوف إيه ناقص ومحتاج تحسين", "شوف إيه ناقص في الجرد ومحتاج تحسين، وقولي الحاجات الكويسة اللي أسيبها زي ما هي"
    for items in ([short, full, "ضيف خانة"], [full, short, "ضيف خانة"]):
        assert _tidied("2 زي 1", items) == ([full, "ضيف خانة"], [short])
    words = ["شوف إيه ناقص في الموضوع أو محتاج تحسين عشان أحدده بالضبط", "شوف إيه ناقص أو عايز يتحسن ونبحث عنه، بدل ما يكون فيه حاجات كويسة وحاجات محتاجة تحسين ومش عارف أجيبها أو أملكها", "ضيف خانة"]
    assert _tidied("2 زي 1", words) == ([f"{words[1]} (وكمان: عشان أحدده بالضبط)", "ضيف خانة"], [])
    words = ["شوف إيه اللي ناقص أو عايز يتحسن", "شوف إيه الدنيا وإيه الحاجات اللي محتاجة تحسين", "ضيف خانة للعنوان"]             # تصريف مختلف لنفس الكلمة
    assert _tidied("2 زي 1", words) == ([f"{words[0]} (وكمان: اللي محتاجة تحسين)", words[2]], []) and _tidied("3 زي 1", words) == (words, [])
    three = ["راجع مشاريع أحمد كلها", "راجع مشاريع تانية زيها على GitHub", "راجع مشاريع الباك إند والسكريبتات"]                          # مابيتلمّش تلات طلبات في بند
    assert _tidied("2 زي 1\n3 زي 1", three) == ([f"{three[0]} — {three[1]}", three[2]], [])


@pytest.mark.parametrize("item", ["ليه مش Dynamic ومرونة عالية؟", "ماقلتليش إيه اللي حصل بالبلدي", "للأسف كل ده مش موجود", "عايزك تبعت الملخص", "ممنوع تلمس صفحة الدخول", "الزرار فيه مشكلة", "متوجعش دماغك بالفيديو دلوقتي", "نأجل الفيديو خالص", "هاخد البرومبت وأروح لمزود تاني", "كلام طويل " * 18])
def test_a_wrong_answer_never_removes_a_request_a_question_or_a_complaint(cfg, item):
    items = ["راجع شاشة الدفع", item.strip(), "ضيف خانة للعنوان"]
    for answer in ("2 كلام", "[2] كلام", "2 زي 3") + (("2 يشرح 1",) if len(item) < 160 else ()):
        assert _tidied(answer, items) == (items, [])


@pytest.mark.parametrize("answer", ["سليم", "", None, "9 كلام\n0 كلام", "2 زي 2", "2 يشرح", "3 زي 99", "مش فاهم المطلوب"])
def test_a_strange_answer_changes_nothing(cfg, answer):
    assert _tidied(answer) == (MIXED, [])


def test_two_items_pointing_at_each_other_never_vanish_together(cfg):
    items = ["راجع التقرير الشهري", "راجع التقرير الشهري كويس", "ضيف خانة"]
    left, out = _tidied("1 زي 2\n2 زي 1", items)
    assert len(left) == 2 and len(out) == 1 and "التقرير الشهري" in left[0]


def test_what_was_taken_out_is_saved_for_review_and_the_message_does_not_wait(data):
    raw = VOICE + " والجرد اللي وصل إمبارح كان 18 بند وشكله جميل جداً الصراحة."
    c = checklist.Checklist(raw, lambda system, text: ("- 7 كلام" if system == checklist.SYSTEM_TIDY else ITEMS + "\n- الجرد اللي وصل إمبارح كان 18 بند وشكله جميل جداً", None), job="j")
    block, (row,) = c.block(), _saved(data)
    assert "📋 الجرد: 6 بند" in block and "18 بند" not in block and row["n"] == 6 and row["out"] == ["الجرد اللي وصل إمبارح كان 18 بند وشكله جميل جداً"]
    data.MESSAGE_CHECKLIST_TIMEOUT, before = -4.5, data.MESSAGE_CHECKLIST_TIMEOUT
    try:                                                                   # الفرز اتأخر: القايمة الكاملة من قبله بتطلع
        slow = checklist.Checklist(raw, lambda system, text: (time.sleep(2 if system == checklist.SYSTEM_TIDY else 0), (ITEMS, None))[1])
        assert "📋 الجرد: 6 بند" in slow.block()
    finally:
        data.MESSAGE_CHECKLIST_TIMEOUT = before


# ---------- T-191: القايمة المعطوفة بند واحد، والمكرر من غير ما الجملة تتكتب مرتين ----------
SEARCH = "كنت عايزه يفحص على Hugging Face، Twitter، Reddit، مشاريع Red Lab، Bug Bounty، اللي هي الـ Red. وبعدها يعمل تقرير على النتيجة."


def test_a_list_after_one_verb_is_one_item(cfg):
    items = ["عايزك تبحث على Hugging Face", "وعايزك تبحث على Twitter", "وعايزك تبحث على Reddit", "وعايزك تبحث على مشاريع Red Lab", "وعايزك تبحث على Bug Bounty", "عايزك تعمل تقرير على النتيجة"]
    joined = checklist._join_list(SEARCH, items)
    assert joined == ["عايزك تبحث على Hugging Face، وTwitter، وReddit، ومشاريع Red Lab، وBug Bounty", items[-1]]
    assert not checklist.unseen(SEARCH, joined) and checklist._join_list(SEARCH, joined) == joined


@pytest.mark.parametrize("raw, items", [
    ("راجع ملف الدفع كويس. وبعد ما تخلص راجع ملف التقارير وابعته", ["راجع ملف الدفع", "راجع ملف التقارير"]),                      # كرر الفعل: طلبين
    ("عايزك تراجع الدفع وتشوف العميل، وتراجع التقارير", ["عايزك تراجع الدفع", "عايزك تراجع التقارير"]),                          # بينهم طلب تاني
    ("ليه التقرير بيتأخر، والفاتورة؟", ["ليه بيتأخر التقرير؟", "ليه بيتأخر الفاتورة؟"]),                                         # الأسئلة مابتتلمّش
    ("ضيف خانة للعنوان", ["ضيف خانة للعنوان", "امسح الخانة القديمة"]),
    ("", ["عايزك تبحث على Twitter", "عايزك تبحث على Reddit"]),                                                                  # من غير دليل من كلامه: زي ما هي
])
def test_separate_requests_are_never_joined_as_a_list(cfg, raw, items):
    assert checklist._join_list(raw, items) == items


def test_a_very_long_list_stops_at_the_item_limit(cfg):
    names = [f"Site{i}{'x' * 30}" for i in range(20)]
    joined = checklist._join_list("ابحث على " + "، ".join(names), [f"عايزك تبحث على {n}" for n in names])
    assert 1 < len(joined) < 5 and all(len(x) <= checklist.ITEM_CAP + 40 for x in joined) and all(n in " ".join(joined) for n in names)


@pytest.mark.parametrize("a, b, one", [
    ("عايز أعرف الجهاز شغال بيستخدم نت ولا مش بيستخدم؟", "هل الجهاز فاتح وبيستخدم نت دلوقتي ولا لا؟", "عايز أعرف الجهاز شغال بيستخدم نت ولا مش بيستخدم؟ (وكمان: فاتح)"),
    ("لما ينزل عن خمسين حساب نشط، يضيف كام؟", "لما ينزل عن الخمسين حساب نشط ينشئ أوتوماتيك لحد مية ويقف", "لما ينزل عن الخمسين حساب نشط ينشئ أوتوماتيك لحد مية ويقف (وكمان: يضيف كام؟)"),
    ("ابعت التقرير للمدير كل يوم الصبح", "ابعت التقرير للعميل", "ابعت التقرير للمدير كل يوم الصبح — ابعت التقرير للعميل"),
    ("الإشعار يروح للعميل على الموبايل كل يوم", "الإشعار مش يروح للعميل", "الإشعار يروح للعميل على الموبايل كل يوم — الإشعار مش يروح للعميل"),          # نفي: الجملتين كاملين
])
def test_a_joined_repeat_is_not_written_twice_and_loses_nothing(cfg, a, b, one):
    assert checklist._both(a, b) == one


def test_the_model_flow_joins_the_list_before_the_review(cfg):
    replies = iter(["- عايزك تبحث على Hugging Face\n- وعايزك تبحث على Twitter\n- وعايزك تبحث على Reddit\n- وعايزك تبحث على مشاريع Red Lab\n- وعايزك تبحث على Bug Bounty\n- عايزك تعمل تقرير على النتيجة", "سليم", "سليم"])
    assert len(checklist.extract(SEARCH, lambda system, text: (next(replies), None))) == 2
