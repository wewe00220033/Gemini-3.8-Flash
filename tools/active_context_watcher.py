#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/active_context_watcher.py — يبني «بطاقة السياق الحي» على جهاز المالك، ويرفعها للبوت عند طلب --push فقط.

- بلا --push: لا شبكة ولا مفاتيح؛ يكتب runtime/active_context.json محلياً لا غير.
- مع --push: المفتاح من Windows Credential Manager فقط (لا ملف ولا متغير بيئة ولا سطر أوامر)، ولا يُطبع أبداً.
  المالك يخزّنه بنفسه: cmdkey /generic:BotHosting-ActiveContext /user:api /pass   (يسأل عنه ولا يظهر على الشاشة)
- المصدر: قاعدة ملخصات Antigravity وقاعدة OpenCode، والاتنين بوضع القراءة فقط (mode=ro). لا يخرج منهما نص محادثة:
  العنوان (بلا أي مسار) واسم المشروع والمصطلحات الإنجليزية المتكررة فقط، وكلها تمر على active_context.scrub_field.
- OpenCode ملحق: غيابه أو تغيّر شكل قاعدته لا يوقف بطاقة Antigravity. الإيقاف: --opencode-db ""
- مع --push أيضاً: يسحب مهام «سجل مهمة: ...» من البوت كل 5 دقائق إلى ملف مهام مقروء (إلحاق فقط، ولا يمسح شيئاً على السيرفر).
- مع --push أيضاً: يرفع ملخصاً للقراءة فقط من مهام Zizo Hub (tools/zizo_hub_state.py) لو اتغيّرت، ومرة كل 5 دقائق على الأكثر.
  فشله لا يوقف البطاقة ولا سحب المهام. الإيقاف: --hub-tasks ""
- «النشاط» = آخر رسالة كتبها المالك (last_user_input_time)، لا آخر حركة للوكيل: فلا تُبقي مهمة خلفية الشات حياً.

    python tools/active_context_watcher.py --once --show     # لقطة واحدة وعرضها
    python tools/active_context_watcher.py                   # متابعة كل 60 ثانية (محلي)
    python tools/active_context_watcher.py --push --deployment <ID>
"""
import argparse
import collections
import json
import os
import random
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import active_context as ac  # noqa: E402
import zizo_hub_state as zhs  # noqa: E402  (بجانب هذا الملف)

DEFAULT_DB = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity", "conversation_summaries.db")
DEFAULT_OPENCODE_DB = os.path.join(os.path.expanduser("~"), ".local", "share", "opencode", "opencode.db")
DEFAULT_OUT = os.path.join(ROOT, "runtime", "active_context.json")
DEFAULT_PUSHED = os.path.join(ROOT, "runtime", "active_context.pushed.json")   # آخر نسخة أكّد السيرفر استلامها
API_BASE = "https://bot-hosting.net/api/v1/deployments/"
REMOTE_PATH = "/runtime/active_context.json"
REMOTE_TASKS = "/memory/tasks.ndjson"
HUB_DIR = os.path.join(os.path.dirname(ROOT), "Zizo_Hub")
DEFAULT_TASKS = os.path.join(HUB_DIR if os.path.isdir(HUB_DIR) else os.path.join(ROOT, "runtime"), "مهام_الفويس.md")
DEFAULT_HUB_TASKS = os.path.join(HUB_DIR, "tasks.json")
DEFAULT_HUB_PUSHED = os.path.join(ROOT, "runtime", "zizo_hub_state.pushed.json")   # آخر نسخة أكّد السيرفر استلامها
REMOTE_HUB = "/runtime/zizo_hub_state.json"
HUB_EVERY_S = 300              # أقل فاصل بين محاولتين لرفع ملخص المهام، مهما كثرت التعديلات
TASKS_EVERY_S = 300
TASKS_PAGE = 400
CRED_TARGET = "BotHosting-ActiveContext"
BACKOFF_MAX_S = 1800
MAX_IDLE_S = 6 * 3600          # أقدم من نافذة WARM لا يفيد البوت، فلا نكتبه أصلاً
HEARTBEAT_S = 600              # نفس الموضوع والمالك ما زال يكتب ➔ تجديد العمر والمصطلحات كل 10 دقائق على الأكثر
TERM_CHUNKS = 3
TERM_TEXT_MAX = 20_000         # أقصى ما يُقرأ من رسالة OpenCode واحدة لاستخراج المصطلحات
LOG_MAX = 256 * 1024

_NOISE_RE = re.compile(r"(?i)\b(?:https?|file|ftp)://\S+|[\w.+\-]+@[\w\-]+\.[\w.\-]+")
_WORD_RE = re.compile(r"(?<![\w@/\\.\-])[A-Za-z][A-Za-z0-9_.\-]{1,30}[A-Za-z0-9](?![\w@/\\])")
_VERSIONED_RE = re.compile(r"^[A-Za-z]+[\-_]\d{1,3}(?:\.\d{1,2})?$")      # GPT-6.3 · g_169
_UNTITLED_RE = re.compile(r"New session - \d{4}-")                      # عنوان OpenCode المؤقت قبل ما يسمّي الشات


def _parse_ts(value):
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.year < 2000:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _project_name(workspace_uris):
    try:
        uris = json.loads(workspace_uris or "[]")
        path = urllib.parse.unquote(urllib.parse.urlparse(uris[0]).path) if uris else ""
    except (ValueError, TypeError, IndexError):
        return ""
    return path.rstrip("/").rsplit("/", 1)[-1]


def extract_terms(texts, limit=ac.MAX_TERMS):
    """المصطلحات اللاتينية «المميّزة» المكررة مرتين فأكثر. أي خلط حروف وأرقام غير نمط الإصدار يُستبعد (قد يكون كلمة سر)."""
    counts = collections.Counter()
    for text in texts:
        for w in _WORD_RE.findall(_NOISE_RE.sub(" ", str(text or ""))):
            if re.search(r"\d", w):
                if not _VERSIONED_RE.match(w):
                    continue
            elif w.islower() and not re.search(r"[_.\-]", w):
                continue                                          # كلمة إنجليزية عادية
            if not ac.looks_secret(w):
                counts[w] += 1
    return [w for w, n in counts.most_common() if n >= 2][:limit]


def _safe_title(text):
    """العنوان بلا أي مسار على الجهاز، أو "" لو لم يبق منه شيء آمن."""
    s = zhs.clean_title(text)
    return "" if s == zhs.HIDDEN else s


def _open_ro(db_path):
    uri = "file:" + urllib.parse.quote(os.path.abspath(db_path).replace("\\", "/")) + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=1.0)


def collect_antigravity(db_path, now):
    """آخر 3 شاتات كتب فيها المالك خلال نافذة WARM (الأحدث أولاً)."""
    conn = _open_ro(db_path)
    try:
        rows = conn.execute(
            "SELECT conversation_id, title, preview, workspace_uris, last_user_input_time"
            " FROM conversation_summaries WHERE parent_conversation_id = '' AND killed = 0"
            " ORDER BY last_user_input_time DESC LIMIT 20").fetchall()
        chats = []
        for cid, title, preview, uris, ts_raw in rows:
            ts = _parse_ts(ts_raw)
            if ts is None or now - ts > MAX_IDLE_S:
                continue
            chunks = conn.execute(
                "SELECT c13, c14 FROM conversations_fts_content WHERE c0 = ?"
                " ORDER BY CAST(c1 AS INTEGER) DESC LIMIT ?", (cid, TERM_CHUNKS)).fetchall()
            chats.append({
                "source": "antigravity",
                "id": cid,
                "title": _safe_title(title or preview),
                "project": _project_name(uris),
                "terms": extract_terms(t for row in chunks for t in row),
                "idle_s": now - ts,
            })
    finally:
        conn.close()
    chats.sort(key=lambda c: c["idle_s"])
    return chats[:ac.MAX_CHATS]


def _typed_by_owner(raw, viewed):
    """
    هل كتب المالك هذه الرسالة في تطبيق OpenCode، أم أرسلها سكربت (opencode run / API)؟
    رسالة التطبيق معها metadata (الوكيل والموديل)، أو بلا حقل files وفي شات فتحه المالك. رسالة السكربت: files فارغ بلا metadata.
    time_viewed وحده لا يكفي: التطبيق يحدّثه مع نهاية رد الوكيل، ومع جلسات آلية مثل AUTO_MEMORY_CYCLE.
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    return bool(data.get("metadata")) or ("files" not in data and bool(viewed))


def _opencode_project(directory):
    """اسم المجلد فقط. مجلد المستخدم نفسه أو جذر القرص ليس مشروعاً، واسمه قد يكون اسم صاحب الجهاز."""
    path = str(directory or "").replace("\\", "/").rstrip("/")
    home = os.path.expanduser("~").replace("\\", "/").rstrip("/")
    name = path.rsplit("/", 1)[-1]
    return "" if path.casefold() == home.casefold() or name.endswith(":") else name


def _opencode_texts(conn, session_id):
    """آخر رسائل المالك وآخر ردود الوكيل المكتوبة، بلا مسارات. ناتج الأدوات والتفكير لا يُقرآن."""
    rows = conn.execute("SELECT data FROM session_message WHERE session_id = ? AND type = 'user'"
                        " ORDER BY seq DESC LIMIT ?", (session_id, TERM_CHUNKS)).fetchall()
    rows += conn.execute("SELECT data FROM session_part WHERE session_id = ? AND type = 'text'"
                         " ORDER BY time_created DESC LIMIT ?", (session_id, TERM_CHUNKS)).fetchall()
    for (raw,) in rows:
        try:
            text = json.loads(raw).get("text")
        except (ValueError, AttributeError):
            continue
        yield zhs._PATH_RE.sub(" ", str(text or "")[:TERM_TEXT_MAX])


def collect_opencode(db_path, now):
    """آخر 3 شاتات OpenCode رئيسية كتب فيها المالك بنفسه خلال نافذة WARM. الوكلاء الفرعيون والمؤرشف والجلسات الآلية خارجها."""
    conn = _open_ro(db_path)
    try:
        chats = {}
        for sid, title, directory, viewed, raw, ms in conn.execute(
                "SELECT s.id, s.title, s.directory, s.time_viewed, m.data, m.time_created"
                " FROM session_message m JOIN session_v2 s ON s.id = m.session_id"
                " WHERE m.type = 'user' AND m.time_created >= ? AND s.parent_id IS NULL AND s.time_archived IS NULL"
                " ORDER BY m.time_created DESC", ((now - MAX_IDLE_S) * 1000,)):
            if sid in chats or not _typed_by_owner(raw, viewed):
                continue
            chats[sid] = {
                "source": "opencode",
                "id": sid,
                "title": "" if _UNTITLED_RE.match(title or "") else _safe_title(title),
                "project": _opencode_project(directory),
                "terms": extract_terms(_opencode_texts(conn, sid)),
                "idle_s": now - ms / 1000,
            }
            if len(chats) == ac.MAX_CHATS:
                break
        return list(chats.values())
    finally:
        conn.close()


_opencode_error = None


def _opencode_or_nothing(db_path, now):
    """
    غير مثبت أو شكل قاعدته تغيّر ➔ [] وسطر واحد في اللوج، وبطاقة Antigravity تكمل.
    مشغول لحظياً ➔ نرفع الخطأ فتُتخطى الدورة: وإلا خرجت شاتاته من البطاقة ورجعت بعد دقيقة، برفعتين بلا داع.
    """
    global _opencode_error
    if not db_path or not os.path.isfile(db_path):
        return []
    try:
        chats, error = collect_opencode(db_path, now), None
    except (sqlite3.Error, TypeError, ValueError) as e:
        if (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        chats, error = [], type(e).__name__
    if error and error != _opencode_error:
        print(f"[{time.strftime('%H:%M:%S')}] شاتات OpenCode متعذرة ({error}). البطاقة مكملة من غيرها.", flush=True)
    _opencode_error = error
    return chats


def collect(db_path, opencode_db, now):
    """أحدث 3 شاتات من المصدرين معاً."""
    chats = collect_antigravity(db_path, now) + _opencode_or_nothing(opencode_db, now)
    return sorted(chats, key=lambda c: c["idle_s"])[:ac.MAX_CHATS]


def should_write(prev, prev_at, new, now):
    """تبديل موضوع ➔ فوراً. نفس الموضوع والمالك كتب بعد آخر نسخة ➔ مرة كل HEARTBEAT_S. غير ذلك ➔ لا."""
    if prev is None or ac.topic_key(prev) != ac.topic_key(new):
        return True
    if not new["chats"] or now - prev_at < HEARTBEAT_S:
        return False
    return now - new["chats"][0]["idle_s"] > prev_at


def encode(payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ac.parse_payload(data)                                       # لا نكتب ولا نرفع ما سيرفضه السيرفر
    return data


def write_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return len(data)


class PushStop(Exception):
    """رفض نهائي (مفتاح/صلاحية/عنوان): التكرار لن يفيد، فنتوقف فوراً."""


class PushRetry(Exception):
    """عطل مؤقت. retry_after = ما طلبه السيرفر بالثواني، أو None."""

    def __init__(self, why, retry_after=None):
        super().__init__(why)
        self.retry_after = retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """لا نتبع أي تحويل: وإلا قد يُرسل المفتاح إلى عنوان آخر."""

    def redirect_request(self, *args, **kwargs):
        return None


def read_api_key(target=CRED_TARGET):
    """المفتاح من Windows Credential Manager، أو None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    api.CredReadW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    ptr = ctypes.POINTER(CREDENTIAL)()
    if not api.CredReadW(target, 1, 0, ctypes.byref(ptr)):       # 1 = CRED_TYPE_GENERIC
        return None
    try:
        blob = ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize)
    finally:
        api.CredFree(ptr)
    try:
        return blob.decode("utf-16-le").strip() or None
    except UnicodeDecodeError:
        return None


def push(data, deployment, api_key, opener=None, path=REMOTE_PATH):
    """يرفع الملف (البطاقة افتراضياً) ويتأكد من عدد البايتات المحفوظة. يرفع PushStop أو PushRetry، ولا يضع المفتاح في أي رسالة."""
    req = urllib.request.Request(
        API_BASE + urllib.parse.quote(deployment, safe="") + "/files/content", method="POST",
        data=json.dumps({"path": path, "content": data.decode("utf-8"), "mode": "overwrite"}).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                 "User-Agent": "active-context-watcher"})
    opener = opener or urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=15) as resp:
            body = json.loads(resp.read(65536).decode("utf-8"))
    except urllib.error.HTTPError as e:
        code, after = e.code, (e.headers or {}).get("Retry-After", "")
        e.close()
        if code == 429 or code >= 500:
            raise PushRetry(f"HTTP {code}", int(after) if str(after).isdigit() else None) from None
        raise PushStop(f"HTTP {code}") from None
    except (OSError, ValueError) as e:
        raise PushRetry(type(e).__name__) from None
    if not isinstance(body, dict) or body.get("ok") is not True or body.get("bytes") != len(data):
        raise PushRetry("unverified")


def fetch_tasks(deployment, api_key, opener=None):
    """يقرأ كل مهام البوت صفحةً صفحة. لا ملف بعد ➔ []. يرفع PushRetry لأي فشل: القراءة لا توقف رفع البطاقة أبداً."""
    opener = opener or urllib.request.build_opener(_NoRedirect())
    text, offset = [], 0
    while True:
        query = urllib.parse.urlencode({"path": REMOTE_TASKS, "offset": offset, "limit": TASKS_PAGE})
        req = urllib.request.Request(
            API_BASE + urllib.parse.quote(deployment, safe="") + "/files/content?" + query,
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "active-context-watcher"})
        try:
            with opener.open(req, timeout=15) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            text.append(body["content"])
            offset += int(body["lines"])
            more = bool(body.get("hasMore")) and int(body["lines"]) > 0
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            if code == 404:
                return []
            raise PushRetry(f"HTTP {code}") from None
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise PushRetry(type(e).__name__) from None
        if not more:
            break
    tasks = []
    for line in "\n".join(text).splitlines():
        try:
            t = json.loads(line)
        except ValueError:
            continue
        if isinstance(t, dict) and t.get("id") and t.get("text"):
            tasks.append(t)
    return tasks


def merge_tasks(tasks, out_path):
    """يضيف المهام الجديدة فقط في آخر الملف. ما علّمه المالك أو كتبه بيده لا يُلمس، والمهمة الممسوحة تُعرف من سجل الأرقام."""
    seen_path = out_path + ".seen"
    seen = set()
    for p in (seen_path, out_path):
        try:
            with open(p, encoding="utf-8") as f:
                seen.update(re.findall(r"V-[0-9a-f]{8}", f.read()))
        except FileNotFoundError:
            pass
    fresh = []
    for t in tasks:
        if t["id"] not in seen:
            seen.add(t["id"])
            fresh.append(t)
    if not fresh:
        return 0
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    new = not os.path.exists(out_path)
    lines = ["# 📝 مهام الفويس", "", "> بتتضاف لوحدها لما تقول «سجل مهمة: ...». اللي يخلص حط `x` مكان المسافة: `[x]`.", ""] if new else []
    for t in fresh:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(t.get("ts") or 0)))
        lines.append(f"- [ ] {' '.join(str(t['text']).split())} — {when} `{t['id']}`")
    with open(out_path, "a+b") as f:
        lead = b""
        if f.tell():
            f.seek(-1, os.SEEK_END)
            lead = b"" if f.read(1) == b"\n" else b"\n"
        f.write(lead + ("\n".join(lines) + "\n").encode("utf-8"))
    with open(seen_path, "a", encoding="utf-8") as f:
        f.write("".join(t["id"] + "\n" for t in fresh))
    return len(fresh)


def retry_delay(fails, retry_after=None):
    """ما طلبه السيرفر إن وُجد، وإلا 60ث تتضاعف حتى نصف ساعة، مع عشوائية بسيطة."""
    base = retry_after if retry_after is not None else min(BACKOFF_MAX_S, 60 * 2 ** max(0, fails - 1))
    return base + random.uniform(0, 5)


def _read_prev(path):
    try:
        with open(path, "rb") as f:
            return ac.parse_payload(f.read(ac.MAX_BYTES + 1)), os.stat(path).st_mtime
    except (OSError, ValueError):
        return None, 0.0


def run_once(db_path, out_path, now=None, send=None, opencode_db=None):
    """
    يعيد (الحمولة، حجم ما كُتب أو 0).
    مع send: ملف out_path = آخر نسخة استلمها السيرفر، ولا يُكتب إلا بعد نجاح الرفع؛ فأي فشل يُعاد في الدورة
    التالية ببطاقة جديدة محسوبة وقتها، بلا طابور وبلا عمر قديم.
    """
    now = time.time() if now is None else now
    payload = ac.build_payload(collect(db_path, opencode_db, now))
    prev, prev_at = _read_prev(out_path)
    if not should_write(prev, prev_at, payload, now):
        return payload, 0
    data = encode(payload)
    if send is not None:
        send(data)
    return payload, write_atomic(out_path, data)


class HubUploader:
    """
    يرفع ملخص مهام Zizo Hub: عند تغيّر البصمة فقط، وبفاصل HUB_EVERY_S على الأقل بعد آخر محاولة (ناجحة أو فاشلة).
    ملف out_path = آخر نسخة استلمها السيرفر، ووقته يحفظ الفاصل حتى لو أُعيد تشغيل الـ watcher.
    """

    def __init__(self, tasks_path, out_path, send):
        self.tasks_path, self.out_path, self.send = tasks_path, out_path, send
        self.next_at, self.fails, self.off = 0.0, 0, not tasks_path

    def _last(self):
        try:
            at = os.stat(self.out_path).st_mtime
            with open(self.out_path, encoding="utf-8") as f:
                return at, json.load(f).get("sha256")
        except FileNotFoundError:
            return 0.0, None
        except (ValueError, AttributeError):                 # نسخة محلية تالفة: نرفع من جديد، والفاصل محفوظ
            return at, None

    def step(self, now=None):
        """يعيد عدد البايتات المرفوعة، أو 0 لو لا جديد أو لم يحن الوقت. يرفع PushStop أو PushRetry أو OSError أو ValueError."""
        now = time.time() if now is None else now
        if self.off or now < self.next_at:
            return 0
        at, seen = self._last()
        if 0 <= now - at < HUB_EVERY_S:
            return 0
        with open(self.tasks_path, encoding="utf-8-sig") as f:
            payload = zhs.build(json.load(f), time.strftime("%Y-%m-%d %H:%M", time.localtime(now)))
        if payload["sha256"] == seen:
            return 0
        data = zhs.encode(payload)
        zhs.check(data)
        self.next_at = now + HUB_EVERY_S
        try:
            self.send(data)
        except PushStop:
            self.off = True                                  # رفض نهائي لهذا الملف وحده؛ البطاقة تكمل
            raise
        except PushRetry as e:
            self.fails += 1
            self.next_at = now + max(HUB_EVERY_S, retry_delay(self.fails, e.retry_after))
            raise
        self.fails = 0
        return write_atomic(self.out_path, data)


def _single_instance(path):
    """قفل ملف يتحرر تلقائياً بموت العملية. None = نسخة أخرى تعمل."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main(argv=None):
    ap = argparse.ArgumentParser(description="بطاقة السياق الحي — محلي، والرفع بـ --push فقط")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--opencode-db", default=DEFAULT_OPENCODE_DB, help="قاعدة OpenCode للقراءة فقط. فارغ = Antigravity وحده")
    ap.add_argument("--out", default=None)
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--show", action="store_true", help="اطبع البطاقة كما ستخرج بالضبط")
    ap.add_argument("--push", action="store_true", help="ارفع البطاقة للبوت (المفتاح من Credential Manager)")
    ap.add_argument("--deployment", default="", help="معرّف الاستضافة، مطلوب مع --push")
    ap.add_argument("--tasks-out", default=DEFAULT_TASKS, help="ملف المهام المسحوبة من البوت (مع --push)")
    ap.add_argument("--hub-tasks", default=DEFAULT_HUB_TASKS, help="ملف مهام Zizo Hub للقراءة فقط (مع --push). فارغ = لا يُرفع")
    ap.add_argument("--hub-out", default=DEFAULT_HUB_PUSHED, help="آخر ملخص مهام أكّد السيرفر استلامه")
    args = ap.parse_args(argv)
    if args.push and not args.deployment:
        ap.error("--push يحتاج --deployment")
    args.out = args.out or (DEFAULT_PUSHED if args.push else DEFAULT_OUT)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stdout is None:                    # pythonw بلا نافذة: لولا هذا لاختفى سبب أي توقف
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        log = os.path.join(os.path.dirname(args.out), "watcher.log")
        big = os.path.exists(log) and os.path.getsize(log) > LOG_MAX
        sys.stdout = sys.stderr = open(log, "w" if big else "a", encoding="utf-8", buffering=1)
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] بدأ الـ watcher (pid={os.getpid()})")
    lock = _single_instance(args.out + ".lock")
    if lock is None:
        print("نسخة أخرى من الـ watcher شغالة بالفعل.")
        return 1
    send, hub, fails, tasks_at = None, None, 0, 0.0
    try:
        if args.push:
            api_key = read_api_key()
            if not api_key:
                print(f"لا يوجد مفتاح باسم {CRED_TARGET} في Windows Credential Manager. شغّل بنفسك:\n"
                      f"  cmdkey /generic:{CRED_TARGET} /user:api /pass")
                return 3
            send = lambda data: push(data, args.deployment, api_key)  # noqa: E731
            hub = HubUploader(args.hub_tasks, args.hub_out,
                              lambda data: push(data, args.deployment, api_key, path=REMOTE_HUB))
        while True:
            wait = max(10.0, args.interval)
            try:
                payload, size = run_once(args.db, args.out, send=send, opencode_db=args.opencode_db)
                fails = 0
                if args.show:
                    print(json.dumps(payload, ensure_ascii=False, indent=2))
                if size:
                    print(f"[{time.strftime('%H:%M:%S')}] {'رُفعت البطاقة' if send else 'كُتبت البطاقة محلياً'}: {size} بايت · {len(payload['chats'])} شات", flush=True)
            except PushStop as e:
                print(f"[{time.strftime('%H:%M:%S')}] توقّف نهائي: السيرفر رفض الرفع ({e}). راجع المفتاح وصلاحية files:write ومعرّف الاستضافة.", flush=True)
                return 3
            except PushRetry as e:
                fails += 1
                wait = max(wait, retry_delay(fails, e.retry_after))
                print(f"[{time.strftime('%H:%M:%S')}] الرفع متعذر مؤقتاً ({e}) — محاولة بعد {int(wait)}ث", flush=True)
                if args.once:
                    return 2
            except (sqlite3.Error, OSError, ValueError) as e:
                print(f"[{time.strftime('%H:%M:%S')}] تخطّي الدورة: {type(e).__name__}", flush=True)
                if args.once:
                    return 2
            if send and time.time() - tasks_at >= TASKS_EVERY_S:
                tasks_at = time.time()
                try:
                    n = merge_tasks(fetch_tasks(args.deployment, api_key), args.tasks_out)
                    if n:
                        print(f"[{time.strftime('%H:%M:%S')}] وصلت {n} مهمة جديدة من البوت", flush=True)
                except (PushRetry, OSError, ValueError) as e:
                    print(f"[{time.strftime('%H:%M:%S')}] سحب المهام متعذر مؤقتاً ({str(e) or type(e).__name__})", flush=True)
            if hub and not fails:                             # السيرفر طلب انتظاراً؟ لا نزيد عليه طلباً آخر
                try:
                    size = hub.step()
                    if size:
                        print(f"[{time.strftime('%H:%M:%S')}] رُفع ملخص مهام Zizo Hub: {size} بايت", flush=True)
                except FileNotFoundError:
                    pass                                      # Zizo Hub غير مثبت على هذا الجهاز
                except PushStop as e:
                    print(f"[{time.strftime('%H:%M:%S')}] رفع ملخص المهام توقف: السيرفر رفضه ({e}). البطاقة مستمرة.", flush=True)
                except Exception as e:                        # ملحق: أي عطل فيه لا يوقف البطاقة ولا سحب المهام
                    why = str(e) if isinstance(e, PushRetry) else type(e).__name__
                    print(f"[{time.strftime('%H:%M:%S')}] رفع ملخص المهام متعذر مؤقتاً ({why})", flush=True)
            if args.once:
                return 0
            time.sleep(wait)
    except KeyboardInterrupt:
        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
