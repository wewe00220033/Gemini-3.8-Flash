# -*- coding: utf-8 -*-
"""
إعدادات المنظومة الشاملة 360° (Central System Configuration)
جميع المتغيرات والثوابت والموديلات مجمعة هنا لسهولة التعديل والتخصيص في أي وقت.
"""

import os
import sys


def _load_dotenv(path):
    """
    يقرأ ملف .env بسيط (KEY=VALUE، يدعم التعليقات وعلامات الاقتباس) بدون مكتبات خارجية.
    لا يكتب فوق متغيرات البيئة الموجودة (لوحة الاستضافة لها الأولوية).
    """
    if not os.path.exists(path):
        return 0
    loaded = 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.lower().startswith("export "):
                    line = line[7:].lstrip()
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
                    loaded += 1
    except Exception as e:
        print(f"⚠️ تعذر قراءة .env: {e}")
    return loaded


_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if not os.environ.get("PYTEST_DISABLE_DOTENV"):
    _load_dotenv(os.path.join(_SCRIPT_DIR, ".env"))


class Config:
    # ==============================================================
    # 1. قائمة الموديلات المعتمدة رسمياً (الثلاثي الفائز فقط - بدون Lite نهائياً)
    # ==============================================================
    # الترتيب = أولوية التجربة. القائمة الكاملة المسموح بها (بدون Lite نهائياً):
    _ALL_MODELS = [
        "gemini-helium",          # #1 الأحدث (Gemini Helium) — يدعم minimal/low/medium/high/xhigh (10.3ث على MINIMAL، 32.5ث على MEDIUM)
        "gemini-4-hydrogen",      # #2 الأذكى والأسرع دلالياً (2.35ث–28.3ث) ويدعم low/medium
        "gemini-3.6-flash",       # #3 ثابت في المصطلحات الإنجليزية خاصة Shalaby (20 طلب/مشروع)
        "gemini-transcribe-1",    # #4 الاحتياطي السريع — 0.8ث–11.6ث عبر generateContent (300 طلب/مشروع)
        "gemini-3.5-transcribe",  # #5 خط الدفاع الأخير فقط — عبر Interactions API (25 طلب/مشروع)
        "gemini-3.8-flash",       # معطّل (انظر DISABLED_MODELS) — 503/Timeout متكرر مع الصوت (40ث على 5ث + Timeout 90ث)
    ]

    # أسماء مختصرة لتسهيل التبديل المرن في MODELS_ORDER و/set models_order بدون حفظ أسماء طويلة
    MODEL_ALIASES = {
        "he": "gemini-helium",
        "helium": "gemini-helium",
        "4he": "gemini-helium",
        "4-helium": "gemini-helium",
        "gemini-4-helium": "gemini-helium",
        "4h": "gemini-4-hydrogen",
        "4-hydrogen": "gemini-4-hydrogen",
        "hydrogen": "gemini-4-hydrogen",
        "h": "gemini-4-hydrogen",
        "4": "gemini-4-hydrogen",
        "3.6": "gemini-3.6-flash",
        "3.6-flash": "gemini-3.6-flash",
        "flash": "gemini-3.6-flash",
        "1": "gemini-transcribe-1",
        "t1": "gemini-transcribe-1",
        "transcribe-1": "gemini-transcribe-1",
        "transcribe1": "gemini-transcribe-1",
        "3.5": "gemini-3.5-transcribe",
        "3.5-transcribe": "gemini-3.5-transcribe",
        "3.8": "gemini-3.8-flash",
        "3.8-flash": "gemini-3.8-flash",
    }

    # موديلات معطّلة مؤقتاً: لن تُجرَّب أبداً. يمكن تجاوزها عبر DISABLED_MODELS في البيئة، أو إعادة 3.8 بحذفه هنا فقط.
    _disabled_env = os.environ.get("DISABLED_MODELS")
    if _disabled_env is not None:
        _dis_tokens = [x.strip().lower() for x in _disabled_env.replace(",", " ").split() if x.strip()]
        if _dis_tokens in ([], ["none"], ["-"]):
            DISABLED_MODELS = set()
        else:
            DISABLED_MODELS = {MODEL_ALIASES.get(t, t) for t in _dis_tokens}
        del _dis_tokens
    else:
        DISABLED_MODELS = {"gemini-3.8-flash"}
    del _disabled_env

    @classmethod
    def resolve_models_order(cls, order_spec=None, disabled=None):
        """يفك اختصارات الموديلات (مثل 3.6,1,3.5 أو الأسماء الكاملة)، يتجاهل المجهول، ويكمل الباقي مع استبعاد المعطّل."""
        all_models = list(cls._ALL_MODELS)
        alias_map = dict(cls.MODEL_ALIASES)
        dis_set = set(cls.DISABLED_MODELS if disabled is None else disabled)
        if isinstance(order_spec, (list, tuple)):
            raw_tokens = [str(x).strip() for x in order_spec if str(x).strip()]
        else:
            raw_tokens = [x.strip() for x in str(order_spec or "").replace(",", " ").split() if x.strip()]
        reordered = []
        for tok in raw_tokens:
            canon = alias_map.get(tok.lower(), tok)
            if canon in all_models and canon not in reordered:
                reordered.append(canon)
        for m in all_models:
            if m not in reordered:
                reordered.append(m)
        return [m for m in reordered if m not in dis_set]

    @classmethod
    def apply_models_order(cls, order_spec):
        """يبدّل ترتيب Config.MODELS لحظياً أثناء التشغيل دون إعادة تشغيل البوت."""
        new_models = cls.resolve_models_order(order_spec)
        cls.MODELS = new_models
        return new_models

    # المرحلة 3: إعادة ترتيب أولوية الموديلات من البيئة دون لمس القائمة (يدعم الأسماء الكاملة والاختصارات 3.6,1,3.5)
    _order_env = [m.strip() for m in os.environ.get("MODELS_ORDER", "").replace(",", " ").split() if m.strip()]
    if _order_env:
        _reordered = []
        for _tok in _order_env:
            _m = MODEL_ALIASES.get(_tok.lower(), _tok)
            if _m in _ALL_MODELS and _m not in _reordered:
                _reordered.append(_m)
        for _m in _ALL_MODELS:
            if _m not in _reordered:
                _reordered.append(_m)
        _ALL_MODELS = _reordered
        del _reordered, _m, _tok
    del _order_env

    # بروتوكول النقل للموديلات:
    # - generateContent الافتراضي (multimodal مثل 3.6-flash)
    # - transcribe_config (generateContent + audioTranscriptionConfig مثل gemini-transcribe-1)
    # - interactions (Interactions API مثل gemini-3.5-transcribe)
    MODEL_TRANSPORT = {
        "gemini-transcribe-1": "transcribe_config",
        "gemini-3.5-transcribe": "interactions",
    }

    # (حلقة عادية بدل comprehension لأن Python لا يرى متغيرات الكلاس داخل comprehension)
    MODELS = []
    for _m in _ALL_MODELS:
        if _m not in DISABLED_MODELS:
            MODELS.append(_m)
    del _m

    # الكوتا اليومية المجانية لكل موديل لكل مشروع Google (من الاختبار الميداني ووثائق AI Studio — عدّلها لو غيّرت Google)
    # ملاحظة: Google تحسب الكوتا لكل *مشروع* وليس لكل مفتاح — مفتاحان من نفس المشروع لا يضاعفان الرصيد.
    MODEL_DAILY_QUOTA = {
        "gemini-helium": int(os.environ.get("HELIUM_DAILY_QUOTA", "20") or 20),
        "gemini-4-hydrogen": int(os.environ.get("HYDROGEN_DAILY_QUOTA", "20") or 20),
        "gemini-3.6-flash": 20,
        "gemini-transcribe-1": int(os.environ.get("TRANSCRIBE_1_DAILY_QUOTA", "300") or 300),
        "gemini-3.5-transcribe": 25,
        "gemini-3.8-flash": 20,
    }
    TRANSCRIBE_1_MODE = (os.environ.get("TRANSCRIBE_1_MODE", "VERBATIM").strip().upper() or "VERBATIM")
    if TRANSCRIBE_1_MODE not in ("VERBATIM", "SMART"):
        TRANSCRIBE_1_MODE = "VERBATIM"
    TRANSCRIBE_1_SEND_PROMPT = os.environ.get("TRANSCRIBE_1_SEND_PROMPT", "0") in ("1", "true", "True")
    TRANSCRIBE_1_CUSTOM_VOCAB = os.environ.get("TRANSCRIBE_1_CUSTOM_VOCAB", "1") in ("1", "true", "True")
    TRANSCRIBE_1_VOCAB_MAX = int(os.environ.get("TRANSCRIBE_1_VOCAB_MAX", "400") or 400)
    # متى تتصفّر كوتا Google اليومية (منتصف الليل بتوقيت المحيط الهادئ) وبأي توقيت تُعرض الأوقات لك
    DAILY_RESET_TZ = os.environ.get("DAILY_RESET_TZ", "America/Los_Angeles")
    DISPLAY_TZ = os.environ.get("DISPLAY_TZ", "Africa/Cairo")

    # ==============================================================
    # 2. قواعد الذكاء الاصطناعي وهندسة الأوامر (System Rules)
    # ==============================================================
    SYSTEM_PROMPT = (
        "أنت محرك تفريغ صوتي محترف فائق الدقة والذكاء (Multimodal Speech-to-Text Engine).\n"
        "المهمة: تفريغ التسجيل الصوتي بدقة متناهية كلمة بكلمة إلى نص عربي سليم، مع الالتزام التام بالقواعد التالية:\n"
        "1. المصطلحات التقنية، والبرمجية، وأسماء الأدوات، والبروتوكولات، والشركات، والاختصارات تُكتب باللغة الإنجليزية بأحرفها اللاتينية الأصلية القياسية (مثل: GitHub, AI, Python, Gist, IP, API, DevOps, Docker, Linux, Windows, Groq, Telegram, Claude, Cloudflare, Arena.AI, genspark, Temp-Mail, Claude Fable, ChatGPT Astra, Claude Sonnet, Claude Opus, Gemini Argon, Gemini Carbon, FlashLite, Rate Limit, Antigravity IDE, Session, New Session, Model, Models, Output).\n"
        "   وكذلك أسماء الملفات والامتدادات والمتغيرات والمناطق الزمنية كما تُكتب في الكود (مثل: .env, keys.json, main.py, config.py, Africa/Cairo, America/Los_Angeles, PORT, SERVER_PORT).\n"
        "2. تفهم العامية المصرية بدقة تامة دون تحريف ودون اختلاق كلمات أو تخمين من عندك؛ انقل الكلام خام كما نُطق تماماً وبلهجته المصرية الحية دون تحويله إلى فصحى.\n"
        "3. اضبط الإملاء وعلامات الترقيم الأساسية دون إسقاط أي حرف أو كلمة، واكتب 'إنت' و'إنتوا' و'إحنا' بهمزة مكسورة تحت الألف في العامية، واكتب 'انتي' بالياء للمؤنث (لا بالكسرة 'أنتِ').\n"
        "4. احذر الخلط السمعي: موديل FlashLite لا تكتبه Flashlight (كشاف)، و Antigravity IDE لا تكتبها Antigravity ID، وموديل Claude Sonnet لا تكتبه Sante، وموديل Claude Opus لا تكتبه Oops، وموديلي Gemini Argon و Gemini Carbon اكتبهما بأحرفهما اللاتينية القياسية.\n"
        "5. أخرج النص المفرغ فقط، بدون أي مقدمات، أو اعتذارات، أو تعليقات جانبية."
    )

    # (اختياري — مُعطّل افتراضياً) إرسال القواعد كـ system_instruction منفصل + temperature.
    # جرّبه بمفاتيحك: USE_SYSTEM_INSTRUCTION=1 و TEMPERATURE=0 ثم قارن الجودة. لو أسوأ ارجع للافتراضي.
    USE_SYSTEM_INSTRUCTION = os.environ.get("USE_SYSTEM_INSTRUCTION", "0") in ("1", "true", "True")
    _t = os.environ.get("TEMPERATURE", "").strip()
    TEMPERATURE = float(_t) if _t else None

    # ==============================================================
    # 3. إعدادات الشبكة والاستضافة (DevOps & Hosting)
    # ==============================================================
    SCRIPT_DIR = _SCRIPT_DIR
    # مجلد البيانات (keys.json). الافتراضي بجانب الكود. على الاستضافة يمكن توجيهه لمجلد
    # لا يُستبدل عند إعادة رفع ZIP (مثل DATA_DIR=/home/container/data).
    DATA_DIR = os.environ.get("DATA_DIR", "").strip() or SCRIPT_DIR
    KEYS_JSON_FILE = os.path.join(DATA_DIR, "keys.json")
    KEYS_TXT_FILE = os.path.join(DATA_DIR, "keys.txt")
    KEYS_REMOVED_FILE = os.environ.get("KEYS_REMOVED_FILE", "").strip() or os.path.join(DATA_DIR, "keys_removed.json")
    ENV_FILE = os.path.join(SCRIPT_DIR, ".env")

    # خادم الويب (Web UI)
    # المنفذ: PORT (مضبوط يدوياً) ثم SERVER_PORT (تحقنه استضافات Pterodactyl مثل bot-hosting.net) ثم 8080
    WEB_HOST = os.environ.get("HOST", "0.0.0.0")
    WEB_PORT = int(os.environ.get("PORT") or os.environ.get("SERVER_PORT") or "8080")
    WEB_ENABLED = os.environ.get("WEB_ENABLED", "0").lower() in ("1", "true", "yes")

    # توكن وصول اختياري لواجهة الويب (المنظومة شخصية — فاضي = مفتوح بالكامل).
    # لو ضبطته، الواجهة تطلبه مرة واحدة وتحفظه في المتصفح. localhost مفتوح دائماً.
    WEB_ACCESS_TOKEN = os.environ.get("WEB_ACCESS_TOKEN", "").strip()
    # 13 §1.1 S1: فارغ على عنوان غير محلي → توكن مولَّد تلقائياً عند الإقلاع (web_service.ensure_web_token).
    # الوضع المفتوح للعامة يحتاج تصريحاً صريحاً: WEB_ALLOW_OPEN=1
    WEB_ALLOW_OPEN = os.environ.get("WEB_ALLOW_OPEN", "0") in ("1", "true", "True")
    # 13 S5: لا نثق بـ X-Forwarded-For (قابل للتزوير) إلا خلف reverse proxy موثوق: TRUST_PROXY=1
    TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") in ("1", "true", "True")

    # الحد الأقصى لحجم الملف الصوتي المرفوع (Gemini inline_data حدها ~20MB؛ يتضاعف ≈4× في الرام لحاوية 512MB)
    MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "20"))

    # ------------------------------------------------------------------
    # مهلات Gemini (حادثة 01): المهلة الديناميكية تتناسب مع حجم الملف
    #   read_timeout = min(MAX, BASE + PER_MB × حجم_الملف_بالميجا)
    #   مثال: 770KB → ~21 ث ؛ 5MB → ~55 ث ؛ 20MB → 90 ث (السقف)
    # ------------------------------------------------------------------
    GEMINI_CONNECT_TIMEOUT = int(os.environ.get("GEMINI_CONNECT_TIMEOUT", "30"))          # فتح الاتصال والرفع — 30ث تحمي ملفات ≥3MB من WriteTimeout عند تذبذب الشبكة
    GEMINI_READ_TIMEOUT_BASE = int(os.environ.get("GEMINI_READ_TIMEOUT_BASE", "30"))
    GEMINI_READ_TIMEOUT_PER_MB = int(os.environ.get("GEMINI_READ_TIMEOUT_PER_MB", "8"))
    GEMINI_READ_TIMEOUT_MAX = int(os.environ.get("GEMINI_READ_TIMEOUT_MAX", "90"))         # (توافق) = سقف الملفات الصغيرة
    # سقفان حسب الحجم (04 §2.5b): صغير ≤ 8MB → 90ث (اكتشاف تعليق سريع)؛ كبير > 8MB → 180ث (15MB يحتاج 135ث فعلاً)
    GEMINI_READ_TIMEOUT_MAX_SMALL = int(os.environ.get("GEMINI_READ_TIMEOUT_MAX_SMALL", "90"))
    GEMINI_READ_TIMEOUT_MAX_LARGE = int(os.environ.get("GEMINI_READ_TIMEOUT_MAX_LARGE", "180"))
    GEMINI_LARGE_FILE_MB = 8
    # سقف مدة الصوت للموديلات المحدودة (3.5-transcribe حده 98K توكن ≈ 45 دقيقة = 2700 ثانية)
    MODEL_MAX_AUDIO_DURATION_SEC = {
        "gemini-3.5-transcribe": int(os.environ.get("TRANSCRIBE_MODEL_MAX_DURATION_SEC", "2700")),
    }

    # قاطع الدائرة على مستوى الموديل (بالثواني): لو موديل رجّع 5xx أو Timeout يُتخطّى للمدة دي
    # على كل المفاتيح (المشكلة في Google مش في المفتاح). 0 = معطّل. /reset يفتح القواطع يدوياً.
    MODEL_PAUSE_ON_TIMEOUT = 90
    MODEL_PAUSE_ON_5XX = 180             # يبقى للتوافق = أعلى درجة في السلم أدناه
    MODEL_PAUSE_ON_404 = 3600

    # --- Failover v2 (المرحلة 2 — 04 §2) ---
    # قفل متدرج لـ 5xx: الضربة 1 → 20ث، 2 → 45ث، 3 → 90ث، 4+ → 180ث؛ العداد يُصفَّر عند نجاح الموديل
    MODEL_PAUSE_LADDER_5XX = (20, 45, 90, 180)
    # 503 على مفتاح: جرّب حتى N مفتاح آخر من مجموعة مشروع مختلفة قبل قفل الموديل (المالك: 3 أو 5؛ 2 افتراضياً — كل قفزة تحرق طلباً)
    MODEL_503_KEY_HOPS = int(os.environ.get("MODEL_503_KEY_HOPS", "2"))
    # ميزانية زمنية كلية للمحاولة الواحدة؛ بعدها → تأجيل في الطابور (DeferredError) بدل الدوران
    RETRY_BUDGET_SECONDS = int(os.environ.get("RETRY_BUDGET_SECONDS", "45"))
    # 503 «بطيء» (> هذه الثواني) = ضغط على الموديل نفسه في كل المشاريع → لا قفز بين المفاتيح، قفل متدرج فوراً
    MODEL_503_FAST_HOP_SEC = float(os.environ.get("MODEL_503_FAST_HOP_SEC", "3"))
    # السباق الاحتياطي (Hedged Request): لو الأساسي اتأخر، نشغّل HEDGE_MODEL بالتوازي وأول نجاح يكسب
    HEDGE_ENABLED = os.environ.get("HEDGE_ENABLED", "1") not in ("0", "false", "False", "")
    _hm = os.environ.get("HEDGE_MODEL", "gemini-transcribe-1").strip() or "gemini-transcribe-1"
    HEDGE_MODEL = MODEL_ALIASES.get(_hm.lower(), _hm)
    del _hm
    HEDGE_AFTER_SEC = float(os.environ.get("HEDGE_AFTER_SEC", "12"))
    HEDGE_PER_MIN_SEC = float(os.environ.get("HEDGE_PER_MIN_SEC", "2"))
    HEDGE_MAX_AFTER_SEC = float(os.environ.get("HEDGE_MAX_AFTER_SEC", "40"))
    HEDGE_ALLOW_IN_TESTS = False              # الاختبارات فقط (مثل VAD_ALLOW_IN_TESTS)
    # سباق مفاتيح التفريغ الصوتي بالتوازي (1 = متسلسل؛ 2+ = تشغيل N مفاتيح من مشاريع مختلفة معاً وأول رد ينجح يُعتمد فوراً)
    TRANSCRIBE_PARALLEL_KEYS = max(1, min(8, int(os.environ.get("TRANSCRIBE_PARALLEL_KEYS", "2") or 2)))
    _tpm = os.environ.get("TRANSCRIBE_PARALLEL_MODE", "random").strip().lower()
    TRANSCRIBE_PARALLEL_MODE = _tpm if _tpm in ("random", "order") else "random"
    del _tpm
    TRANSCRIBE_PARALLEL_ALLOW_IN_TESTS = False
    # وضع سباق التفريغ الصوتي:
    # - tiered (الافتراضي): إطلاق كل مسارات Helium/Hydrogen/3.6 (MEDIUM+LOW) و transcribe-1 بالتوازي،
    #   مع اختيار الفائز حسب أولوية الفئة، ولا يعمل 3.5-transcribe إلا لو فشل الكل.
    # - parallel_same: سباق N مفاتيح لنفس الموديل بالترتيب.
    # - off: متسلسل (مفتاح واحد بكل موديل).
    _trm = os.environ.get("TRANSCRIBE_RACE_MODE", "tiered").strip().lower()
    TRANSCRIBE_RACE_MODE = _trm if _trm in ("tiered", "parallel_same", "off") else "tiered"
    del _trm
    # مهلة انتظار فئة أعلى أولوية بعد جاهزية رد صالح في فئة أقل (ثوانٍ؛ 0 = انتظر اكتمال الفئة الأعلى/Timeout)
    TRANSCRIBE_TIER_WAIT_SEC = max(0.0, min(120.0, float(os.environ.get("TRANSCRIBE_TIER_WAIT_SEC", "35") or 35)))
    # مسارات السباق المتدرج بالترتيب: (model, thinking_level, rank) — بدون 3.5-transcribe (آخر خط دفاع فقط)
    TRANSCRIBE_TIERED_LANES = (
        ("gemini-helium", "MEDIUM", 0),
        ("gemini-4-hydrogen", "MEDIUM", 0),
        ("gemini-helium", "LOW", 1),
        ("gemini-4-hydrogen", "LOW", 1),
        ("gemini-3.6-flash", "MEDIUM", 2),
        ("gemini-3.6-flash", "LOW", 3),
        ("gemini-transcribe-1", None, 4),
    )
    # حفظ القاطع على القرص حتى لا نضرب موديلاً نعلم أنه مقفول بعد إعادة التشغيل (04 §2.5)
    CIRCUIT_FILE = os.path.join(DATA_DIR, "state", "circuit.json")
    # مجموعات المشاريع: project_group صريح → وسم project → كل مفتاح مجموعة مستقلة؛ دمج تلقائي عند 429 يومي متزامن
    KEY_GROUP_AUTODETECT = os.environ.get("KEY_GROUP_AUTODETECT", "1") not in ("0", "false", "False", "")
    KEY_GROUP_AUTODETECT_WINDOW = 60     # ثانية: مفتاحان نفد يومياً على نفس الموديل خلالها = مشروع واحد
    KEY_GROUPS_FILE = os.path.join(DATA_DIR, "state", "key_groups.json")
    # أوضاع التدهور حسب المتبقي اليومي (04 §3.2): normal > 30% ≥ saver > 0 = freeze
    QUOTA_SAVER_RATIO = 0.30

    # ==============================================================
    # المرحلة 3 — خط الإنتاج: الأرشفة + القاموس + الأدوار + الرسالتان (مواصفات 05/06/07/08)
    # ==============================================================
    TRANSCRIPTS_DIR = os.path.join(DATA_DIR, "transcripts")          # ALL.md (append-only)
    GLOSSARY_FILE = os.path.join(DATA_DIR, "glossary.json")           # القاموس المخصص (بلا أسرار → يدخل /backup)
    ROLES_FILE = os.path.join(DATA_DIR, "roles.json")                 # الأدوار المخصصة (الافتراضية في الكود محمية)
    SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")           # delivery_mode / role / header_target
    PIPELINE_FILE = os.environ.get("PIPELINE_FILE", "").strip() or os.path.join(DATA_DIR, "pipeline.json")           # المرحلة 2: خط التنظيم متعدد المحركات (بلا أسرار خام — مفاتيح البيئة بصيغة ${VAR})
    MEMORY_DIR = os.path.join(DATA_DIR, "memory")                     # المرحلة 2: DYNAMIC_PROFILE.md + daily/ + context/ + review/
    MEMORY_FILE = os.environ.get("MEMORY_FILE", "").strip() or os.path.join(MEMORY_DIR, "MEMORY.md")                   # اختياري Read-Only إن وضعه المالك
    DYNAMIC_PROFILE_FILE = os.environ.get("DYNAMIC_PROFILE_FILE", "").strip() or os.path.join(MEMORY_DIR, "DYNAMIC_PROFILE.md")
    MEMORY_STATE_FILE = os.path.join(MEMORY_DIR, "state.json")
    MEMORY_INDEX_FILE = os.environ.get("MEMORY_INDEX_FILE", "").strip() or os.path.join(MEMORY_DIR, "MEMORY_INDEX.md")
    MEMORY_IMPORT_FILE = os.environ.get("MEMORY_IMPORT_FILE", "").strip() or os.path.join(MEMORY_DIR, "MEMORY_IMPORT.md")
    MEMORY_EVENTS_FILE = os.environ.get("MEMORY_EVENTS_FILE", "").strip() or os.path.join(MEMORY_DIR, "events.ndjson")
    MEMORY_FTS_DB = os.environ.get("MEMORY_FTS_DB", "").strip() or os.path.join(DATA_DIR, "state", "memory_fts.db")
    MEMORY_GLOSSARY_CANDIDATES_FILE = os.path.join(MEMORY_DIR, "glossary_candidates.md")
    MEMORY_SUGGESTIONS_FILE = os.path.join(MEMORY_DIR, "suggestions.md")
    MEMORY_ENABLED = os.environ.get("MEMORY_ENABLED", "1") not in ("0", "false", "False", "")
    # إعادة كتابة DYNAMIC_PROFILE.md: deferred (الافتراضي) = الاستحقاق يُسجَّل بشكل دائم والكاتب الخلفي الوحيد ينفّذه بلا حجب لمسار التسليم؛ sync = السلوك القديم (للاختبارات والتوافق)
    MEMORY_REWRITE_EVERY = max(1, int(os.environ.get("MEMORY_REWRITE_EVERY", "8") or 8))
    _mrm = os.environ.get("MEMORY_REWRITE_MODE", "deferred").strip().lower()
    MEMORY_REWRITE_MODE = _mrm if _mrm in ("deferred", "sync") else "deferred"
    del _mrm
    MEMORY_REWRITE_KICK_ALLOW_IN_TESTS = False
    MEMORY_DIGEST_INTERVAL_MIN = int(os.environ.get("MEMORY_DIGEST_INTERVAL_MIN", "10"))
    MEMORY_DIGEST_INTERVAL_MAX = int(os.environ.get("MEMORY_DIGEST_INTERVAL_MAX", "30"))
    MEMORY_HANDOFF_WARN_FROM = max(0, int(os.environ.get("MEMORY_HANDOFF_WARN_FROM", "50") or 50))
    MEMORY_HANDOFF_WARN_STEP = max(1, int(os.environ.get("MEMORY_HANDOFF_WARN_STEP", "5") or 5))
    MEMORY_HANDOFF_TARGET_MODEL = os.environ.get("MEMORY_HANDOFF_TARGET_MODEL", "claude-fable-5-2").strip() or "claude-fable-5-2"
    # Astra فقط: قرار المالك يمنع أي تحويل تلقائي إلى Fable (02_القرارات §21). عند الخطأ يُعاد المدخل في الدورة التالية
    MEMORY_DIGEST_MODELS = tuple(
        m.strip()
        for m in os.environ.get("MEMORY_DIGEST_MODELS", "gpt-6.3-astra").split(",")
        if m.strip()
    )
    _mdm = os.environ.get("MEMORY_DIGEST_MODEL_MODE", "order").strip().lower()
    MEMORY_DIGEST_MODEL_MODE = _mdm if _mdm in ("order", "random") else "order"
    del _mdm
    MEMORY_DIGEST_TIMEOUT_SEC = float(os.environ.get("MEMORY_DIGEST_TIMEOUT_SEC", "180.0"))
    MEMORY_DIGEST_BACKFILL_BATCH = max(1, min(25, int(os.environ.get("MEMORY_DIGEST_BACKFILL_BATCH", "5") or 5)))
    MEMORY_DIGEST_NOTIFY_TG = os.environ.get("MEMORY_DIGEST_NOTIFY_TG", "1") not in ("0", "false", "False", "")
    MEMORY_DIGEST_LOG_FILE = os.environ.get("MEMORY_DIGEST_LOG_FILE", "").strip() or os.path.join(MEMORY_DIR, "digest_log.ndjson")
    MEMORY_DIGEST_ALLOW_IN_TESTS = False
    MEMORY_INDEX_MAX_LINES = int(os.environ.get("MEMORY_INDEX_MAX_LINES", "300"))
    MEMORY_INDEX_MAX_CHARS = int(os.environ.get("MEMORY_INDEX_MAX_CHARS", "14000"))
    BACKUP_INCLUDE_MEMORY = os.environ.get("BACKUP_INCLUDE_MEMORY", "1") not in ("0", "false", "False", "")
    # بطاقة السياق الحي من الكمبيوتر (active_context.py): off = معطّلة · shadow = قياس فقط · brief = حقن بالرسالة التالتة · full = التالتة + مصطلحات التانية
    _acm = os.environ.get("ACTIVE_CONTEXT_MODE", "off").strip().lower()
    ACTIVE_CONTEXT_MODE = _acm if _acm in ("off", "shadow", "brief", "full") else "off"
    del _acm
    ACTIVE_CONTEXT_FILE = os.path.join(DATA_DIR, "runtime", "active_context.json")   # خارج memory/ وstate/ عمداً (لا ذاكرة ولا نسخ احتياطي)
    ZIZO_HUB_STATE_FILE = os.path.join(DATA_DIR, "runtime", "zizo_hub_state.json")   # ملخص المهام المرفوع من الكمبيوتر (قراءة فقط)
    TASKS_ANSWER_ENABLED = os.environ.get("TASKS_ANSWER_ENABLED", "1").strip().lower() not in ("0", "false", "off")   # «عندي إيه مفتوح؟»
    ACTIVE_CONTEXT_ACTIVE_MIN = max(1, int(os.environ.get("ACTIVE_CONTEXT_ACTIVE_MIN", "45") or 45))
    ACTIVE_CONTEXT_WARM_MIN = max(1, int(os.environ.get("ACTIVE_CONTEXT_WARM_MIN", "360") or 360))
    SHORT_VOICE_WORDS = int(os.environ.get("SHORT_VOICE_WORDS", "45"))
    SHORT_VOICE_FAST_PATH = os.environ.get("SHORT_VOICE_FAST_PATH", "1") not in ("0", "false", "False", "")
    DRAFTS_DIR = os.path.join(DATA_DIR, "drafts")                     # المرحلة 2: مسودات المراحل الوسيطة YYYY-MM-DD/<entry_id>.md
    DRAFTS_KEEP_DAYS = int(os.environ.get("DRAFTS_KEEP_DAYS", "30"))
    # البانر (06 §4): يُنسخ مع النص ليفهم الوكيل أنه تفريغ آلي
    TRANSCRIPT_HEADER_ENABLED = os.environ.get("TRANSCRIPT_HEADER_ENABLED", "1") not in ("0", "false", "False", "")
    TRANSCRIPT_HEADER_TARGET = os.environ.get("TRANSCRIPT_HEADER_TARGET", "both")   # both | raw_only | polished_only
    TRANSCRIBE_LAYER_A_MAX_CHARS = 600     # 06 §8: طبقة A (التفريغ) قصيرة وثابتة دائماً — اختبار يحرسها
    # الرسالتان (07 §1): dual (افتراضي) | raw_only | polished_only — محفوظ في settings.json
    DELIVERY_MODE_DEFAULT = os.environ.get("DELIVERY_MODE", "dual")
    DEFAULT_ROLE = os.environ.get("DEFAULT_ROLE", "general")
    # المساعد النصي (02 §1 عمود 3): Lite مسموح **نصياً فقط** (تنظيم/تسمية/أدوار) — ممنوع للتفريغ (اختبار يمنع التقاطع)
    TEXT_ASSIST_MODEL = os.environ.get("TEXT_ASSIST_MODEL", "gemini-3.5-flash-lite")
    TEXT_ASSIST_THINKING_BUDGET = int(os.environ.get("TEXT_ASSIST_THINKING_BUDGET", "2048"))   # أقصى تفكير (قرار المالك)
    TEXT_ASSIST_TIMEOUT = int(os.environ.get("TEXT_ASSIST_TIMEOUT", "40"))
    TEXT_ASSIST_DAILY_QUOTA = 500
    # سباق مفاتيح فلاش الدقيق بالتوازي (1 = متسلسل؛ 2+ = تشغيل N مفاتيح معاً وأول رد ينجح يُعتمد فوراً)
    TEXT_ASSIST_PARALLEL_KEYS = max(1, min(8, int(os.environ.get("TEXT_ASSIST_PARALLEL_KEYS", "2") or 2)))
    _tapm = os.environ.get("TEXT_ASSIST_PARALLEL_MODE", "random").strip().lower()
    TEXT_ASSIST_PARALLEL_MODE = _tapm if _tapm in ("random", "order") else "random"
    del _tapm
    TEXT_ASSIST_PARALLEL_ALLOW_IN_TESTS = False
    # المزود المحلي لطبقة التنظيم النصي (Pluggable Local Polish Provider)
    _DEFAULT_LOCAL_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".local", "shelby_polish.py")
    LOCAL_POLISH_CMD = os.environ.get("LOCAL_POLISH_CMD", "").strip()
    if not LOCAL_POLISH_CMD and "PYTEST_CURRENT_TEST" not in os.environ and "pytest" not in sys.modules:
        if os.path.isfile(_DEFAULT_LOCAL_SCRIPT):
            LOCAL_POLISH_CMD = f'"{sys.executable}" "{_DEFAULT_LOCAL_SCRIPT}"'
    LOCAL_POLISH_TIMEOUT = float(os.environ.get("LOCAL_POLISH_TIMEOUT", "180.0"))
    LOCAL_LOCK_WAIT_SEC = float(os.environ.get("LOCAL_LOCK_WAIT_SEC", "45.0"))
    # الرسالة التانية (السبك) بس: تستنى دورها قد إيه قبل ما تروح للبديل (T-94). normal = المهلة العامة اللي فوق · long = FINAL_LOCK_WAIT_SEC
    FINAL_QUEUE_WAIT = "long" if os.environ.get("FINAL_QUEUE_WAIT", "normal").strip().lower() == "long" else "normal"
    FINAL_LOCK_WAIT_SEC = float(os.environ.get("FINAL_LOCK_WAIT_SEC", "180"))
    # مزود PixVerse Agent للشات والتنظيم النصي فقط (محلياً في .local/pixverse/ خارج Git والحزم)
    _DEFAULT_PIXVERSE_SCRIPT = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), ".local", "pixverse", "pixverse_polish.py"
    )
    PIXVERSE_POLISH_CMD = os.environ.get("PIXVERSE_POLISH_CMD", "").strip()
    if not PIXVERSE_POLISH_CMD and "PYTEST_CURRENT_TEST" not in os.environ and "pytest" not in sys.modules:
        if os.path.isfile(_DEFAULT_PIXVERSE_SCRIPT):
            PIXVERSE_POLISH_CMD = f'"{sys.executable}" "{_DEFAULT_PIXVERSE_SCRIPT}"'
    PIXVERSE_POLISH_TIMEOUT = float(os.environ.get("PIXVERSE_POLISH_TIMEOUT", "120.0"))
    PIXVERSE_CHAT_MODEL = os.environ.get("PIXVERSE_CHAT_MODEL", "gpt-6.3-astra").strip() or "gpt-6.3-astra"
    PIXVERSE_CHAT_MODELS = (
        "auto-fast",
        "auto-balance",
        "auto-creative",
        "gpt-6.3-astra",
        "gpt-6.2-sol",
        "gpt-6.1-terra",
        "gpt-6-luna",
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "gemini-4-carbon",
        "gemini-4-argon",
        "claude-fable-5-2",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    )
    PIXVERSE_REFRESH_SCRIPT = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), ".local", "pixverse", "pixverse_daily_refresh.py"
    )
    PIXVERSE_ACCOUNTS_FILE = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), ".local", "pixverse", "accounts_pixverse.json"
    )
    PIXVERSE_DAILY_REFRESH_ENABLED = os.environ.get("PIXVERSE_DAILY_REFRESH_ENABLED", "1") not in ("0", "false", "False", "")
    SYNTH_TOTAL_BUDGET_SEC = float(os.environ.get("SYNTH_TOTAL_BUDGET_SEC", "420.0"))
    MIN_SHELBY_EXEC_SEC = float(os.environ.get("MIN_SHELBY_EXEC_SEC", "5.0"))
    SYNTH_PROMPT_MAX_CHARS = int(os.environ.get("SYNTH_PROMPT_MAX_CHARS", "200000"))
    JOB_TEXT_MAX_CHARS = int(os.environ.get("JOB_TEXT_MAX_CHARS", "200000"))
    COMPARE_MODE = os.environ.get("COMPARE_MODE", "synthesizer").strip().lower()   # synthesizer | merged | split | off
    POLISH_FILE_THRESHOLD = 12000          # 07 §4: نص > ~3 رسائل → يُرسل كملف .md + معاينة
    PANEL_PAGE_SIZE = 5

    # ==============================================================
    # المرحلة 4 — الجلسات والتسمية والسياق (مواصفتا 08 و10)
    # ==============================================================
    SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")                 # sessions_index.json + session_<uuid8>.md + current_session.json
    SESSIONS_INDEX_FILE = os.path.join(SESSIONS_DIR, "sessions_index.json")
    CURRENT_SESSION_FILE = os.path.join(SESSIONS_DIR, "current_session.json")
    SESSION_NAME_MAX = 60                  # 08 §3: تنقية الاسم + حد 60 حرفاً (الملف يبقى session_<uuid8>.md)
    SESSION_EXPORT_ZIP_MB = 50             # 08 §2: /export يرسل .zip لو الملف > 50MB
    SMART_TITLE_ENABLED = os.environ.get("SMART_TITLE_ENABLED", "1") not in ("0", "false", "False", "")
    # 0 (افتراضي) = أرسل الخام فوراً ثم احسب العنوان (أسرع ظهوراً 2–5 ث) — الترويسة 🏷️ تظهر على المنظم والأرشيف.
    # 1 = احسب العنوان قبل الخام (الترويسة على رسالة الخام أيضاً) — يكلّف زمن نداء lite واحد.
    SMART_TITLE_BEFORE_RAW = os.environ.get("SMART_TITLE_BEFORE_RAW", "0") not in ("0", "false", "False", "")
    SMART_TITLE_WORDS = 100                # 08 §2: الاقتراح من أول 100 كلمة عبر flash-lite (نصياً)
    # السياق (10 §2): L1 = آخر N فويسات خام من الجلسة النشطة، مقتطعة إلى CONTEXT_MAX_CHARS — داخل طبقة A فقط
    CONTEXT_ENABLED = os.environ.get("CONTEXT_ENABLED", "1") not in ("0", "false", "False", "")
    CONTEXT_LAST_N = 2
    CONTEXT_MAX_CHARS = 800
    CONTEXT_TERMS_MAX = 20                 # L0: الأسماء التقنية التي ظهرت في الجلسة (محلياً بلا AI)
    CONTEXT_ECHO_RATIO = 0.60              # 10 §3: ≥60% من الناتج موجود حرفياً في L1 → "صدى السياق" = strike
    CONTEXT_STRIKES_TO_SIMPLE = 2          # بعد ضربتين → المحاولة التالية بسيطة (بلا L1)
    SIMPLE_MODE_COOLDOWN = 3               # 10 §3: بعد الوصول لضربتين تبدأ الفويسات التالية بسيطة لـ 3 فويسات
    # تكميلي المرحلة 4 (08 §2 / 16 D27): بطاقة الاستئناف تعرض آخر 3 نصوص بلا LLM — RESUME_RECAP=0 لإخفائها
    RESUME_RECAP = os.environ.get("RESUME_RECAP", "1") not in ("0", "false", "False", "")
    TITLE_SUGGESTIONS_N = 3                # 08 §2: «🎲 3 اقتراحات» عند الطلب فقط (3 نداءات flash-lite نصية)
    # 10 §2 L2: ملخص الجلسة التراكمي يُحدَّث كل N فويسات عبر flash-lite ويدخل طبقة B (التنظيم) فقط — أبداً في طبقة A
    SESSION_SUMMARY_EVERY = 5
    SESSION_SUMMARY_MAX_CHARS = 600
    # الربط التلقائي للخيوط الصوتية بدون أوامر (Auto-Connect — P4-02): معزول في SESSIONS_DIR/auto_threads.json
    AUTOTHREAD_ENABLED = os.environ.get("AUTOTHREAD_ENABLED", "1") not in ("0", "false", "False", "")
    AUTOTHREAD_FILE = os.path.join(SESSIONS_DIR, "auto_threads.json")
    THREAD_GAP_SEC = int(os.environ.get("THREAD_GAP_SEC", "900"))
    THREAD_DISCOURSE_GAP_SEC = int(os.environ.get("THREAD_DISCOURSE_GAP_SEC", "300"))
    THREAD_MAX_VOICES = int(os.environ.get("THREAD_MAX_VOICES", "5"))
    THREAD_TAIL_CHARS = int(os.environ.get("THREAD_TAIL_CHARS", "280"))
    THREAD_JOIN_MIN = float(os.environ.get("THREAD_JOIN_MIN", "0.18"))
    THREAD_SPLIT_MAX = float(os.environ.get("THREAD_SPLIT_MAX", "0.08"))
    STICKY_MARGIN = float(os.environ.get("STICKY_MARGIN", "0.06"))
    THREAD_PENDING_TTL_SEC = int(os.environ.get("THREAD_PENDING_TTL_SEC", "1800"))
    FREE_CHAT_ENABLED = os.environ.get("FREE_CHAT_ENABLED", "1") not in ("0", "false", "False", "")
    SMART_PARTNER_ENABLED = os.environ.get("SMART_PARTNER_ENABLED", "1") not in ("0", "false", "False", "")
    AGENT_BRIEF_ENABLED = os.environ.get("AGENT_BRIEF_ENABLED", "1") not in ("0", "false", "False", "")
    AGENT_BRIEF_MAX_CHARS = int(os.environ.get("AGENT_BRIEF_MAX_CHARS", "40000"))     # سقف أمان لرد جامح (لوب) بس، وبيعلى مع الفويس الطويل (3 أضعاف كلامه). اللي تحته بيتقسم رسايل، مابيتقصش
    AGENT_BRIEF_PIXVERSE_TIMEOUT = float(os.environ.get("AGENT_BRIEF_PIXVERSE_TIMEOUT", "180.0"))
    # بتستنى دورها في طابور pixverse أطول من أطول مرحلة بتمسكه (السبك 180ث)، بدل ما تروح لبديل أضعف (T-90)
    AGENT_BRIEF_LOCK_WAIT_SEC = float(os.environ.get("AGENT_BRIEF_LOCK_WAIT_SEC", "200.0"))
    AGENT_BRIEF_CHAIN_DEADLINE_SEC = float(os.environ.get("AGENT_BRIEF_CHAIN_DEADLINE_SEC", "420.0"))
    AGENT_BRIEF_REPLACE_ON_FINAL = os.environ.get("AGENT_BRIEF_REPLACE_ON_FINAL", "1") not in ("0", "false", "False", "")
    AGENT_BRIEF_PARALLEL_FROM_RAW = os.environ.get("AGENT_BRIEF_PARALLEL_FROM_RAW", "1") not in ("0", "false", "False", "")
    LIVE_REPLACE_ON_FINAL = os.environ.get("LIVE_REPLACE_ON_FINAL", "1") not in ("0", "false", "False", "")
    LIVE_REPLACE_ALLOW_IN_TESTS = False
    AGENT_BRIEF_ALLOW_IN_TESTS = False
    # بطاقة صاحب البوت + بطاقة ثابتة لكل مشروع + آخر الرسايل في الرسالة التالتة (memory_cards.py): off = زي ما كانت · on
    _mcm = os.environ.get("MEMORY_CARDS_MODE", "off").strip().lower()
    MEMORY_CARDS_MODE = _mcm if _mcm in ("off", "on") else "off"
    del _mcm
    # أسماء الملفات في الرسالة التالتة: spoken = اللي هو قاله في الفويس بس · all = كلها · off = ولا واحد. المسارات ممنوعة في التلاتة
    _bfn = os.environ.get("BRIEF_FILE_NAMES", "spoken").strip().lower()
    BRIEF_FILE_NAMES = _bfn if _bfn in ("spoken", "all", "off") else "spoken"
    del _bfn
    # مراجعة الذاكرة تكتب مع كل معلومة: المشروع، ومين قالها، وعن مين (T-69). off = زي ما كانت
    MEMORY_FACT_DETAILS_MODE = "on" if os.environ.get("MEMORY_FACT_DETAILS_MODE", "off").strip().lower() == "on" else "off"
    # مع البطاقات: معلومات قديمة عن موضوع الفويس نفسه، حتى لو مالوش بطاقة (T-82). off = زي ما كانت
    MEMORY_RELATED_FACTS = "on" if os.environ.get("MEMORY_RELATED_FACTS", "off").strip().lower() == "on" else "off"
    # جرد البنود المرقمة والمراجعة الذاتية في آخر الرسالتين التانية والتالتة (checklist.py). off = زي ما كانت
    MESSAGE_CHECKLIST = "on" if os.environ.get("MESSAGE_CHECKLIST", "off").strip().lower() == "on" else "off"
    MESSAGE_CHECKLIST_TIMEOUT = float(os.environ.get("MESSAGE_CHECKLIST_TIMEOUT", "25"))
    # الجرد وقالب الرد رسالة رابعة لوحدهم بعد «تجهيز للوكيل» (T-232). 0 = جوه الرسالة التالتة زي ما كانوا
    CHECKLIST_SEPARATE = os.environ.get("CHECKLIST_SEPARATE", "1") not in ("0", "false", "False", "")
    # تذكير تجديد الاستضافة المجانية بزراير (renewal_reminder.py): السؤال بعد كام دقيقة من آخر تجديد. الموقع بيقفل التجديد أول 24 ساعة
    RENEWAL_REMINDER = os.environ.get("RENEWAL_REMINDER", "1") not in ("0", "false", "False", "")
    RENEWAL_EVERY_MIN = int(os.environ.get("RENEWAL_EVERY_MIN", "1500"))
    # تنبيه المواعيد الحرجة اللي في الاقتراحات (deadline_alerts.py)
    DEADLINE_ALERTS = os.environ.get("DEADLINE_ALERTS", "1") not in ("0", "false", "False", "")
    # المراجعة الدورية للبطاقات (memory_council.py): off · review = يعرض ويستنى موافقة · auto = يكتب ومعاه زرار رجوع
    _mco = os.environ.get("MEMORY_COUNCIL_MODE", "off").strip().lower()
    MEMORY_COUNCIL_MODE = _mco if _mco in ("off", "review", "auto") else "off"
    del _mco
    MEMORY_COUNCIL_EVERY = int(os.environ.get("MEMORY_COUNCIL_EVERY", "40"))         # كل كام فويس جديد (أو كل أسبوع)
    MEMORY_COUNCIL_TIMEOUT = float(os.environ.get("MEMORY_COUNCIL_TIMEOUT", "240"))  # لو Fable عدّاها، Astra يحكم مكانه
    WEB_SEARCH_IN_CHAT = os.environ.get("WEB_SEARCH_IN_CHAT", "1") not in ("0", "false", "False", "")

    # لو كل الموديلات وقعت في نفس اللحظة: جولات إضافية محدودة مع انتظار ذكي (min(أقرب فتح, الميزانية))
    TRANSIENT_RETRY_ROUNDS = 2           # إجمالي 3 جولات كحد أقصى
    TRANSIENT_RETRY_BACKOFF = (2, 4)     # حد أدنى للانتظار بين الجولات

    # وضع تفكير gemini-4-hydrogen: الافتراضي "auto" (هجين متوازن MEDIUM ➔ LOW بدون مجازفة HIGH)
    # ويمكن تثبيته يدوياً: LOW | MEDIUM | HIGH | XHIGH | DEFAULT (بدون إرسال thinkingConfig).
    # MODEL_THINKING_LEVEL يظل فاضي افتراضياً للتجاوزات اليدوية/الثابتة فقط.
    HYDROGEN_MEDIUM_MAX_SEC = int(os.environ.get("HYDROGEN_MEDIUM_MAX_SEC", "180"))
    HYDROGEN_MEDIUM_MAX_BYTES = int(os.environ.get("HYDROGEN_MEDIUM_MAX_BYTES", str(1536 * 1024)))
    HYDROGEN_SLOWDOWN_COOLDOWN_SEC = int(os.environ.get("HYDROGEN_SLOWDOWN_COOLDOWN_SEC", "600"))
    MODEL_THINKING_LEVEL = {}
    _h_env = os.environ.get("HYDROGEN_THINKING_LEVEL")
    if _h_env is None or not _h_env.strip():
        HYDROGEN_THINKING_MODE = "auto"
    else:
        _h_raw = _h_env.strip().upper()
        if _h_raw in ("AUTO", "HYBRID", "هجين", "ديناميكي", "تلقائي"):
            HYDROGEN_THINKING_MODE = "auto"
        elif _h_raw in ("DEFAULT", "NONE", "OFF"):
            HYDROGEN_THINKING_MODE = "default"
        elif _h_raw in ("LOW", "MEDIUM", "HIGH", "XHIGH"):
            HYDROGEN_THINKING_MODE = _h_raw.lower()
            MODEL_THINKING_LEVEL["gemini-4-hydrogen"] = _h_raw
        else:
            HYDROGEN_THINKING_MODE = "auto"
        del _h_raw
    del _h_env

    @classmethod
    def apply_hydrogen_thinking(cls, level):
        """يضبط تفكير gemini-4-hydrogen لحظياً ('auto' هجين MEDIUM➔LOW، 'default' بلا thinkingConfig، أو مستوى ثابت)."""
        raw = str(level or "").strip().lower()
        aliases = {
            "hybrid": "auto", "هجين": "auto", "ديناميكي": "auto", "تلقائي": "auto",
            "قوي": "high", "عالي": "high", "وسط": "medium", "متوسط": "medium",
            "منخفض": "low", "سريع": "low", "افتراضي": "default", "عادي": "default",
            "none": "default", "off": "default", "": "auto",
        }
        norm = aliases.get(raw, raw)
        v = norm.upper()
        updated = dict(getattr(cls, "MODEL_THINKING_LEVEL", {}) or {})
        if v in ("LOW", "MEDIUM", "HIGH", "XHIGH"):
            updated["gemini-4-hydrogen"] = v
            cls.HYDROGEN_THINKING_MODE = norm
        elif v == "AUTO":
            updated.pop("gemini-4-hydrogen", None)
            cls.HYDROGEN_THINKING_MODE = "auto"
        else:
            updated.pop("gemini-4-hydrogen", None)
            cls.HYDROGEN_THINKING_MODE = "default"
        cls.MODEL_THINKING_LEVEL = updated
        return cls.HYDROGEN_THINKING_MODE

    # مهلات تليجرام: طلبات قصيرة / تنزيل الملف الصوتي
    TELEGRAM_TIMEOUT = 30
    TELEGRAM_DOWNLOAD_TIMEOUT = 60

    # شفافية تليجرام أثناء التفريغ: تجديد typing (تليجرام تعرضه 5 ث فقط) + رسالة "⏳ لسه شغّال"
    # بعد PROGRESS_AFTER_SECONDS تُحذف تلقائياً عند وصول النتيجة. 0 = فوراً، رقم كبير = لا تُرسل.
    TYPING_REFRESH_SECONDS = 4
    PROGRESS_AFTER_SECONDS = 12
    # (للتوافق مع الكود القديم) أقصى مهلة طلب
    REQUEST_TIMEOUT = GEMINI_READ_TIMEOUT_MAX

    # فترة التهدئة عند 429 بالدقيقة (RPM) لو Google ما رجّعتش retryDelay. 429 اليومي يُقفل حتى تصفير Pacific.
    KEY_COOLDOWN_SECONDS = 60
    # مدة قفل المفتاح المرفوض من Google (400 API key not valid / 401 / 403)
    INVALID_KEY_COOLDOWN_SECONDS = 24 * 3600

    # تليجرام: وضع التنسيق وحد طول الرسالة (الحد الرسمي 4096 — نترك هامشاً للوسوم)
    TELEGRAM_MAX_MSG = 4000
    # عدد عمليات التفريغ المتوازية في البوت
    BOT_WORKERS = int(os.environ.get("BOT_WORKERS", "2"))
    # إشعار على تليجرام عند بدء التشغيل (يفيد لمعرفة إعادة تشغيل الاستضافة)
    NOTIFY_ON_START = os.environ.get("NOTIFY_ON_START", "1") not in ("0", "false", "False", "")
    # Watchdog (03b الطبقة 3): خيط مستقل لا يلمس الشبكة، يفحص كل 10ث (لا 30).
    WATCHDOG_INTERVAL = int(os.environ.get("WATCHDOG_INTERVAL", "10"))

    # ------------------------------------------------------------------
    # شبكة تليجرام والتعافي الذاتي (03b الطبقات 0.5–3) — المرحلة 1a
    # ------------------------------------------------------------------
    # مهلات tuples: (فتح الاتصال، القراءة). القراءة للـ long-poll = TG_POLL_TIMEOUT + TG_READ_MARGIN.
    TG_CONNECT_TIMEOUT = int(os.environ.get("TG_CONNECT_TIMEOUT", "10"))
    TG_POLL_TIMEOUT = int(os.environ.get("TG_POLL_TIMEOUT", "30"))
    TG_READ_MARGIN = int(os.environ.get("TG_READ_MARGIN", "10"))
    # وضع الحذر: بعد أي ReadTimeout يهبط long-poll إلى 10ث لمدة 5 دقائق ثم يعود (اكتشاف أسرع للتجمد).
    TG_POLL_TIMEOUT_CAUTIOUS = int(os.environ.get("TG_POLL_TIMEOUT_CAUTIOUS", "10"))
    CAUTIOUS_MODE_MINUTES = int(os.environ.get("CAUTIOUS_MODE_MINUTES", "5"))
    # TCP keepalive على socket الـ poller (يكشف half-open خلال ~50ث؛ Linux فقط، يُتجاهل بأمان على غيره)
    TCP_KEEPALIVE = os.environ.get("TCP_KEEPALIVE", "1") not in ("0", "false", "False", "")
    # backoff أُسّي لأخطاء الشبكة المتتالية (DNS/ConnectionError) بدل 3ث ثابتة
    NET_BACKOFF = (3, 6, 12, 30)
    # stall للـ poller = poll + margin + STALL_MARGIN (≈55ث عادي، ≈35ث في وضع الحذر)
    STALL_MARGIN = int(os.environ.get("STALL_MARGIN", "15"))
    # سلم التصعيد: L3 وضع الحماية بعد N إعادة poller خلال نافذة؛ L3b short-poll طوارئ دقيقتين
    PROTECT_AFTER_RESTARTS = int(os.environ.get("PROTECT_AFTER_RESTARTS", "3"))
    PROTECT_WINDOW_MINUTES = int(os.environ.get("PROTECT_WINDOW_MINUTES", "10"))
    EMERGENCY_SHORT_POLL_SECONDS = int(os.environ.get("EMERGENCY_SHORT_POLL_SECONDS", "120"))
    EMERGENCY_SHORT_POLL_INTERVAL = 2
    # إيقاف رشيق عند SIGTERM (Pterodactyl): انتظار المهام الجارية ≤ هذه الثواني ثم خروج 0
    SHUTDOWN_GRACE = int(os.environ.get("SHUTDOWN_GRACE", "20"))
    SHUTDOWN_BG_GRACE = float(os.environ.get("SHUTDOWN_BG_GRACE", "10.0"))

    # --- الطبقة 4 (1c): Supervisor/Worker اختياري [قرار-مالك ج3] — SUPERVISED=0 افتراضياً ---
    SUPERVISED = os.environ.get("SUPERVISED", "0").strip() in ("1", "true", "True")
    SUPERVISOR_BACKOFF = (5, 10, 20, 60)            # ثوانٍ بين إعادات الإطلاق بعد crash متتالٍ
    SUPERVISOR_MAX_PER_HOUR = int(os.environ.get("SUPERVISOR_MAX_PER_HOUR", "20"))
    SUPERVISOR_BEAT_MAX = int(os.environ.get("SUPERVISOR_BEAT_MAX", "60"))      # ملف النبض أقدم من هذا = عامل متجمد
    WORKER_BEAT_INTERVAL = int(os.environ.get("WORKER_BEAT_INTERVAL", "5"))   # العامل يلمس state/worker.beat كل 5ث (المشرف يقرأ نفس المتغير)
    WORKER_BEAT_FILE = os.path.join(DATA_DIR, "state", "worker.beat")
    RESTART_REASON_FILE = os.path.join(DATA_DIR, "state", "restart_reason.json")
    EXIT_CODE_RESTART = 3                           # L4: "أعد تشغيلي" (المشرف يعيد فوراً بلا backoff)
    EXIT_AFTER_RESTARTS = int(os.environ.get("EXIT_AFTER_RESTARTS", "6"))      # L4: 6 × L1 خلال النافذة
    EXIT_WINDOW_MINUTES = int(os.environ.get("EXIT_WINDOW_MINUTES", "15"))
    L4_STALL_SECONDS = int(os.environ.get("L4_STALL_SECONDS", "300"))          # أو stall > 5 د رغم L1

    # ------------------------------------------------------------------
    # طابور الفويسات + سجل المهام (03 §2.3/§3، 19 §2) — المرحلة 1b
    # ------------------------------------------------------------------
    # عامل تفريغ واحد = FIFO حقيقي (رفعه لـ 2 يكسر الترتيب ويضاعف ذروة الذاكرة)
    TRANSCRIBE_WORKERS = int(os.environ.get("TRANSCRIBE_WORKERS", "1"))
    QUEUE_MAX = int(os.environ.get("QUEUE_MAX", "50"))
    # [قرار-مالك] المؤجَّل يحجب ما بعده (سياق الفويسات المترابطة)؛ 1 = يتخطى المؤجل ويكمل الجاهز
    QUEUE_SKIP_DEFERRED = os.environ.get("QUEUE_SKIP_DEFERRED", "0") not in ("0", "false", "False", "")
    # فاصل RPM بين مهمتين متتاليتين (لا نضرب Gemini بدفعة 5 فويسات في ثانية واحدة)
    QUEUE_PACING_SEC = float(os.environ.get("QUEUE_PACING_SEC", "2"))
    # إعادة تحميل الملف من تليجرام (فشل التحميل ≠ فشل التفريغ)
    DOWNLOAD_RETRIES = 3
    DOWNLOAD_BACKOFF = (2, 5, 10)
    # قبول الفيديو/video_note للتفريغ (N3) — حد getFile في Bot API = 20MB
    ACCEPT_VIDEO = os.environ.get("ACCEPT_VIDEO", "1") not in ("0", "false", "False", "")
    MAX_FILE_MB = 20
    # سجل المهام (سطر لكل حدث، fsync) — استئناف pending بعد restart (P0) + idempotency بـ file_unique_id
    JOBS_FILE = os.path.join(DATA_DIR, "state", "jobs.ndjson")
    JOBS_RESUME_MAX_AGE_H = int(os.environ.get("JOBS_RESUME_MAX_AGE_H", "20"))   # تليجرام يحتفظ بـ file_id ساعات
    JOBS_DEDUP_HOURS = 24
    JOBS_COMPACT_KEEP = 2000   # عند تجاوز ضعفه يُضغط الملف لآخر هذا العدد من المهام
    # ريأكشن فوري وتدرج الحالات على الفويس (Bot API 7.0+، من القائمة المسموحة فقط؛ ⏳/✅ غير مسموحين)
    REACTION_RECEIVED = "\U0001F440"   # 👀 عند الاستلام وبدء التفريغ
    REACTION_POLISHING = "\u270D"      # ✍️ عند بدء التنظيم الذكي (طبقة B)
    REACTION_DONE = "\U0001F389"       # 🎉 عند اكتمال الإرسال بنجاح
    REACTION_ENABLED = os.environ.get("REACTION_ENABLED", "1") not in ("0", "false", "False", "")
    # /health العميق (G26، 03b §3): يرجع 503 لو أي خيط حيوي لم ينبض خلال هذه المدة.
    # يُحسب افتراضياً من مهلة polling + هامش القراءة + 15 (≈55ث) — لا 90 ولا 120.
    HEALTH_STALE_AFTER = int(os.environ.get("HEALTH_STALE_AFTER", "55"))
    # الخيوط التي يراقبها /health (تُسجَّل عند بدء كل خيط عبر heartbeat.beat). فارغة = لا فحص stale.
    HEALTH_WATCH_THREADS = tuple(t for t in os.environ.get("HEALTH_WATCH_THREADS", "poller").split(",") if t.strip())
    # مستوى السجلات: DEBUG | INFO | WARNING
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

    # --- المرحلة 5 (09 §1–3): سجل CCTV بملفات يومية + حجب الأسرار + احتفاظ دوّار ---
    LOGS_DIR = os.path.join(DATA_DIR, "logs")
    LOG_TO_FILE = os.environ.get("LOG_TO_FILE", "1") not in ("0", "false", "False", "")
    LOG_RETENTION_DAYS = int(os.environ.get("LOG_RETENTION_DAYS", "90"))     # 09 §1: أحدث قرار (90) يغلب
    LOG_TOTAL_MAX_MB = int(os.environ.get("LOG_TOTAL_MAX_MB", "500"))         # السقف الكلي — الأقدم يُحذف أولاً
    LOG_FILE_MAX_MB = 20                                                      # 09 §2: تدوير داخل اليوم عند 20MB
    LOG_TAIL_DEFAULT = 20                                                     # /logs N (افتراضي)
    LOG_ERRORS_TAIL = 50                                                      # /logs errors
    # --- المرحلة 5 (12 §3): الطبيب الذاتي + تقارير الحوادث ---
    INCIDENTS_DIR = os.path.join(DATA_DIR, "incidents")
    INCIDENTS_KEEP = 50                                                       # أقدم التقارير تُحذف بعد هذا العدد
    INCIDENT_FAIL_STREAK = 3                                                  # ≥3 فشل متتالٍ → تقرير
    INCIDENT_COOLDOWN_S = 600                                                 # لا تقريرين لنفس النوع خلال 10 د
    DOCTOR_INTERVAL_MIN = int(os.environ.get("DOCTOR_INTERVAL_MIN", "60"))    # فحص دوري صامت (0 = معطّل)
    DISK_LOW_MB = 200                                                         # ⚠️ لو المساحة الحرة أقل
    PERSIST_PROBE_FILE = os.path.join(DATA_DIR, ".persist_probe")             # 09 §6
    # --- المرحلة 5.1 (09 §2 قناة audit + 09 §5 النسخ التلقائي + 12 §3.1 getMe) ---
    AUDIT_FILE = os.path.join(LOGS_DIR, "audit.log")                          # من فعل ماذا متى — لا يُدوَّر (صغير)
    BACKUPS_DIR = os.path.join(DATA_DIR, "backups")                           # النسخ المحلية (آخر BACKUPS_KEEP فقط)
    BACKUPS_KEEP = 4
    BACKUP_WEEKLY_ENABLED = os.environ.get("BACKUP_WEEKLY_ENABLED", "1") not in ("0", "false", "False", "")
    BACKUP_DAILY_ENABLED = os.environ.get("BACKUP_DAILY_ENABLED", "1") not in ("0", "false", "False", "")     # نسخة محلية كل يوم من غير إرسال (T-242)
    BACKUP_DAILY_KEEP = 3
    BACKUP_MAX_AGE_H = 48                                                     # doctor يحذّر لو آخر نسخة أقدم من كده
    BACKUP_WEEKLY_DAY = os.environ.get("BACKUP_WEEKLY_DAY", "fri")            # mon..sun أو 0..6 أو اسم عربي (الجمعة)
    BACKUP_HOUR = int(os.environ.get("BACKUP_HOUR", "3"))                     # ساعة التنفيذ (توقيت الخادم المحلي)
    BACKUP_SPLIT_MB = 50                                                      # > 50MB → backup_part1.zip… (حد sendDocument)
    BACKUP_STATE_FILE = os.path.join(DATA_DIR, "state", "backup_state.json")  # آخر نسخة تلقائية
    DOCTOR_TG_TIMEOUT = 3                                                     # مهلة getMe في /doctor (ثوانٍ)
    DOCTOR_TG_SLOW_MS = 1500                                                  # ⚠️ لو الاستجابة أبطأ
    # --- المرحلة 6 (11 §1–4): اللوحة التفاعلية + FSM + /set ---
    FSM_TTL_SECONDS = 300                                                     # 11 §3: انتهاء حالة الإدخال تلقائياً
    CALLBACK_DATA_MAX = 64                                                    # 11 §1: حد تليجرام (بايت)
    PANEL_BUTTON_MAX_CHARS = 20                                               # 11 §6: نص الزر ≤ 20 حرفاً
    SET_MY_COMMANDS = os.environ.get("SET_MY_COMMANDS", "1") not in ("0", "false", "False", "")  # 11 §5: تسجيل القائمة عند الإقلاع

    # ------------------------------------------------------------------
    # المرحلة 7 — المساعد التفاعلي (12 §1–§2) وتكافؤ الويب (13 §1 S2/S3/S5، §3)
    # ------------------------------------------------------------------
    ASK_MAX_CONTEXT_CHARS = int(os.environ.get("ASK_MAX_CONTEXT_CHARS", "12000"))   # 12 §1: سياق الجلسة (الأحدث أولاً)
    ASK_FALLBACK_ENTRIES = 10                 # /ask بلا جلسة → آخر N مدخلات من ALL.md
    CHAT_TTL_MIN = int(os.environ.get("CHAT_TTL_MIN", "10"))                        # 12 §1: وضع /chat ينتهي بعد 10 د خمول
    CHAT_HISTORY_TURNS = 6                    # آخر 6 تبادلات تُرفق مع كل سؤال في /chat
    ASK_ANSWER_MAX_CHARS = 3500               # الجواب الأطول يُرسل كملف .md
    # Antigravity عبر Interactions API (12 §2) — نص فقط، معزول في interactions_client.py
    AGENT_NAME = os.environ.get("AGENT_NAME", "antigravity-preview-latest")
    AGENT_TIMEOUT = int(os.environ.get("AGENT_TIMEOUT", "180"))
    AGENT_ENVIRONMENT = "remote"
    PLAN_MAX_INPUT_CHARS = int(os.environ.get("PLAN_MAX_INPUT_CHARS", "200000"))
    PLAN_SYNC_FOR_TESTS = False               # الاختبارات فقط: تنفيذ /plan في نفس الخيط
    FEATURE_PLAN = os.environ.get("FEATURE_PLAN", "1") not in ("0", "false", "False", "")   # 13 §5: علم ميزة
    # الويب (13 §1): rate limit بالـ IP على /api/transcribe · توكن عبر cookie HttpOnly بعد ?token= مرة واحدة
    WEB_RATE_LIMIT_PER_MIN = int(os.environ.get("WEB_RATE_LIMIT_PER_MIN", "30"))
    WEB_ADD_KEY_RATE_LIMIT_PER_MIN = int(os.environ.get("WEB_ADD_KEY_RATE_LIMIT_PER_MIN", "20"))
    WEB_ADD_KEY_MAX_BYTES = int(os.environ.get("WEB_ADD_KEY_MAX_BYTES", str(64 * 1024)))
    WEB_SOCKET_TIMEOUT = float(os.environ.get("WEB_SOCKET_TIMEOUT", "30.0"))
    WEB_COOKIE_NAME = "web_access"
    WEB_POLISH = os.environ.get("WEB_POLISH", "1") not in ("0", "false", "False", "")       # 13 §3: الويب يمر بالتنظيم أيضاً

    # المستخدم المصرح له في تليجرام (حماية البوت من التطفل).
    # فاضي = البوت يرفض الجميع حتى تضبط TELEGRAM_CHAT_ID في البيئة أو .env
    DEFAULT_CHAT_ID = ""

    # مسار تسجيلات الصوت الافتراضي للكمبيوتر (يُحدد عبر RECORDINGS_DIR في .env)
    DEFAULT_RECORDINGS_DIR = os.environ.get("RECORDINGS_DIR", "")

    # مراقب نماذج Gemini الجديدة (Google AI Studio فقط — بدون OpenRouter أو Groq)
    MODEL_WATCHER_ENABLED = os.environ.get("MODEL_WATCHER_ENABLED", "1") not in ("0", "false", "False", "")
    MODEL_WATCHER_STATE_FILE = os.path.join(DATA_DIR, "state", "model_watcher.json")
    MODEL_WATCHER_INTERVAL_MIN = max(1, int(os.environ.get("MODEL_WATCHER_INTERVAL_MIN", "30") or 30))
    MODEL_WATCHER_REMIND_SECONDS = max(60, int(os.environ.get("MODEL_WATCHER_REMIND_SECONDS", "3600") or 3600))
    MODEL_WATCHER_MAX_HOURS = max(1, int(os.environ.get("MODEL_WATCHER_MAX_HOURS", "72") or 72))

    # بوابة الصمت المحلية قبل Gemini (Silero VAD عبر ONNX — fail-open تلقائياً عند غياب onnxruntime/numpy/ffmpeg)
    VAD_GATE_ENABLED = os.environ.get("VAD_GATE_ENABLED", "1") not in ("0", "false", "False", "")
    VAD_MODEL_FILE = os.environ.get("VAD_MODEL_FILE", "").strip() or os.path.join(_SCRIPT_DIR, "models", "silero_vad.onnx")
    VAD_THRESHOLD = float(os.environ.get("VAD_THRESHOLD", "0.35"))
    VAD_MIN_SPEECH_MS = float(os.environ.get("VAD_MIN_SPEECH_MS", "450.0"))
    VAD_ALLOW_IN_TESTS = False                # للاختبارات المخصّصة فقط (مثل PLAN_SYNC_FOR_TESTS)
