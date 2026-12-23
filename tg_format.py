# -*- coding: utf-8 -*-
"""
tg_format.py — أدوات حساب طول UTF-16 وتقطيع النصوص وHTML المتوافق مع حدود تليجرام (4096).

معزول بالكامل (مكتبات بايثون القياسية فقط) كي تستخدمه telegram_bot وdelivery وغيرهما بلا استيراد دائري.
"""

import re
import unicodedata


def utf16_len(s):
    """طول النص بوحدات UTF-16 code units (المقياس الرسمي لحد تليجرام 4096)."""
    return len(str(s or "").encode("utf-16-le")) // 2 if s else 0


def utf16_prefix_idx(s, budget):
    """أكبر فهرس حرفي i بحيث utf16_len(s[:i]) <= budget (لا يقطع داخل surrogate pair)."""
    if not s or budget <= 0:
        return 0
    if utf16_len(s) <= budget:
        return len(s)
    units = 0
    for i, ch in enumerate(s):
        u = 2 if ord(ch) > 0xFFFF else 1
        if units + u > budget:
            return i
        units += u
    return len(s)


def chunk_text(text, limit):
    """يقسم النص لقطع ≤ limit (بـ UTF-16 code units) مع تفضيل القطع عند أسطر/مسافات."""
    chunks = []
    while utf16_len(text) > limit:
        max_idx = max(1, utf16_prefix_idx(text, limit))
        cut = text.rfind("\n", 0, max_idx)
        if cut < max_idx // 2:
            cut = text.rfind(" ", 0, max_idx)
        if cut < max_idx // 2:
            cut = max_idx
        chunks.append(text[:cut])
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


_TAG_RE = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)(?:\s+[^<>]*)?>")
_VOID_TAGS = {"br", "hr", "img"}
_ENTITY_RE = re.compile(r"&(?:#\d{1,7}|#x[0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,8});")


def _is_cluster_tail(rest, idx):
    """هل الحرف عند idx تابع لما قبله (VS1–VS16، ZWJ، أو علامة تركيبية Mn/Mc/Me)؟"""
    ch = rest[idx]
    code = ord(ch)
    if 0xFE00 <= code <= 0xFE0F or code == 0x200D:
        return True
    if unicodedata.category(ch) in ("Mn", "Mc", "Me"):
        return True
    if idx > 0 and ord(rest[idx - 1]) == 0x200D:
        return True
    return False


def safe_cut(rest, cut):
    """يرجع موضع قطع لا يقع داخل كيان HTML ولا يفصل حرفاً عن توابعه (تراجع أقصى 8 محارف)."""
    if cut <= 0 or cut >= len(rest):
        return cut
    window_start = max(0, cut - 12)
    for m in _ENTITY_RE.finditer(rest, window_start, min(len(rest), cut + 12)):
        if m.start() < cut < m.end():
            cut = m.start() if m.start() > 0 else m.end()
            break
    orig = cut
    while 0 < cut < len(rest) and (orig - cut) < 8 and _is_cluster_tail(rest, cut):
        cut -= 1
    return cut if cut > 0 else orig


def _pick_pua_sentinel(text):
    """يختار محرفاً خاصاً (PUA) غير موجود في النص لمنع اصطدام الـ placeholder بأي محتوى."""
    for code in range(0xE000, 0xF900):
        ch = chr(code)
        if ch not in text:
            return ch
    sentinel = "\uffff"
    while sentinel in text:
        sentinel += "\uffff"
    return sentinel


def html_chunks(text, limit, prefer=""):
    """يقسم HTML جاهزاً لقطع ≤ limit بوحدات UTF-16 دون قطع أي وسم أو placeholder ويوازن الوسوم المفتوحة. لو لازم تقسيم، prefer (نص) يبدأ رسالة لوحده."""
    if utf16_len(text) <= limit:
        return [text]

    sentinel = _pick_pua_sentinel(text)
    marker_re = re.compile(re.escape(sentinel) + r"(\d+)" + re.escape(sentinel))
    tags = []

    def _stash(m):
        tags.append(m.group(0))
        return f"{sentinel}{len(tags) - 1}{sentinel}"

    safe = _TAG_RE.sub(_stash, text)

    def _split(budget):
        raw, rest = [], safe
        while utf16_len(rest) > budget:
            max_idx = max(1, utf16_prefix_idx(rest, budget))
            cut = rest.rfind("\n", 0, max_idx)
            if cut < max_idx // 2:
                cut = rest.rfind(" ", 0, max_idx)
            if cut < max_idx // 2:
                cut = max_idx
            if prefer and rest.find(prefer, 1, max_idx) > 0:
                cut = rest.find(prefer, 1, max_idx)
            for m in marker_re.finditer(rest):
                if m.start() < cut < m.end():
                    cut = m.start() if m.start() > 0 else m.end()
                    break
                if m.start() >= cut:
                    break
            cut = max(1, cut)
            cut = safe_cut(rest, cut)
            raw.append(rest[:cut])
            rest = rest[cut:]
        if rest:
            raw.append(rest)
        return raw

    def _build(raw_chunks):
        out, carry = [], []
        for raw in raw_chunks:
            body = marker_re.sub(lambda m: tags[int(m.group(1))], raw)
            stack = list(carry)
            for m in _TAG_RE.finditer(body):
                raw_tag = m.group(0)
                closing, name = raw_tag.startswith("</"), m.group(1).lower()
                if name in _VOID_TAGS:
                    continue
                if closing:
                    if any(t[0] == name for t in stack):
                        while stack:
                            popped_name, _ = stack.pop()
                            if popped_name == name:
                                break
                else:
                    stack.append((name, raw_tag))
            out.append("".join(tag_open for _, tag_open in carry) + body +
                       "".join("</%s>" % n for n, _ in reversed(stack)))
            carry = stack
        return out

    budget = limit
    result = _build(_split(budget))
    for _ in range(5):
        over = max((utf16_len(c) for c in result), default=0)
        if over <= limit:
            break
        budget -= (over - limit) + 8
        if budget < limit // 2:
            break
        result = _build(_split(budget))
    return result
