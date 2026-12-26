# -*- coding: utf-8 -*-
"""
ai_names.py — ولا اسم مزود أو منصة أو موديل يظهر في الرسالة التالتة لو المالك ماقالوش في الفويس (T-180).

- المرجع الوحيد هو الفويس نفسه. الذاكرة والبطاقات والسياق الحي للفهم بس، ومابيسمحوش باسم.
- قايمة الأسماء بتقول «ده اسم أداة ذكاء اصطناعي» وبس. اللي بيقرر يفضل ولا يتشال هو كلام المالك، فاسم قاله مابيتشالش أبداً:
  بالحروف الإنجليزي، أو بنطقه العربي («جروك» = Grok)، أو باللقب اللي في القاموس («شلبي» = ChatGPT).
- الشك في صالح كلامه: نطق قريب = قاله.
- الاسم المتشال مكانه بيتقفل عشان الجملة تفضل مفهومة، وبيتكتب في ذيل الرسالة إنه اتشال.
"""
import re
from difflib import SequenceMatcher

# الموديلات بيتقال مكانها «الموديل»، والباقي «الأداة». الاسم الناقص من هنا بيعدّي زي قبل كده، ومابيقصّش كلام
_MODELS = (r"Claude|Opus|Sonnet|Haiku|Fable|Mythos|(?:Chat)?GPT|Gemini|Gemma|DeepSeek|Kimi|Qwen|GLM|Llama|Mistral|Mixtral|Grok|MiniMax|Muse|Codex|"
           r"Whisper|Sora|Veo|Astra")
_TOOLS = (r"LM ?Arena|Arena|Open ?AI|Anthropic|Antigravity|Open ?Code|Open ?Router|Groq|Perplexity|Hugging ?Face|PixVerse|Note ?GPT|Genspark|LiteLLM|Ollama|"
          r"LM Studio|(?:Google )?AI Studio|NotebookLM|Vertex AI|Bedrock|Shelby|AlphaCode|Cursor|Windsurf|Copilot|Cline|Replit|Lovable|Manus|Instinct|Jev AI|"
          r"Meta AI|xAI|Midjourney|ElevenLabs|Suno|Runway|Cerebras|SambaNova|Freebuff|useai")
_SHAPES = r"[A-Za-z][A-Za-z0-9]*\.(?:ai|AI)|[A-Z][A-Za-z]*GPT"            # أي اسم جديد شكله X.AI أو XGPT
_ONE = rf"(?:{_SHAPES}|(?:{_TOOLS}|{_MODELS})(?:\.(?:ai|AI))?)"
_MORE = r"(?:Code|Desktop|CLI|Web|Flash|Pro|Ultra|Mini|Max|Lite|Turbo|Plus|Luna|Sol|Astra|Ember|Wonder|Argon|Carbon|Helium|Hydrogen|Neon|AI|K\d|v?\d+(?:\.\d+)*[a-z]?)"
_EDGE_L, _EDGE_R = r"(?<![A-Za-z0-9_./@\-])", r"(?![A-Za-z0-9_@]|[./\-][A-Za-z0-9])"
_NAME_RE = re.compile(rf"{_EDGE_L}{_ONE}(?:[ \-](?:{_MORE}|{_ONE})(?![A-Za-z0-9_]))*{_EDGE_R}")
_ONE_RE = re.compile(_ONE)
_IS_MODEL = re.compile(rf"(?:{_MODELS})\b(?! (?:Code|Desktop|CLI|Web))")
_COMMON = re.compile(r"(?:Code|Desktop|CLI|Web|Pro|Ultra|Mini|Max|Lite|Turbo|Plus|AI|LM|Open|Meta|K\d|v?\d.*)$", re.I)          # مشتركة بين أدوات كتير: ماتثبتش الاسم لوحدها

_AR = "\u0621-\u064a\u066e-\u06d3"
# الاسم المختصر بينطق حرف حرف: «جي ال ام» = GLM
_LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz", ("ا?يه?", "بي", "سي", "دي", "ا?ي", "اف", "جي", "ا?تش", "ا?ي", "جيه?", "كيه?", "ال", "ام", "ان", "او", "بي", "كيو", "ار", "اس", "تي", "يو", "في",
                                                   "دبليو", "اكس", "واي", "زد")))
_AR_SOUND = str.maketrans({
    "ا": "a", "أ": "a", "إ": "a", "آ": "a", "ى": "a", "ة": "a", "و": "u", "ؤ": "u", "ي": "i", "ئ": "i", "ء": None, "ب": "b", "پ": "b", "ت": "t", "ط": "t",
    "ث": "s", "س": "s", "ص": "s", "ز": "s", "ج": "g", "چ": "g", "غ": "g", "ه": "h", "خ": "k", "ق": "k", "ك": "k", "د": "d",
    "ی": "i", "ے": "i", "ک": "k", "گ": "g", "ٹ": "t", "ر": "r", "ش": "$", "ع": "!", "ح": "!", "ض": "!", "ظ": "!", "ذ": "!", "ف": "f", "ڤ": "f", "ل": "l", "م": "m", "ن": "n"})
_EN_SOUND = str.maketrans({"p": "b", "v": "f", "j": "g", "c": "k", "q": "k", "z": "s", "y": "i", "e": "i", "o": "u", "w": "u"})
_PREFIXES = ("وال", "بال", "فال", "كال", "ال", "لل", "و", "ب", "ف", "ل", "ك")


def _same(s: str) -> str:
    return re.sub(r"(.)\1+", r"\1", s)


def _en_sound(word: str) -> str:
    s = re.sub(r"c(?=[eiy])", "s", re.sub(r"[^a-z]", "", word.lower()))
    if len(s) > 3:
        s = re.sub(r"e$", "", s)                                          # Claude وMuse: الـ e الأخيرة مابتتنطقش
    for a, b in (("wh", "w"), ("sh", "$"), ("ch", "$"), ("ph", "f"), ("ck", "k"), ("th", "t"), ("x", "ks")):
        s = s.replace(a, b)
    return _same(s.translate(_EN_SOUND))


def _ar_sound(word: str) -> str:
    return re.sub(r"^a(?=[ui])", "", _same(re.sub("ه$", "ا", word).translate(_AR_SOUND)))          # «استره» = أسترا


def _close(name: str, said: str, joined: bool = False) -> bool:
    """نفس النطق؟ الاسم القصير لازم يتطابق (وإلا «لما» تبقى Llama)، والطويل فرق حرف. joined: كلمتين أو تلاتة ملزوقين، فالحروف الساكنة كمان لازم تمشي."""
    if len(said) < 3 or said[0] != name[0] or "!" in said or abs(len(said) - len(name)) > 4:
        return False
    full = max(SequenceMatcher(None, said, name).ratio(), SequenceMatcher(None, name, said).ratio())
    if len(name) <= 4:                                                    # حرف زيادة مسموح («فابيل»)، وحرف ناقص لأ («لما»)
        said = re.sub("(?<=n)t$", "", said)                              # «كلاينت» = Cline
        return said in (name, name + "ki", name.replace("mu", "miu"), re.sub("(?<=.)i(?=.)", "", name)) or (          # «كيميكي 3» = Kimi K3
            len(said) == len(name) + 1 and full >= 0.85 and (said.startswith(name) or re.sub("[aiu]", "", said) == re.sub("[aiu]", "", name)))
    if not joined:
        return full >= 0.85
    a, b = (_same(re.sub("[aiu]", "", x).replace("g", "k").replace("m", "n")) for x in (name, said))          # «هاجن» و«هاكن» و«هاجم» واحد
    if len(a) < 5:
        return full >= 0.6 and len(a) == 4 and b in (a, a[:-1])
    return full >= 0.35 and SequenceMatcher(None, a, b).ratio() >= 0.9


class Said:
    """اللي المالك قاله في الفويس ده، ويتسأل: الاسم ده اتقال؟"""

    def __init__(self, text: str, allow=()):
        import active_context
        import glossary
        text = str(text or "")
        try:
            gl = glossary.get_glossary()
            self._entries = [e for e in gl.entries(sort_by_hits=False) if e.get("status", "confirmed") == "confirmed"]
            text += "\n" + gl.apply(text, target="polished", count_hits=False)[0]          # «شلبي» اتقالت يبقى ChatGPT اتقالت
        except Exception:
            self._entries = []
        self._text = text + "\n" + "\n".join(str(x) for x in allow)
        self._norm = glossary.normalize(text)
        self._spoken = active_context.Spoken(self._text)
        self._sounds, self._joined, self._seen = set(), set(), {}
        words = re.findall(f"[{_AR}]+|[^{_AR}\\s]+", text)
        for i, w in enumerate(words):
            for st in [w] + [w[len(p):] for p in _PREFIXES if w.startswith(p) and len(w) - len(p) >= 3]:
                if not re.match(f"[{_AR}]", st):
                    continue
                self._sounds.add(_ar_sound(st))
                for n in (2, 3, 4):                                        # «هاجن فيس» و«لايت ال ال ام»: الاسم متقسم على كذا كلمة
                    if all(re.match(f"[{_AR}]", x) for x in words[i:i + n]):
                        self._joined.add(_ar_sound(st + "".join(words[i + 1:i + n])))

    def _word(self, word: str) -> bool:
        if word not in self._seen:
            self._seen[word] = self._heard(word)
        return self._seen[word]

    def _heard(self, word: str) -> bool:
        if re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", self._text, re.I) or self._spoken.has(word):
            return True
        gpt = re.fullmatch(r"(.*?)[ \-]?GPT", word)
        if gpt and gpt[1]:                                               # «جي بي تي» لوحدها تكفي لـ ChatGPT، وNoteGPT محتاجة «نوت» كمان
            return self._word("GPT") and (gpt[1] == "Chat" or self._word(gpt[1]))
        if re.fullmatch(r"[A-Za-z]*[a-z]AI", word):                      # OpenAI: «اوبن اي اي»
            return bool(re.search(r"(?<!\w)ا?يه? ا?ي(?!\w)", self._norm)) and self._word(word[:-2])
        dot = re.fullmatch(r"([A-Za-z]{1,3})\.ai", word, re.I)             # Z.AI وUSE.AI: «زد اي»، «يو اس اي دوت اي اي»
        if dot:
            return bool(re.search(rf"(?<!\w){' ?'.join(_LETTERS[c] for c in dot[1].lower())} (?:دوت )?ا?يه?(?: ا?ي)?(?!\w)", self._norm))
        bare = re.sub(r"[^a-z]", "", word.lower())
        if len(bare) <= 4 and word.upper() == word and re.search(rf"(?<!\w)(?:ال)?{' ?'.join(_LETTERS[c] for c in bare)}(?!\w)", self._norm):
            return True
        name = _en_sound(bare)
        return len(name) >= 3 and any(_close(name, x) for x in self._sounds) or len(name) >= 5 and any(_close(name, x, True) for x in self._joined)

    def written(self, name: str) -> bool:
        """الاسم (أو كلمة مميزة منه) مكتوب بحروفه في الفويس."""
        return any(re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", self._text, re.I) for w in [name.replace(" ", "")] + re.split(r"[ \-]|\.ai\b", name, flags=re.I) if len(w) > 1 and not _COMMON.match(w))

    def name(self, name: str) -> bool:
        """اسم من كذا كلمة (Claude Opus 5.5): لو قال كلمة مميزة منه تكفي («كاربون» = Gemini Carbon)."""
        if len(name) > 6:                                                 # Z.AI من غير AI حرف واحد: لازم يتقال كله
            name = re.sub(r"\.ai\b", "", name, flags=re.I)
        return bool(_ONE_RE.fullmatch(name)) and self._word(name) or any(self._word(w) for w in _ONE_RE.findall(name) + re.split(r"[ \-]", name) if not _COMMON.match(w))

    def nickname(self, name: str) -> str:
        """اللفظ اللي قاله والقاموس رفض يحوّله في السياق ده («ماوس» الكمبيوتر، «مارينا» الساحل): بيرجع زي ما اتقال."""
        import glossary
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        for e in self._entries:
            if re.sub(r"[^a-z0-9]", "", str(e.get("replacement") or "").lower()) in (key, key + "ai"):
                for p in sorted(e.get("patterns") or [], key=len, reverse=True):
                    if re.search(rf"(?<![\w]){glossary._PREFIX_RE}?{re.escape(glossary.normalize(p))}(?![\w])", self._norm):
                        return p
        return ""


# اللي قبل الاسم أو بعده، عشان الجملة تتقفل صح
_KIND = r"منصة|المنصة|موقع|الموقع|موديل|الموديل|مزود|المزود|أداة|الأداة|اداة|تطبيق|التطبيق|برنامج|البرنامج|وكيل|الوكيل|محرر|المحرر"
_JOIN = r"(?:[ \t]*[،,/+][ \t]*(?:و(?=ال|[A-Za-z ]))?[ \t]*|[ \t]+(?:و|أو|او|ولا)[ \t]*)"
_THE = r"(?:ال?ـ+[ \t]*)?"
_ITEM = r"[A-Za-z][\w.]*(?:[ \-][A-Za-z0-9][\w.]*)*[)»`*\"]*"
_WRAP_L, _WRAP_R = r"[`«\"*]*", r"[`»\"*]*"
_PRE_RE = re.compile(r"(?:(?<=\s)|^|(?<=[(«،,]))([وف]?)(ب|ل|ك)?(ال|ل)?ـ+[ \t]*$")
_GLUED_RE = re.compile(r"(?:(?<=\s)|^|(?<=[(«،,]))([وف])[ \t]*$")


def _drop(before: str, name: str, after: str) -> str:
    """الجملة من غير الاسم. الترتيب من الأنضف (الاسم زيادة وبيتشال) للأخير (كلمة عامة مكانه)."""
    word = "الموديل" if _IS_MODEL.match(name) else "الأداة"
    before, after = re.sub(_WRAP_L + "$", "", before), re.sub("^" + _WRAP_R, "", after)
    m, n = re.search(r"[ \t]*[(\[][ \t]*$", before), re.match(r"[ \t]*[)\]]", after)
    if m and n:                                                            # «المنصة (X)»
        return before[:m.start()] + after[n.end():]
    m = re.search(rf"(?:^|(?<=\s))يا[ \t]+{_THE}$", before)
    if m:                                                                  # «يا X، راجع»
        return before[:m.start()] + re.sub(r"^[ \t]*[،,:]?[ \t]*", "", after)
    m = re.search(rf"[ \t]*[،,]?[ \t]+(?:بتاعة|بتاعت|بتاع|تبع|اللي هو|اللي هي|اللي اسمه|اللي اسمها|اسمه|اسمها|باسم|يعني)[ \t]+{_THE}$", before)
    if m:                                                                  # «في كذا، بتاع X، وبعدين»
        return before[:m.start()] + after
    m = re.search(rf"(?:(?<=\s)|^)([وفبلك]?)({_KIND})[ \t]+{_THE}$", before)
    if m:                                                                  # «على منصة X»: «على المنصة»
        noun, pre = re.sub("^ال", "", m[2]), m[1]
        return before[:m.start()] + ("لل" if pre == "ل" else pre + "ال") + noun + after
    m, n = re.search(rf"({_ITEM})({_JOIN}{_THE})$", before), re.match(rf"{_JOIN}(?={_THE}[A-Za-z])", after)
    if m:                                                                  # «Y وX»
        return before[:m.start(2)] + after
    if n:                                                                  # «X وY»: حرف الجر بيفضل للي بعده
        return before + re.sub(rf"^{_JOIN}{_THE}", "", after)
    m = _PRE_RE.search(before) or _GLUED_RE.search(before)
    if m:                                                                  # «بـ X» و«للـ X» و«الـ X»
        conj, prep = m[1], (m[2] or "") if m.re is _PRE_RE else ""
        if m.re is _PRE_RE and m[3] == "ل":
            prep = "ل"
        return before[:m.start()] + conj + ("لل" + word[2:] if prep == "ل" else prep + word) + after
    return before + word + after


def strip_unspoken(text: str, said: Said) -> tuple:
    """(النص، الأسماء اللي اتشالت). اسم المالك قاله مابيتلمسش، ونص مافيهوش أسماء بيرجع زي ما هو بالحرف."""
    text, gone = str(text or ""), []
    for m in reversed(list(_NAME_RE.finditer(text))):
        name = m.group(0)
        nick = "" if said.written(name) else said.nickname(name)
        if not nick and said.name(name):
            continue
        head, line = text[:m.start()].rpartition("\n")[0::2]
        tail, sep, rest = text[m.end():].partition("\n")
        line = re.sub(rf"ـ+[ \t]*$", "", line) + nick + tail if nick else _drop(line, name, tail)
        line = re.sub(r"(?<=\S)[ \t]{2,}", " ", re.sub(r"[ \t]+(?=[،,.؛:؟!)])", "", line))
        line = re.sub(r"،[ \t]*(?=[،.؟!])", "", line)
        text = (head + "\n" if "\n" in text[:m.start()] else "") + line + sep + rest
        gone.append(name)
    return text, list(dict.fromkeys(reversed(gone)))
