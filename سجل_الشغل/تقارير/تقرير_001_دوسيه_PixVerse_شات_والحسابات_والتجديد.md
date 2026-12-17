# 🎬 تقرير 001 — دوسيه PixVerse (الشات، الحسابات، التبريد، والتجديد اليومي)

- **تاريخ التجميع:** `2026-12-17`
- **مرجع المصدر الأصلي:** [D:\SMS\.Open-Code-Pix-Verse-AI](file:///D:/SMS/.Open-Code-Pix-Verse-AI) و[سجل الشغل الأصلي هناك](file:///D:/SMS/.Open-Code-Pix-Verse-AI/%D8%B3%D8%AC%D9%84%20%D8%A7%D9%84%D8%B4%D8%BA%D9%84/00_%D8%A7%D9%84%D9%81%D9%87%D8%B1%D8%B3_%D9%88%D8%A7%D9%84%D8%AD%D8%A7%D9%84%D8%A9.md) *(لصور/فيديو/OpenCode)*
- **النسخة التنفيذية المعزولة في هذا المشروع:** `.local/pixverse/` *(خارج Git وحزم النشر لحماية الحسابات)*

> 🔒 **قاعدة أمان:** هذا الدوسيه موثق تقنياً بالكامل **بلا أي أسماء حسابات أو كلمات مرور أو إيميلات أو مفاتيح أو توكنات**.

---

## 1. نطاق الدمج في منظومة التفريغ الصوتي

المسار في `D:\SMS\.Open-Code-Pix-Verse-AI` يضم فيديو وصوراً وموسيقى وكوبري OpenCode؛ أما هنا تم استخلاص **وظيفة شات Agent + إدارة الحسابات + التجديد اليومي فقط** داخل `.local/pixverse/`:
1. `.local/pixverse/pixverse_account_pool.py` — بوابة Pure HTTP (`/login`, `/user/credits`) بدون كابتشا أو صور أو فيديو أو OSS.
2. `.local/pixverse/pixverse_polish.py` — مشغّل `stdin_delimited` للسبك والتنظيم النصي عبر الـ 15 موديل شات الرسمية (`SUPPORTED_CHAT_MODELS`).
3. `.local/pixverse/pixverse_daily_refresh.py` — عامل التجديد اليومي في الخلفية (`--daemon` من `main.py`).
4. `.local/pixverse/accounts_pixverse.json` — نسخة محلية لـ `136` حساباً (`55` برصيد مخبأ إجمالي `3,792` كريديت قبل أول اختبار حي).

---

## 2. موديلات شات Agent الـ 15 المدعومة (`SUPPORTED_CHAT_MODELS`)

- **التوجيه الذكي التلقائي (`selection_mode="auto"`):** `auto-fast`، `auto-balance`، `auto-creative`.
- **OpenAI:** `gpt-6.3-astra` *(الافتراضي في `PIXVERSE_CHAT_MODEL`)*، `gpt-6.2-sol`، `gpt-6.1-terra`، `gpt-6-luna`.
- **Google:** `gemini-4-neon`، `gemini-4-hydrogen`، `gemini-4-carbon`، `gemini-4-argon`.
- **Anthropic:** `claude-fable-5-2`، `claude-opus-5-5`، `claude-sonnet-5-5`، `claude-haiku-5-5`.
- **ملاحظة بروتوكول مهمة:** مفاتيح `Open Platform` (`API-KEY`) مخصصة للفيديو/الصور فقط وترفضها نقاط `creative_platform` بكود `ErrCode 10003` أو `HTTP 404`؛ شات Agent يعمل حصراً عبر `JWT` في هيدر `token`.

---

## 3. قواعد الحسابات والكوتا والتبريد التلقائي حتى 02:00 صباحاً

- **توقيت التجديد الرسمي:** تتجدد الـ **`30` كريديت اليومية** يومياً عند **`00:00 UTC`** (**`02:00` صباحاً بتوقيت القاهرة شتاءً / `03:00` ص صيفاً**)، ولا يتراكم الرصيد اليومي لليوم التالي.
- **تكلفة الرسالة الواحدة (دليل فاتورة السيرفر في الاختبار الحي):**
  - في تجربتنا الحية الوحيدة على `gpt-6.3-astra`: زمن التنفيذ **`10.2 ث`**، استهلك الطلب `83,961` input tokens (`14,200` cached) + `96` output tokens (`call_count: 2`) بفاتورة خادم `llm_billable_credits: 228`، فخصم `30` كريديت يومية كاملة من الحساب (`remaining=0`) ومع ذلك **أكمل الطلب بنجاح (`status: completed`)**.
  - **القاعدة العملية:** **كل طلب سبك في شات Agent = استهلاك حساب واحد يومياً** (أو رسالة من رصيده)، ثم يتحول الحساب للتبريد فورياً.
- **آلية التبريد الذاتي (`cooldown_until_utc`) في `.local/pixverse/`:**
  - فور استهلاك الحساب (وصول `remaining <= 0`) أو رجوع `ErrCode 500043`، يُحفظ ذرياً في `accounts_pixverse.json` حقل `cooldown_until_utc` مضبوطاً على **أقرب `00:05 UTC` قادم** (أي بعد تجديد `02:00 ص` القاهرة بـ 5 دقائق أمان).
  - الدالة `pick_chat_accounts_order()` تستبعد أي حساب داخل فترة التبريد، وتبدأ بصرف الحسابات ذات الرصيد اليومي (`last_credit_daily >= 10`) قبل المساس برصيد الباقات الدائم؛ وبمجرد تجاوز `00:05 UTC` يُرفع التبريد تلقائياً ويعود الحساب للاختيار وفحص الرصيد المتجدد.

---

## 4. عامل التجديد اليومي بالخلفية (`pixverse_daily_refresh.py`)

- يطلقها [main.py](../../main.py) تلقائياً (`Runtime.start_pixverse_refresh()`) بوضع `--daemon` وتغلق برشاقة عند `Runtime.shutdown()`.
- **ضوابط الأمان ومكافحة التكرار:**
  - نافذة يومية عشوائية جديدة كل يوم (افتراضياً `02:05 – 05:30` صباحاً محلياً عبر `PIXVERSE_REFRESH_WINDOW_START` / `PIXVERSE_REFRESH_WINDOW_END`).
  - خلط ترتيب الحسابات عشوائياً في كل دورة + تأخير عشوائي بين الحسابات (`10–100` ثانية).
  - **تبريد أحمر تلقائي:** عند فشل حسابين متتاليين (شبكة/حظر)، يتوقف `10–15` دقيقة (`600–900` ثانية) ثم يستأنف.
  - قفل PID ذري (`state/daily_refresh.lock`) لمنع تداخل عمليتين + حفظ التقدم بعد كل حساب (`state/daily_refresh_state.json`) + حذف تلقائي للسجلات والحالات الأقدم من `30` يوماً (`logs/`).

---

## 5. كتالوج الأعطال والحلول المؤكدة (`ErrCode` + بث SSE + المنظومة)

- **`ErrCode 10005` (`account has been logged in elsewhere`):** طرد جلسة لأن نفس الحساب دخل من متصفح أو جهاز ثانٍ.
  - **الحل:** استخدام `jwt_token` المخبأ أولاً بدون `/login` متكرر وحفظ التوكن الجديد ذرياً؛ وعند تشغيل البوت على جهازك وBot-Hosting في الوقت نفسه يجب تقسيم الحسابات بين البيئتين.
- **`ErrCode 10003` (`user is not login`) أو `HTTP 401/403` على الشات:** توكن منتهٍ ← يجدد آلياً مرة واحدة عبر `/creative_platform/login` بالـ `username` ثم `email`.
- **`ErrCode 500043` (`All Credits have been used up`):** نفاد الرصيد ← تصفير الكاش + ضبط `cooldown_until_utc` حتى `00:05 UTC` + الانتقال تلقائياً للحساب التالي (حتى 4 محاولات في الطلب).
- **`ErrCode 500200` (`User does not exist`):** اسم/كلمة سر غير مسجلة ← اضبط `"active": false` للحساب.
- **نقص مطلع الرد في بث SSE الأول (تم حله في `.local/pixverse/pixverse_polish.py`):**
  - ظهر في الاختبار الحي الأول عودة السطر الأخير فقط (`4. ...`) لوجود `while not final_text` التي تخطّت الاستعلام من `/messages`، ولأن حقل المعرّف في مصفوفة `runs` هو `run_id` لا `id`. تم الإصلاح بالتحقق الإلزامي عبر `GET /sessions/{id}/messages` وتنظيف BOM `\ufeff` (مثبّت باختبار `test_pixverse_polish_messages_overrides_partial_sse`).

---

## 6. بنية خط التنظيم المتكاملة في هذا المشروع (مرحلتان + سباق مفاتيح)

- **المرحلة 1 — `proposers` ([pipeline.example.json](../../pipeline.example.json) + [text_assist.py](../../text_assist.py)):**
  - تستدعي **`فلاش دقيق`** (`gemini-3.5-flash-lite`, `temperature: 0.2`) **منفرداً** بسباق **`N` مفاتيح بالتوازي** (`TEXT_ASSIST_PARALLEL_KEYS=2` افتراضياً؛ مرن من `1` إلى `8` عبر البيئة أو `/set flash_parallel_count`, وبوضع `random` أو `order` عبر `TEXT_ASSIST_PARALLEL_MODE` / `/set flash_parallel_mode`) بحيث يكسب **أول مفتاح يرد بنجاح** بأجزاء من الثانية لتجاوز تعليق `503`.
  - إذا فشل `فلاش دقيق` كله، لا توجد عليه مرحلة احتياطية إضافية داخل المرحلة 1؛ ينتقل [delivery.py](../../delivery.py) مباشرة إلى المرحلة 2 على النص الخام.
- **المرحلة 2 — `final`:**
  - تأخذ **كل مدخلات السياق** (الخام + مسودة `فلاش دقيق` إن نجحت + الذاكرة + القاموس) وتنفّذ السلسلة المتعاقبة:
    1. **`سبك فيرس`** (`pixverse`) كأولوية رئيسية.
    2. لو فشل/نفدت الحسابات ➔ احتياطي **`سبك شلبي`** (`shelby`).
    3. لو فشل ➔ احتياطي **`سبك فلاش`** (`flash_lite`).
- **تفعيل Bot-Hosting:** ضبط `PIPELINE_FILE=/home/container/pipeline.example.json` في **Environment** + رفع `.local/pixverse/` داخل `/home/container/.local/pixverse/` + `Restart`.
