# -*- coding: utf-8 -*-
"""T-248: دفعة القاموس النهائية. الأمثلة الإيجابية من فويسات المالك، والسلبية دايمة: أي قاعدة جديدة تكسرها توقف النشر."""
import json
import os

import pytest

import glossary

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
FORBIDDEN = ("فيرسل|فيرس|UC|UC AI|UCIAID|ريفاي|دراجون|Xiao Se|Kimi K2|Kimi K3.1 Pro|بوكلة|بوكلا|Review Reset|الجدولة|فم Agent|ميت نود|ميتا نود|بانكود|بانشر|"
             "ميكا|ديرمينا|الشباك شباك|00 Proxy|02 Proxy|سيجما|OSINK|AGM|Chemical Pro 1.3.1 Pro|D S H|كونفكتور|شارجي|Musical.ly|توريد خفيف|الاستوديو|"
             "مانيكين ماندي|البلد يو|المحرر الهامي|أرونا|Git Worktree|Agent Club|شارب").split("|")


@pytest.fixture(scope="module")
def g(tmp_path_factory):
    p = tmp_path_factory.mktemp("gl") / "glossary.json"
    with open(os.path.join(ROOT, "glossary.json"), encoding="utf-8") as f:
        p.write_text(f.read(), encoding="utf-8")
    return glossary.Glossary(str(p))


NEGATIVE = [
    "عمل قسطرة في القلب", "الدكتور قال محتاج قسطرة", "داخل عملية قسطرة بكرة", "شربي مية كتير", "شربي شاي وقهوة",
    "هاي يا صديقي عامل إيه", "هاي 4.1 في وضع التفكير", "استخدم hy4.1 في وضع التفكير", "لابس الكوت في البرد", "الكوت معطف شتوي",
    "Tank خزان مية كبير", "لعبة فيها Tank دبابة", "عربية EV كهرباء بتشحن من الجهاز", "وانك مش مركز ليه يا صاحبي", "وإنك تلعب اللعبة دي كويس", "قلت لك على اللعبة وإنك تكسب الموسم",
    "كلمة وانك بالواو مش بالراء", "غيّر ألوانك في اللعبة", "مالوش لزوم الاجتماع ده", "الزوم على الصورة بعد تجربة الكاميرا", "كلمته فيس تايم من التطبيق",
    "شفت هكر فيس في صفحة", "هو تيم ليدر بتاع التطبيق", "النص base64 وURL Safe", "ريا وسكينة في المجلد", "الملف في .rea جوه",
    "كوب وايد للقهوة", "رحت الأوفيس وفتحت Claude", "Claude فتح ملف أوفيس Word", "بناكل اللب والسوداني", "Work Up بعد التمرين",
    "الـ Season ID بتاع اللعبة", "الـ Show Sales في تقرير المبيعات", "استلمت الدوق من المطار", "لونا بنت خالتي", "عايز كيبورد Dot matrix",
    "فيراي عربية حلوة",
]


@pytest.mark.parametrize("text", NEGATIVE)
def test_ordinary_words_stay(g, text):
    for target in ("raw", "polished"):
        assert g.apply(text, target, False)[0] == text


@pytest.mark.parametrize("said, want", [
    ("يشتغل مع المزود شربي", "يشتغل مع المزود ChatGPT"), ("شلبي شايف مية حاجة وبيشرب شاي", "ChatGPT شايف مية حاجة وبيشرب شاي"),
    ("إنت شايف إن Claude أوفيس عدّل", "إنت شايف إن Claude Opus عدّل"), ("شغّل أوفيس 5.5", "شغّل Claude Opus 5.5"),
    ("شغّل Claude Opus 5 ونص", "شغّل Claude Opus 5.5"), ("كلود أوبس 5 ونص", "Claude Opus 5.5"), ("استنى أوبس 5 ونص ساعة", "استنى Claude Opus 5 ونص ساعة"),
    ("ولا إنت ولا فبل", "ولا إنت ولا Claude Fable"), ("عايز Claude Family 5.2", "عايز Claude Fable 5.2"), ("كلّم كلود فابل", "كلّم Claude Fable"), ("عايز كلاود فاميلي 5 2", "عايز Claude Fable 5 2"),
    ("كلّم كلود أوبس", "كلّم Claude Opus"), ("كلّم 6.3 قسطرة", "كلّم 6.3 ChatGPT Astra"), ("كروت شحن باينس", "كروت شحن Binance"),
    ("اسمها برومبت كوب وايد", "اسمها Prompt Cowboy"), ("مهارة كوب وايد", "مهارة Prompt Cowboy"), ("على ديسكودور", "على Discord"), ("بيك فيرسي", "PixVerse"),
    ("مهارة ديجليد", "مهارة Delegate"), ("تيجليد سيت اب", "delegate-setup"), ("Claude Hulk 5.5", "Claude Haiku 5.5"), ("هالك 5.5", "Claude Haiku 5.5"),
    ("Claude هالك 5.5", "Claude Haiku 5.5"), ("موديل لونا", "Model Luna"), ("في Doko فيه 6 لونا", "في Doko فيه 6 Luna"), ("ستة لونا", "6 Luna"),
    ("GPT لونا", "GPT-6 Luna"), ("شات جي بي تي لونا", "GPT-6 Luna"), ("6 luna chatgpt", "GPT-6 Luna"), ("ChatGPT 6 Luna", "GPT-6 Luna"),
    ("كيميكس 3", "Kimi K3"), ("ال ال ام لايت بروكسي", "LiteLLM Proxy"), ("مع Lite Proxy", "مع LiteLLM Proxy"), ("LLM لايت Proxy", "LiteLLM Proxy"),
    ("لايت الـ Proxy", "LiteLLM Proxy"), ("ريسو فيرست", "Reuse-First"), ("مكتبة Claude Skipper", "مكتبة cloudscraper"), ("ابعت زوكو", "ابعت Doko"),
    ("المزود شلبي والدوق", "المزود ChatGPT والـ Doko"), ("صفحة فيس محترمة", "صفحة Facebook محترمة"), ("فتحت حساب فيس بوك", "فتحت حساب Facebook"),
    ("تطبيق محاكاة ليدر", "تطبيق محاكاة LDPlayer"), ("خلي الوضع على الهاي في التفكير", "خلي الوضع على الـ High في التفكير"),
    ("نزّل تطبيق زوم", "نزّل تطبيق Zoom"), ("مكتبة اسمها URL Safe أو Safe URL", "مكتبة اسمها curl_cffi أو curl_cffi"), ("شغّل Deep AI", "شغّل DeepAI"),
    ("سجّل في مجلة سجل الشغل", "سجّل في سجل_الشغل"), ("على الهجن فيس", "على الـ Hugging Face"), ("هاجين فيس", "Hugging Face"),
    ("كونت كست أو سماري", "Context أو Summary"), ("كونكت وندي", "Context Window"), ("صب ايجنت وسب Agent", "Subagent و Subagent"),
    ("شغالة في اللب لانهائية", "شغالة في الـ Infinite Loop"), ("حلقات اللب في الكود", "حلقات الـ Infinite Loop في الكود"), ("اللب لا نهاية", "الـ Loop لا نهائي"),
    ("أمر فيراي في الاختبار", "أمر Verify في الاختبار"), ("استخدام الكوت خلص", "استخدام الـ Quota خلص"), ("بلجنز أو بلوجنز", "Plugins أو Plugins"),
    ("وضع فيلو السمكة", "وضع الفيل والسمكة الذهبية (EGM)"), ("موديل ويسبر", "Model Whisper"), ("أدوات الهندسة العكسية زي ريا", "أدوات الهندسة العكسية زي REA"),
    ("اسمها آر إي إيه", "اسمها REA"), ("عندنا هيرمز", "عندنا Hermes"), ("المحادثة بالـ Season ID", "المحادثة بالـ Session ID"),
    ("خش من جلد المومري", "خش من مجلد Memory"), ("ملف المومري", "ملف الـ Memory"), ("الموديل بيفكر ويكتب Tank", "الـ Model بيفكر ويكتب Thinking"),
    ("امتداد الملف WESM", "امتداد الملف WASM"), ("برنامج بارب سويت", "برنامج Burp Suite"), ("Work Steve عشان إشعارات الوكلاء", "Reactive Wakeup عشان إشعارات الوكلاء"),
    ("زرار Show Sales", "زرار Show Less"), ("عايز بوست وانك النهارده", "عايز بوست رنك النهارده"), ("وانك الترتيب", "رنك الترتيب"), ("وانك في فوت تشامبيونز", "Rank في FUT Champions"),
    ("ابحث بالأداة VE", "ابحث بالأداة ev"), ("اشتراك الترا 5 اضعاف", "اشتراك Ultra 5x"), ("في الفا كود", "في AlphaCode"), ("alpha code", "AlphaCode"),
    ("google ai studio", "Google AI Studio"), ("مكتبة httpx", "مكتبة HTTPX"), ("pip install httpx", "pip install httpx"), ("كلود عمل dots", "Claude عمل Dots"),
])
def test_owner_words(g, said, want):
    once = g.apply(said, "polished", False)[0]
    assert once == want and g.apply(once, "polished", False)[0] == once


def test_forbidden_words_were_not_added(g):
    new = {glossary.normalize(p) for e in g.entries() if int(e["id"][2:]) >= 199 for p in e["patterns"]}
    assert not new & {glossary.normalize(w) for w in FORBIDDEN}
    for w in FORBIDDEN:
        for frame in ("{}", "شوف {} دلوقتي"):
            before, after = frame.format(w), g.apply(frame.format(w), "polished", False)[0]
            assert before == after, w


def test_ambiguous_words_only_touch_the_polished_copy():
    """النص الحرفي بيفضل زي ما اتقال في أي كلمة محتاجة سياق."""
    with open(os.path.join(ROOT, "glossary.json"), encoding="utf-8") as f:
        es = json.load(f)["entries"]
    new = [e for e in es if int(e["id"][2:]) >= 199]
    assert len(new) == 55 and all(e["hits"] == 0 for e in new)
    assert [e["replacement"] for e in new if e["context_rules"] and e["scope"] != "polished_only"] == ["HTTPX"]


def test_rule_fields_only_and_word(tmp_path):
    rules = [{"if_near_any": ["شاي"], "then": "skip", "word": True, "only": ["زعبوط"]}, {"if_near_any": [], "then": "skip", "only": ["بفرقوع"]}]
    p = tmp_path / "glossary.json"
    p.write_text(json.dumps({"schema_version": 1, "entries": [
        {"id": "g_900", "patterns": ["زعبوط", "فرقوع"], "replacement": "Foo", "kind": "spelling", "scope": "both", "status": "confirmed", "context_rules": rules}]},
        ensure_ascii=False), encoding="utf-8")
    g = glossary.Glossary(str(p))
    for said, want in (("زعبوط والشاي", None), ("زعبوط شايف", "Foo شايف"), ("فرقوع شاي", "Foo شاي"), ("بفرقوع", None), ("وفرقوع", "و Foo")):
        assert g.apply(said, "raw", False)[0] == (want or said)
