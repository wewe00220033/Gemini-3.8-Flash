# 🛑 تقرير حادثة رفض `Gemini 4 Carbon` (`SandboxToolGuard` / `sandbox_hijack`)

- **تاريخ الحادثة:** `2026-12-19` (`10:00:21` – `10:01:19 +02:00`)
- **المشروع المُستدعي:** `c:\Users\USER\Downloads\111\منظومة_التفريغ_الصوتي_الذكي_Gemini` (فرع `A-test`)
- **الموديل الفعلي:** `useai/gateway-gemini-4-carbon`
- **الجسر والمزوّد الفعلي (تنبيه مهم!):**
  - **حدثت المشكلة على `useai` (`useai-opencode-bridge`، بورت `8021`)** — المسار: `D:\SMS\.Open-Code-Use.ai_AI\useai_opencode_bridge.py`
  - **وليس** على `litellm8030` (`D:\SMS\.Open-Code-Lite-LLM-Proxy`، بورت `8030`) — أُرفقت نسخة من التقرير هناك أيضاً للعلم فقط حتى لا تُضيّع جلسة `LiteLLM Proxy` وقتها في فحص البورت `8030`.

---

## 1. الدليل المباشر من سجل الحوادث

- **مصدر السجل:** `D:\SMS\.Open-Code-Use.ai_AI\useai_incidents.jsonl` (السطور `5553`، `5554`، `5555`)
- **الفئة:** `sandbox_hijack`
- **نص المشكلة المسجل حرفياً:**
  - `2026-12-19T10:00:21.021659+02:00` — `النموذج شغّل أداة سحابية داخلية (BASH,tool-input-delta,tool-input-delta) على حاوية فارغة بدل OpenCode` (`outcome: "blocked"`)
  - `2026-12-19T10:00:53.726565+02:00` — نفس الحدث (`outcome: "blocked"`)
  - `2026-12-19T10:01:19.956287+02:00` — نفس الحدث (`outcome: "blocked"`)
- **رسالة الخطأ التي وصلت لـ OpenCode CLI:**
  ```text
  Error: شغّل النموذج أداة سحابية داخلية على حاوية Linux فارغة (tool-BASH) بدلاً من أدوات OpenCode المحلية — تم رفض الرد المضلل (SandboxToolGuard). [content_policy: sandbox_hijack]
  ```

---

## 2. السبب المتوقع وكيفية إعادة الإنتاج

- **السبب:** عند طلب مراجعة مستودع محلي عبر `opencode-cli.exe` (`--agent plan`) مع وجود برومبت يطلب قراءة/فحص ملفات المشروع، اختار موديل `useai/gateway-gemini-4-carbon` استدعاء أداة `tool-BASH` السحابية الداخلية الخاصة ببيئة Use.ai (على حاوية Linux فارغة لا ترى ملفات ويندوز المحلية) بدلاً من استخدام أدوات OpenCode المحلية (`Read` / `Grep` / `Glob`). قام حارس الجسر `SandboxToolGuard` بصدّ الرد المضلل بنجاح (`3` محاولات متتالية).
- **مقارنة مع باقي الموديلات الأربعة في نفس اللحظة ونفس البرومبت:**
  - `litellm8030/openai/gpt-6.3-astra-thinking` (`:8030`) ➔ قرأ الملفات محلياً وأكمل بنجاح.
  - `useai/gateway-claude-opus-5-5` (`:8021`) ➔ قرأ الملفات محلياً وأكمل بنجاح.
  - `useai/gateway-claude-fable-5-2` (`:8021`) ➔ قرأ الملفات محلياً (وتعثر لاحقاً في `ChainBudget` ثم استُكمل بـ `--session`).
  - `useai/gateway-gemini-4-carbon` (`:8021`) ➔ **حاول `tool-BASH` السحابي فتم حظره `3` مرات.**

---

## 3. الحل المؤقت الذي نجح معنا (Workaround)

- تمرير محتوى الكود/الخطة **مضمّناً (inline أو عبر `--file`)** في الرسالة مع تعليم صريح بعدم تشغيل أي `bash` أو أدوات سحابية — عندها حلّل `useai/gateway-gemini-4-carbon` الكود الفعلي بنجاح وأرجع المراجعة في **`~31` ثانية**.

---

## 4. ما يُقترح مراجعته في جلسة `useai-opencode-bridge` (`D:\SMS\.Open-Code-Use.ai_AI`)

1. التحقق من التعليمات المحقونة (`system prompt` / `tool bridge instructions`) المرسلة خصيصاً لموديل `gateway-gemini-4-carbon` لمنع استدعاء `tool-BASH` السحابية عند توفر أدوات OpenCode المحلية.
2. في مسار الإنقاذ عند `SandboxToolGuard`: بدلاً من إعادة نفس المحاولة `3` مرات بنفس البرومبت (استهلاك وقت وحسابات)، حقن تذكير حاسم في retry الأولى: «ممنوع `tool-BASH` السحابي — استخدم أدوات OpenCode المحلية أو حلّل النص المعطى مباشرة».
3. توضيح واضح في رسالة الخطأ أن البلوك صادر من جسر `useai:8021` وليس من `litellm8030:8030`.
