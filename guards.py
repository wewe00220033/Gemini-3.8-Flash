# -*- coding: utf-8 -*-
"""
guards.py — صمامات الأمان والحراس الحتمية لمنظومة التنظيم والسبك (T6c — DEC-P2-08/09).
"""

import difflib
import re
from typing import List, Optional, Any, Iterable

_HINDI_TO_ARABIC = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_NUM_RE = re.compile(r"\d+")
_LATIN_RE = re.compile(r"[A-Za-z]{2,}")
_LEGACY_SPEAKER_RE = re.compile(r"(?m)^\s*((?:المتكلم|Speaker)\s*\d+:)")
_AR_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0640]")


def normalize_digits(text: str) -> str:
    """تحويل الأرقام المشرقية/الهندية (٠-٩) إلى أرقام عربية قياسية (0-9)."""
    return (text or "").translate(_HINDI_TO_ARABIC)


def extract_numbers(text: str) -> set:
    """استخراج كافة الأرقام بعد تطبيع الأرقام الهندية."""
    norm = normalize_digits(text)
    return set(_NUM_RE.findall(norm))


def extract_latin_words(text: str) -> set:
    """استخراج الكلمات اللاتينية بطول حرفين على الأقل (حساسة لحالة الأحرف وموحدة بصيغة lower)."""
    if not text:
        return set()
    return {w.lower() for w in _LATIN_RE.findall(text)}


def numbers_latin_subset_check(
    golden_text: str,
    raw_text: str,
    drafts: Optional[List[Any]] = None,
    glossary: Optional[Any] = None,
) -> List[str]:
    """
    يفحص أن الأرقام والكلمات اللاتينية الواردة في النسخة الذهبية هي مجموعة جزئية (Subset)
    من المصادر الموثوقة: (الخام ∪ كل المسودات ∪ بدائل القاموس).
    يرجع قائمة بالعناصر المستحدثة (الهلوسة المحتملة).
    """
    if not golden_text:
        return []

    # 1. تجميع المصادر الموثوقة
    source_texts = [raw_text or ""]
    if drafts:
        for d in drafts:
            if isinstance(d, tuple) and len(d) >= 2:
                source_texts.append(str(d[1] or ""))
            elif isinstance(d, str):
                source_texts.append(d)

    # إضافة مصطلحات القاموس كأصل مشروع
    if glossary is not None:
        ents_getter = getattr(glossary, "entries", None)
        ents = ents_getter() if callable(ents_getter) else (ents_getter or getattr(glossary, "terms", None) or [])
        if isinstance(ents, list):
            for item in ents:
                if isinstance(item, dict):
                    if item.get("status") == "confirmed" or "status" not in item:
                        source_texts.append(str(item.get("replacement") or item.get("term") or ""))
                elif isinstance(item, str):
                    source_texts.append(item)
        elif isinstance(ents, dict):
            for k, v in ents.items():
                source_texts.append(str(k))
                source_texts.append(str(v))

    # 2. استخراج الأرقام من المصادر ومن الذهبية
    source_numbers = set()
    for st in source_texts:
        source_numbers.update(extract_numbers(st))

    golden_numbers = extract_numbers(golden_text)

    # 3. استخراج الكلمات اللاتينية من المصادر ومن الذهبية
    source_latin = set()
    for st in source_texts:
        source_latin.update(extract_latin_words(st))

    golden_latin_raw = _LATIN_RE.findall(golden_text)

    unexpected = []
    seen = set()
    # فحص الأرقام المستحدثة
    for num in sorted(golden_numbers):
        if num not in source_numbers and num not in seen:
            unexpected.append(num)
            seen.add(num)

    # فحص الكلمات اللاتينية المستحدثة
    for word in golden_latin_raw:
        w_lower = word.lower()
        if w_lower not in source_latin and w_lower not in seen:
            unexpected.append(word)
            seen.add(w_lower)

    return unexpected


def _tri_grams(text: str) -> List[tuple]:
    """يستخرج ثلاثيات الكلمات مع إزالة التشكيل والتطويل أولاً منعاً لتقسيم الكلمات العربية المشكّلة."""
    clean = _AR_DIACRITICS_RE.sub("", text or "")
    words = re.sub(r"[^\w\s]", " ", clean).split()
    if len(words) < 3:
        return []
    return [tuple(words[i : i + 3]) for i in range(len(words) - 2)]


def context_echo_ratio(output_text: str, context_text: str) -> float:
    """
    يحسب نسبة صدى السياق: نسبة ثلاثيات الكلمات (tri-grams) من الناتج الموجودة في السياق (DEC-P2-03/08).
    نصوص قصيرة جداً (< 6 كلمات ناتج أو < 3 كلمات سياق) ترجع 0.0 لتجنب الإنذارات الكاذبة.
    """
    if not output_text or not context_text:
        return 0.0
    tris = _tri_grams(output_text)
    ctx_list = _tri_grams(context_text)
    if len(tris) < 4 or not ctx_list:  # < 6 كلمات = < 4 ثلاثيات
        return 0.0
    ctx_tri = set(ctx_list)
    hit = sum(1 for t in tris if t in ctx_tri)
    return hit / len(tris)


def context_leak_ratio(output_text: str, context_text: str, raw_text: str = "") -> float:
    """
    يحسب نسبة التسرب الحقيقية من السياق فقط: ثلاثيات الناتج الموجودة في السياق **وغير الموجودة في الخام الحالي**.
    يمنع معاقبة التكرار المشروع الذي نطقه المالك فعلاً في التسجيل الجديد (P0 — ملف 23).
    """
    if not output_text or not context_text:
        return 0.0
    tris = _tri_grams(output_text)
    ctx_list = _tri_grams(context_text)
    if len(tris) < 4 or not ctx_list:
        return 0.0
    ctx_tri = set(ctx_list)
    raw_tri = set(_tri_grams(raw_text)) if raw_text else set()
    leaked = sum(1 for t in tris if t in ctx_tri and t not in raw_tri)
    return leaked / len(tris)


def is_context_echo(output_text: str, context_text: str, ratio: float) -> bool:
    """
    يفحص ما إذا كان الناتج يمثل صدى للسياق بنسبة تتجاوز العتبة ratio الممررة صراحة من المستدعي (DEC-P2-03/08).
    دالة نقية 100% بلا استيرادات داخلية وبلا ثوابت جامدة.
    """
    return context_echo_ratio(output_text, context_text) >= float(ratio)


def strip_single_speaker(text: str, tag_regex: str = r"^🗣️(\d+):") -> str:
    """
    إذا كان عدد وسوم المتكلمين الفريدة في النص <= 1: يجرد جميع وسوم المتكلم من بدايات الأسطر (T9 — DEC-P2-01).
    إذا كان النص متعدد المتكلمين (>= 2): يترك النص كما هو دون أي تغيير.
    يدعم وسوم نمط tag_regex والوسوم التقليدية (المتكلم 1: / Speaker 1:).
    دالة نقية 100% بدون استيرادات خارجية.
    """
    if not text:
        return text or ""
    try:
        pattern = re.compile(tag_regex, re.MULTILINE)
    except re.error:
        pattern = re.compile(r"^🗣️(\d+):", re.MULTILINE)

    matches = pattern.findall(text)
    if matches:
        unique_speakers = set(matches)
        if len(unique_speakers) <= 1:
            strip_pattern = re.compile(rf"(?m){pattern.pattern}\s*")
            text = strip_pattern.sub("", text)
        # KI-02 (P3-02): عند حضور وسوم 🗣️ يتم تجريد وسوم legacy دائماً بغض النظر عن عددها
        if _LEGACY_SPEAKER_RE.search(text):
            text = _LEGACY_SPEAKER_RE.sub("", text)
    else:
        legacy_matches = _LEGACY_SPEAKER_RE.findall(text)
        if legacy_matches:
            unique_legacy = set(m.strip() for m in legacy_matches)
            if len(unique_legacy) <= 1:
                text = _LEGACY_SPEAKER_RE.sub("", text)

    return text


def forbid_new_speaker_tags(golden_text: str, raw_text: str, tag_regex: str = r"^🗣️(\d+):") -> List[str]:
    """
    يتحقق من أن وسوم المتكلمين في النسخة الذهبية مجموعة جزئية من وسوم الخام (T9 — DEC-P2-01).
    يرصد أيضاً الوسوم التقليدية (المتكلم 1: / Speaker 1:) لو استُحدثت في الذهبية (T9-fix2).
    يرجع قائمة بالوسوم الجديدة غير المصرح بها (إن وُجدت).
    دالة نقية 100% بدون استيرادات خارجية.
    """
    if not golden_text or not raw_text:
        return []

    try:
        pattern = re.compile(tag_regex, re.MULTILINE)
    except re.error:
        pattern = re.compile(r"^🗣️(\d+):", re.MULTILINE)

    raw_tags = set(pattern.findall(raw_text))
    golden_tags = set(pattern.findall(golden_text))

    new_tags = golden_tags - raw_tags
    formatted = []
    for t in sorted(new_tags):
        s = str(t)
        if s.startswith("🗣️"):
            formatted.append(s)
        else:
            formatted.append(f"🗣️{s}:")

    # رصد الوسوم التقليدية المستحدثة التي لم ترد في الخام
    raw_legacy = set(m.strip() for m in _LEGACY_SPEAKER_RE.findall(raw_text))
    golden_legacy = set(m.strip() for m in _LEGACY_SPEAKER_RE.findall(golden_text))
    new_legacy = golden_legacy - raw_legacy
    for lt in sorted(new_legacy):
        if lt not in formatted:
            formatted.append(lt)

    return formatted


def text_similarity_ratio(text1: str, text2: str) -> float:
    """
    يحسب نسبة التشابه بين نصين (0.0 إلى 1.0) باستخدام difflib.SequenceMatcher.
    دالة نقية 100% (T9-fix2 — DEC-P2-08/09).
    """
    if not text1 or not text2:
        return 0.0
    t1 = " ".join(str(text1).strip().split())
    t2 = " ".join(str(text2).strip().split())
    if t1 == t2:
        return 1.0
    return difflib.SequenceMatcher(None, t1, t2).ratio()


def is_duplicate_draft(text: str, existing_texts: Iterable[str], threshold: float = 0.98) -> bool:
    """
    يتحقق مما إذا كان النص مطابقاً أو شديد الشبه بنسبة >= threshold بأي من النصوص السابقة (T9-fix2).
    دالة نقية 100%.
    """
    if not text or not existing_texts or float(threshold) <= 0.0:
        return False
    thresh = float(threshold)
    for prev in existing_texts:
        if prev and text_similarity_ratio(text, prev) >= thresh:
            return True
    return False


def annotations_to_tagged_text(text: str, annotations: list, tag_fmt: str = "🗣️{n}:") -> str:
    """
    يحوّل نص التفريغ وقائمة annotations المتحدثين (من Interactions API) إلى نص موسوم بـ 🗣️N: (T9-A — DEC-P2-01).
    - يرتب annotations زمنياً حسب start_index.
    - يرقم المتحدثين فريداً بحسب أسبقية أول ظهور (spk:0 -> 🗣️1:, spk:1 -> 🗣️2:).
    - إذا كان إجمالي المتحدثين الفريدين <= 1: يعيد النص الأصلي مجرداً دون أي وسوم (حفاظاً على نقاء المونولوج strip_if_single).
    - يدمج المقاطع المتتالية لنفس المتحدث تحت نفس الوسم، مع الحفاظ التام على الفجوات البينية.
    دالة نقية 100% بدون أي استيرادات خارجية أو آثار جانبية.
    """
    if not text:
        return ""
    if not annotations:
        return text

    valid_ann = []
    for a in annotations:
        if isinstance(a, dict) and "speaker" in a and "start_index" in a and "end_index" in a:
            valid_ann.append(a)

    if not valid_ann:
        return text

    # ترتيب حسب start_index لضمان التسلسل الزمني حتى لو الرد جاء غير مرتب
    valid_ann.sort(key=lambda x: int(x.get("start_index", 0)))

    # حصر وترقيم المتحدثين الفريدين بترتيب أول ظهور
    unique_speakers = []
    speaker_map = {}
    for a in valid_ann:
        spk = str(a.get("speaker"))
        if spk not in speaker_map:
            unique_speakers.append(spk)
            speaker_map[spk] = len(unique_speakers)  # 1-indexed

    # لو كل المقاطع لمتحدث واحد فقط -> مونولوج -> نص نظيف تماماً بلا أي وسوم
    if len(unique_speakers) <= 1:
        return text

    # تجميع المقاطع المتتالية لنفس المتحدث
    blocks = []
    curr_spk = None
    curr_pieces = []
    last_end = 0

    for a in valid_ann:
        s_idx = int(a.get("start_index", 0))
        e_idx = int(a.get("end_index", 0))
        spk = str(a.get("speaker"))

        gap = ""
        if s_idx > last_end:
            gap = text[last_end:s_idx]

        segment_text = text[s_idx:e_idx] if e_idx <= len(text) else (a.get("text") or "")
        last_end = max(last_end, e_idx)

        if spk == curr_spk:
            if gap:
                curr_pieces.append(gap)
            curr_pieces.append(segment_text)
        else:
            if curr_spk is not None:
                if gap.strip():
                    curr_pieces.append(gap)
                blocks.append((curr_spk, "".join(curr_pieces).strip()))
            curr_spk = spk
            curr_pieces = []
            if gap and not blocks:
                curr_pieces.append(gap)
            curr_pieces.append(segment_text)

    if curr_spk is not None and curr_pieces:
        if last_end < len(text):
            curr_pieces.append(text[last_end:])
        blocks.append((curr_spk, "".join(curr_pieces).strip()))

    lines = []
    for spk, blk_text in blocks:
        blk_text = blk_text.strip()
        if not blk_text:
            continue
        spk_num = speaker_map[spk]
        tag = tag_fmt.format(n=spk_num)
        lines.append(f"{tag} {blk_text}")

    return "\n".join(lines)


_REFUSAL_STRONG_RE = re.compile(
    r"(?:"
    r"مش\s+قادر\s+(?:أ|ا)ساعدك|"
    r"لا\s+أستطيع\s+(?:المساعدة|تنفيذ\s+هذا|تلبية\s+هذا|الإجابة)|"
    r"لا\s+يمكنني\s+(?:المساعدة|تنفيذ\s+هذا|تلبية\s+هذا|الإجابة)|"
    r"آسف[,،]?\s+(?:لا\s+أستطيع|لا\s+يمكنني|مش\s+هقدر|مش\s+قادر)|"
    r"أعتذر[,،]?\s+(?:لا\s+أستطيع|لا\s+يمكنني)|"
    r"i\s+(?:can'?t|cannot|am\s+unable\s+to)\s+(?:help|assist|fulfill|comply)|"
    r"i'?m\s+sorry[,!]?\s+(?:i\s+can'?t|i\s+cannot|but\s+i\s+can'?t)|"
    r"against\s+my\s+(?:safety\s+)?(?:guidelines|policies|policy)|"
    r"i\s+must\s+decline\s+to"
    r")",
    re.I,
)


def is_refusal_text(text: str) -> bool:
    """
    يكشف رفض فلاتر الأمان / الاعتذار عن المساعدة بالعربي والإنجليزي.
    - إذا كان الرد قصيراً (≤ 650 حرف): يفحص النص كله.
    - إذا كان طويلاً: يفحص مطلع الرد (أول 280 حرف) لرصد الرفض الطويل دون الإنذار الكاذب على نص يناقش الفلاتر.
    """
    s = str(text or "").strip()
    if not s:
        return True
    if len(s) <= 650:
        return bool(_REFUSAL_STRONG_RE.search(s))
    return bool(_REFUSAL_STRONG_RE.search(s[:280]))


# ======================================================================
# المسارات وأسماء الملفات (T-71، قرار المالك 2026-12-23): ولا مسار يظهر في الرسالة، أياً كان مصدره
# ======================================================================
_FILE_EXT = (r"(?:md|markdown|txt|log|jsonl?|ndjson|csv|ya?ml|toml|ini|cfg|conf|env|py|pyw|ipynb|m?jsx?|cjs|tsx?|html?|css|sh|bat|cmd|ps1|"
             r"vbs|sql|db|sqlite|pdf|docx?|xlsx?|pptx?|png|jpe?g|gif|webp|svg|ico|mp[34]|ogg|wav|zip|rar|7z|gz|exe|msi|apk|lnk|bak)")
_LINK_RE = re.compile(r"(?<![A-Za-z])(?!file:)[A-Za-z][A-Za-z0-9+.\-]{1,9}://[^\s`»\"<>]+")
_P = r"[^\s`\"'«»<>()\[\]|*؟!،؛,;\x00\x01]"               # حرف جوه مسار من غير مسافات
_N = r"[^\s`\"'«»<>()\[\]|*؟!،؛,;:/\\\x00\x01]"             # حرف جوه اسم واحد
_ROOT = (r"(?:file:/+|[A-Za-z]:[\\/]+|\\\\|(?:~|\.{1,2}|%\w+%|\$(?:env:)?\w+)[\\/]|"
         r"/(?:home|root|mnt|media|usr|etc|var|tmp|opt|srv|proc|data|app|workspace|storage|sdcard|Users|Volumes)/)")
_PATH_RE = re.compile(
    rf"(?<![A-Za-z0-9_])(?:{_ROOT}{_P}+(?: (?!\d+/\d){_P}*{_N}[\\/]{_P}*)*"      # من أول القرص أو الجذر
    rf"|(?:{_N}+[\\/])*\.[A-Za-z]{_N}*[\\/]{_P}+"                             # فولدر مخفي: .opencode/x
    rf"|{_N}+(?:\\{_N}+)+\\?"                                              # أي حاجة بشرطة ويندوز
    rf"|(?:{_N}+/)+{_N}+\.{_FILE_EXT}(?![\w.])"                             # فولدر/ملف.md
    rf"|{_N}+/{_N}+/(?![\w/]))", re.I)                                      # فولدر/فولدر/
_QUOTED_PATH_RE = re.compile(rf"([`\"'«])\s*({_ROOT}[^`\"'«»\n]+)([`\"'»])", re.I)
_MD_LINK_RE = re.compile(rf"\[([^\]\n]+)\]\(\s*<?{_ROOT}[^)\n]*\)", re.I)
_GAP = "\x00"          # مكان مسار اتشال
_PATH_LABEL_RE = re.compile(
    rf"(?:(?:^|(?<=[\s(،.]))(?:و|ف|ب|ل)?(?:(?:في|على|من|جوه|تحت)[ \t]+)?(?:ال)?مسار(?:ه|ها|هم)?"
    rf"(?:(?:[ \t]+(?:المحلي|الكامل|بتاعه|بتاعها|بتاع|المشروع|ده|دوت|هو))*[ \t]*:?|[ \t]+[^\n:،.{_GAP}]{{1,40}}:)[ \t]*)[`\"'«(]?{_GAP}", re.M)
_FILE_RE = re.compile(rf"(?:(?:ال)?ملف(?:ات)?[ \t]+)?[`«\"]?(?<![\w./\\-])((?:[\w\-]+\.)*[\w\-]+)\.{_FILE_EXT}(?![\w])[`»\"]?", re.I)
_NOT_FILES = {"node", "next", "vue", "nuxt", "three", "express", "react", "chart", "d3"}     # Node.js اسم أداة مش ملف


def strip_paths(text: str, known: Iterable[str] = ()) -> str:
    """
    يشيل أي مسار (ويندوز، لينكس، فولدر/ملف) ويسيب اسم الملف لو المسار آخره ملف. الروابط والكسور و«أحمد/محمود» و/now مابتتلمسش.
    known: مسارات معروفة فيها مسافات، بتتشال بالنص. كلمة «المسار» اللي كانت بتقدّم المسار بتتشال معاه.
    """
    if not text or not re.search(r"[\\/]", text):
        return text or ""
    links = []

    def _hold(m):
        links.append(m.group(0))
        return f"\x01{len(links) - 1}\x01"

    def _name(path):
        body = path.rstrip(".:")
        last = re.split(r"[\\/]", body)[-1].strip()
        return (last if re.search(rf"\w\.{_FILE_EXT}$", last, re.I) else _GAP) + path[len(body):]

    out = _MD_LINK_RE.sub(r"\1", text)
    out = _LINK_RE.sub(_hold, out)
    for k in sorted({k for k in known if k and re.search(r"[\\/]", k)}, key=len, reverse=True):
        out = re.sub(re.escape(k).replace("/", r"[\\/]") + rf"(?:[\\/]{_P}*)?", lambda m: _name(m.group(0)), out, flags=re.I)
    out = _QUOTED_PATH_RE.sub(lambda m: _name(m.group(2)) if _GAP in _name(m.group(2)) else m.group(1) + _name(m.group(2)) + m.group(3), out)
    out = _PATH_RE.sub(lambda m: _name(m.group(0)), out)
    if _GAP in out:
        drop = "\x02"                                                     # مسار كان له كلمة بتقدّمه: بيتشال هو وهي
        out = _PATH_LABEL_RE.sub(drop, out)
        lines = []
        for ln in out.split("\n"):
            if _GAP in ln or drop in ln:
                ln = re.sub(rf"[ \t]*[(\[`\"'«]?[ \t]*([{_GAP}{drop}])(?:[ \t]*[)\]`\"'»])?", r"\1", ln)
                ln = re.sub(rf"[—–،,:\-]+{_GAP}(?=[ \t]*(?:[.،,؛!؟)]|$))", drop, ln)
                ln = re.sub(rf"[ \t]*[—–،,:\-]*{drop}(?=[ \t]*(?:[.،,؛!؟)]|$))|{drop}", "", ln)
                ln = re.match(r"[ \t]*", ln).group(0) + ln.replace(_GAP, " (مكان مخفي)").strip()
                if not re.search(r"\w", ln):
                    continue
            lines.append(ln)
        out = "\n".join(lines)
    return re.sub(r"\x01(\d+)\x01", lambda m: links[int(m.group(1))], out)


def filter_file_names(text: str, keep) -> str:
    """يبدّل بكلمة «الملف» كل اسم ملف keep(الاسم من غير امتداد) رفضته."""
    def _one(m):
        whole, stem = m.group(0), m.group(1)
        lead = re.match(r"[وفبل]+(?=[A-Za-z0-9])", stem)
        bare = stem[lead.end():] if lead else stem
        if bare.lower() in _NOT_FILES or keep(bare):
            return whole
        return (lead.group(0) if lead else "") + "الملف"

    return _FILE_RE.sub(_one, text or "")
