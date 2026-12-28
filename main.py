# -*- coding: utf-8 -*-
"""
نقطة الانطلاق الرئيسية الموحدة 360° (Master Unified Runner)
- يشغل خادم الويب والواجهة الصوتية في خيط خلفي (Web Service)
- يشغل بوت التليجرام في خيط خلفي (Telegram Bot)
- Runtime: poller قابل لإعادة التشغيل (L1) + الطابور الموحد voice_queue + watchdog مستقل لا يلمس الشبكة (03b)
- SIGTERM/SIGINT → إيقاف رشيق: انتظار المهام الجارية ≤ SHUTDOWN_GRACE ثم خروج 0 (Pterodactyl Stop/Restart)
- الخيط الرئيسي خامل: يراقب المراقب (watchdog) والويب فقط
- Startup Ping: رسالة على تليجرام عند الإقلاع (تعرف لو الاستضافة عملت Restart)
- مهيأ للعمل محلياً أو على خوادم الاستضافة (24/7 Hosting)
"""

import os
import html
import subprocess
import sys
import time
import json
import signal
import logging
import random
import threading
from config import Config
from key_manager import key_manager
import web_service
import telegram_bot
import delivery
import preflight
import watchdog
import supervisor
import tasks_inbox
import incidents
import jobs
import store
import logkit
import observability
import backup
import audit
import panel
from model_state import model_circuit


class _PrintToLog:
    """يحوّل print() في كل الوحدات إلى سجلات بطابع زمني بدون تغيير الرسائل العربية الحالية."""
    def __init__(self, logger, level):
        self._logger, self._level, self._buf = logger, level, ""

    def write(self, text):
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._logger.log(self._level, line)

    def flush(self):
        if self._buf.strip():
            self._logger.log(self._level, self._buf)
        self._buf = ""

    def isatty(self):
        return False


def _setup_logging():
    """
    سجلات بطابع زمني ومستوى (LOG_LEVEL=DEBUG|INFO|WARNING)، تُكتب لـ stderr الأصلي.
    print() في كل الملفات يمر عبرها تلقائياً — مفيد على الاستضافة لمعرفة متى حصل كل شيء.
    """
    level = getattr(logging, Config.LOG_LEVEL.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.__stderr__)
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # المرحلة 5 (09 §2–3): حجب الأسرار على كل القنوات + ملف يومي logs/app_YYYY-MM-DD.log مع تدوير واحتفاظ
    try:
        import logkit
        logkit.install(root, level)
    except Exception as e:  # pragma: no cover
        print(f"⚠️ logkit: {e}")
    sys.stdout = _PrintToLog(logging.getLogger("app"), logging.INFO)
    sys.stderr = _PrintToLog(logging.getLogger("app"), logging.ERROR)


class Runtime:
    """
    يملك خيوط النظام: poller (قابل لإعادة التشغيل L1)، watchdog، notifier، بينما voice_queue يدير التفريغ.
    - `restart_poller()`: يضبط stop_event القديم (الـ poller القديم يخرج عند أول فرصة ويقتل Session خيطه)،
      ثم يطلق خيطاً جديداً بـ stop_event جديد. الطابور لا يُمس — المهام الجارية تكمل.
    - `shutdown()`: إيقاف رشيق (03b الطبقة 0.5): stop_event → انتظار in_flight ≤ SHUTDOWN_GRACE → خروج 0.
    """

    def __init__(self, bot_token, chat_id):
        self.bot_token, self.chat_id = bot_token, chat_id
        self.poller_stop = None
        self.poller_thread = None
        self.global_stop = threading.Event()
        self.notifier = None
        self.exit_code = 0                      # 3 = L4 "أعد تشغيلي" (المشرف يعيد فوراً)
        self.exit_reason = None
        self._beat_stop = threading.Event()
        self._beat_thread = None
        self.watchdog = None
        self.watchdog_restarts = 0
        self.pixverse_refresh_proc = None
        self.memory_digest_thread = None
        self._lock = threading.Lock()

    # ---- poller ----
    def start_poller(self):
        with self._lock:
            self.poller_stop = threading.Event()
            t = threading.Thread(target=telegram_bot.main, kwargs={"stop_event": self.poller_stop},
                                 daemon=True, name=f"telegram-bot-{telegram_bot.STATE['poller_generation'] + 1}")
            t.start()
            self.poller_thread = t
            return t

    def restart_poller(self):
        """L1: يُنادى من الـ watchdog (لا شبكة هنا؛ إنشاء خيط فقط)."""
        if self.global_stop.is_set():
            return False
        old_stop = self.poller_stop
        if old_stop is not None:
            old_stop.set()
        self.start_poller()
        return True

    def poller_alive(self):
        return bool(self.poller_thread and self.poller_thread.is_alive())

    # ---- watchdog ----
    def start_watchdog(self):
        if self.notifier is None and self.bot_token and self.chat_id:
            self.notifier = watchdog.Notifier(
                lambda text: telegram_bot.send_telegram_message(self.bot_token, self.chat_id, text)
            )
            self.notifier.start()
        self.watchdog = watchdog.Watchdog(
            restart_poller=self.restart_poller,
            stall_after=telegram_bot.current_stall_after,
            notifier=self.notifier,
            set_protect=telegram_bot.set_protect_mode,
            set_emergency=telegram_bot.set_emergency_mode,
            watch=Config.HEALTH_WATCH_THREADS,
            request_exit=self.request_exit if Config.SUPERVISED else None,   # L4 مسلّح فقط مع SUPERVISED=1
        )
        self.watchdog.start()
        web_service.RUNTIME["watchdog"] = self.watchdog
        # المرحلة 5: تقارير الحوادث تُخطر المالك عبر نفس طابور الإشعارات (لا شبكة داخل الـ watchdog)
        if self.notifier is not None:
            incidents.set_notifier(self.notifier.notify)
        return self.watchdog

    @staticmethod
    def _clear_stale_refresh_lock(script):
        """يزيل daily_refresh.lock المتروك من إقلاع سابق (PID ميت أو zombie أو نفس PID)."""
        lock_p = os.path.join(os.path.dirname(script), "state", "daily_refresh.lock")
        if not os.path.isfile(lock_p):
            return
        try:
            with open(lock_p, "r", encoding="utf-8", errors="ignore") as f:
                info = json.loads(f.read().strip() or "{}")
            pid = int(info.get("pid") or 0)
        except Exception:
            pid = 0
        stale = (pid <= 0) or (pid == os.getpid())
        if not stale and os.name == "posix":
            stat_p = f"/proc/{pid}/stat"
            if not os.path.exists(stat_p):
                stale = True
            else:
                try:
                    with open(stat_p, "r", encoding="utf-8", errors="ignore") as f:
                        st_txt = f.read()
                    rparen = st_txt.rfind(")")
                    if rparen != -1 and len(st_txt) > rparen + 2 and st_txt[rparen + 2] == "Z":
                        stale = True
                except OSError:
                    stale = True
        if stale:
            try:
                os.remove(lock_p)
                print(f"🧹 PixVerse Refresh: أُزيل قفل قديم متروك (pid={pid})")
            except OSError:
                pass

    def reap_pixverse_refresh(self):
        """يحصد حالة خروج عملية التجديد اليومي لمنع بقائها <defunct> Zombie."""
        proc = self.pixverse_refresh_proc
        if proc is None:
            return None
        rc = proc.poll()
        if rc is None:
            return None
        print(f"ℹ️ PixVerse Daily Refresh خرج بكود {rc} (reaped)")
        self.pixverse_refresh_proc = None
        return rc

    def start_pixverse_refresh(self):
        """يشغّل عامل التجديد اليومي لحسابات PixVerse في الخلفية عند وجود حزمة .local/pixverse محلياً."""
        if not getattr(Config, "PIXVERSE_DAILY_REFRESH_ENABLED", False):
            return None
        if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
            return None
        script = str(getattr(Config, "PIXVERSE_REFRESH_SCRIPT", "") or "")
        acc_file = str(getattr(Config, "PIXVERSE_ACCOUNTS_FILE", "") or "")
        if not script or not os.path.isfile(script) or not acc_file or not os.path.isfile(acc_file):
            return None
        self.reap_pixverse_refresh()
        if self.pixverse_refresh_proc is not None and self.pixverse_refresh_proc.poll() is None:
            return self.pixverse_refresh_proc
        self._clear_stale_refresh_lock(script)
        try:
            self.pixverse_refresh_proc = subprocess.Popen(
                [sys.executable, script, "--daemon", "--accounts-file", acc_file],
                cwd=os.path.dirname(script),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            print("🔄 PixVerse Daily Refresh: شغّال تلقائياً في الخلفية (--daemon)")
            return self.pixverse_refresh_proc
        except Exception as e:
            print(f"⚠️ تعذر تشغيل PixVerse Daily Refresh: {logkit.redact(e)}")
            self.pixverse_refresh_proc = None
            return None

    def start_model_watcher(self):
        """خيط daemon خفيف لمراقبة موديلات Gemini الجديدة كل MODEL_WATCHER_INTERVAL_MIN دقيقة (بدون تبعيات)."""
        if not getattr(Config, "MODEL_WATCHER_ENABLED", True):
            return None
        if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
            return None
        if not self.bot_token or not self.chat_id:
            return None
        import model_watcher

        interval_s = max(60, int(getattr(Config, "MODEL_WATCHER_INTERVAL_MIN", 30) or 30) * 60)

        def _send_alert(text, markup):
            return telegram_bot.send_watcher_alert(self.bot_token, self.chat_id, text, markup)

        def _run():
            # فحص أولي سريع بعد 15 ثانية من الإقلاع ثم كل interval_s
            if self.global_stop.wait(15):
                return
            while True:
                try:
                    model_watcher.check_once(send_fn=_send_alert)
                except Exception as e:
                    print(f"⚠️ [model_watcher] خطأ غير متوقع: {logkit.redact(e)}")
                if self.global_stop.wait(interval_s):
                    return

        t = threading.Thread(target=_run, daemon=True, name="model-watcher")
        t.start()
        self.model_watcher_thread = t
        print(f"👀 مراقب نماذج Gemini: شغّال تلقائياً كل {interval_s // 60} د (تذكير كل ساعة لمدة {getattr(Config, 'MODEL_WATCHER_MAX_HOURS', 72)} س)")
        return t

    # ---- L4 (1c) ----
    def request_exit(self, reason):
        """
        L4: يكتب state/restart_reason.json ثم يطلب خروج العملية بكود 3. المشرف (SUPERVISED=1) يعيد الإطلاق
        فوراً، والعامل الجديد يقرأ الملف ويُخطر المالك. لا نستدعي os._exit هنا مباشرة: نضبط global_stop
        فيمر الخيط الرئيسي بـ shutdown() الرشيق (≤ SHUTDOWN_GRACE) ثم sys.exit(3)؛ ولو تجمد كل شيء فعلاً
        يتكفل المشرف بالقتل عبر ملف النبض (worker.beat).
        """
        self.exit_code = Config.EXIT_CODE_RESTART
        self.exit_reason = reason
        _write_restart_reason("L4", reason)
        print(f"🔁 L4: {reason} → طلب إعادة تشغيل العملية (exit {Config.EXIT_CODE_RESTART})")
        self.global_stop.set()

    # ---- نبض العامل للمشرف (ملف، لا شبكة) ----
    def start_worker_beat(self):
        if not os.environ.get("SUPERVISED_CHILD"):
            return None
        stop_file = os.environ.get("WORKER_STOP_FILE", "").strip()

        def _run():
            while not self._beat_stop.wait(Config.WORKER_BEAT_INTERVAL):
                if stop_file and os.path.exists(stop_file):
                    self.global_stop.set()
                    break
                supervisor.touch_beat(Config.WORKER_BEAT_FILE)
        supervisor.touch_beat(Config.WORKER_BEAT_FILE)
        self._beat_thread = threading.Thread(target=_run, daemon=True, name="worker-beat")
        self._beat_thread.start()
        return self._beat_thread

    # ---- shutdown ----
    def shutdown(self, reason="SIGTERM"):
        """إيقاف رشيق: يرجع عدد المهام أو خيوط السبك التي لم تكتمل خلال المهلة (0 = نظيف)."""
        print(f"🛑 {reason}: إيقاف رشيق — لا أستقبل جديداً، أنتظر المهام الجارية ≤ {Config.SHUTDOWN_GRACE}ث...")
        self.global_stop.set()
        if self.poller_stop is not None:
            self.poller_stop.set()
        if self.watchdog is not None:
            self.watchdog.stop(timeout=1)
        deadline = time.monotonic() + Config.SHUTDOWN_GRACE
        # 1b: عداد موحّد (تليجرام + ويب) من الطابور — لا نقطع تفريغاً جارياً من أي مصدر
        while self._in_flight() > 0 and time.monotonic() < deadline:
            time.sleep(0.2)
        left = self._in_flight()
        pending = telegram_bot.QUEUE.size() if telegram_bot.QUEUE is not None else 0
        telegram_bot.stop_queue(timeout=1)
        bg_left = 0
        if hasattr(delivery, "active_background_threads") and delivery.active_background_threads():
            bg_cap = float(getattr(Config, "SHUTDOWN_BG_GRACE", 10.0))
            bg_wait = max(min(bg_cap, float(Config.SHUTDOWN_GRACE)), deadline - time.monotonic())
            print(f"⏳ انتظار اكتمال خيوط التنظيم/السبك الخلفية (≤ {bg_wait:.1f}ث)...")
            bg_left = delivery.wait_background_threads(timeout=bg_wait)
        if self.notifier is not None:
            self.notifier.stop(timeout=1)
        if self.memory_digest_thread is not None and self.memory_digest_thread.is_alive():
            dg_cap = float(getattr(Config, "SHUTDOWN_BG_GRACE", 10.0))
            self.memory_digest_thread.join(timeout=dg_cap)
            if self.memory_digest_thread.is_alive():
                bg_left += 1
        if self.pixverse_refresh_proc is not None and self.pixverse_refresh_proc.poll() is None:
            try:
                self.pixverse_refresh_proc.terminate()
                self.pixverse_refresh_proc.wait(timeout=3)
            except Exception:
                try:
                    self.pixverse_refresh_proc.kill()
                except Exception:
                    pass
        self._beat_stop.set()
        if left or pending or bg_left:
            print(f"⚠️ {left} مهمة جارية لم تكتمل + {max(0, pending - left)} في الانتظار + {bg_left} خيط سبك خلفي — مهام تليجرام ستُستأنف بعد الإقلاع من jobs.ndjson (P0).")
        else:
            print("👋 تم إيقاف المنظومة بنجاح (0 مهام معلقة).")
        return left + bg_left

    @staticmethod
    def _in_flight():
        return max(telegram_bot.queue_in_flight(), telegram_bot.STATE.get("in_flight", 0))


def install_signal_handlers(stop_event):
    """SIGTERM/SIGINT → stop_event فقط (لا عمل داخل المعالج). يعمل فقط في الخيط الرئيسي."""
    def _handler(signum, frame):
        print(f"📨 إشارة {signal.Signals(signum).name} — بدء الإيقاف الرشيق")
        stop_event.set()
    installed = []
    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
            installed.append(sig)
        except (ValueError, OSError):
            pass   # ليس الخيط الرئيسي / منصة لا تدعم
    return installed


def _write_restart_reason(kind, detail):
    """state/restart_reason.json — يقرأه العامل الجديد عند الإقلاع ليُخطر المالك (03b الطبقة 4)."""
    try:
        os.makedirs(os.path.dirname(Config.RESTART_REASON_FILE), exist_ok=True)
        tmp = Config.RESTART_REASON_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "reason": kind, "detail": detail,
                       "generation": os.environ.get("WORKER_GENERATION")}, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, Config.RESTART_REASON_FILE)
    except OSError as e:
        print(f"⚠️ تعذر كتابة restart_reason.json: {e}")


def _restart_notice():
    """لو أُعيد تشغيلنا (L4 أو crash أو تجمد) — سطر للمالك يُلحق برسالة الإقلاع. يحذف الملف بعد القراءة."""
    data = supervisor.read_and_clear_restart_reason(Config.RESTART_REASON_FILE)
    if not data:
        return ""
    try:
        incidents.on_boot_restart(data)                      # المرحلة 5 (12 §3.3): تقرير حادث لإعادة التشغيل
    except Exception as e:
        print(f"⚠️ incidents boot: {e}")
    reason = data.get("reason")
    labels = {"L4": "L4 — تعثر الاستقبال رغم كل الطبقات", "restart_requested": "L4 — طلب إعادة تشغيل",
              "crash": "انهيار العملية", "frozen": "تجمد كامل (قتله المشرف)", "gave_up": "المشرف استسلم"}
    age = int(time.time() - float(data.get("ts") or time.time()))
    gen = os.environ.get("WORKER_GENERATION")
    gen_txt = f" (العامل #{gen})" if gen else ""
    return f"\n🔁 أعدت تشغيل نفسي قبل {age}ث{gen_txt} — السبب: {labels.get(reason, reason)}: {data.get('detail') or ''}".rstrip(": ")


def _recover_tasks(bot_token, chat_id):
    """مهام فويس كان البوت توقف قبل ما يثبّتها: تُعتمد الآن ويصل للمالك تأكيدها."""
    try:
        saved = tasks_inbox.recover()
        if saved:
            print(f"📝 استُعيدت {len(saved)} مهمة معلّقة من قبل إعادة التشغيل")
            if bot_token and chat_id:
                telegram_bot.send_telegram_message(bot_token, chat_id, tasks_inbox.ack(saved) + "\n(من قبل إعادة التشغيل)")
    except Exception as e:
        print(f"⚠️ تعذّر استعادة المهام المعلّقة: {type(e).__name__}: {e}")


def _startup_ping(bot_token, chat_id, web_error=None, web_token=None, web_open=False):
    """
    تقرير الإقلاع بسطر واحد (22 Z6): يُطبع دائماً في اللوج، ويُرسل على تليجرام إن NOTIFY_ON_START.
    يحل محل قراءة كونسول الاستضافة: المالك يرى فوراً keys/tg/web/DATA_DIR/circuit + النسخة.
    """
    try:
        ok, line, _details = preflight.run_preflight(
            key_manager, model_circuit=model_circuit,
            web_port=Config.WEB_PORT if getattr(Config, "WEB_ENABLED", False) else None,
            web_error=web_error,
        )
        print(f"🚀 preflight: {line}")
        st, txt = observability.persist_probe_check()        # 09 §6
        if st != observability.OK:
            print(f"⚠️ {txt}")
            line += f"\n⚠️ {txt}"
        if Config.NOTIFY_ON_START and bot_token and chat_id:
            extra = _restart_notice()
            if not ok and web_error:
                extra += f"\n⚠️ الويب لم يشتغل: {web_error} — البوت شغال طبيعي؛ /health غير متاح حتى يُصلح المنفذ."
            extra = html.escape(extra)          # الرسالة تُرسل HTML (كتلة <code> للتوكن) — النصوص الحرة تُهرَّب
            if web_token:
                # 13 S1: التوكن المولَّد يصل للمالك مرة واحدة (شاته الخاص) — يتغير مع كل إقلاع حتى يُثبّته في البيئة
                extra += (f"\n🔐 توكن الويب (مولَّد تلقائياً — يتغير عند كل إقلاع):\n<code>{web_token}</code>"
                          f"\nثبّته في WEB_ACCESS_TOKEN على الاستضافة.")
            elif web_open:
                extra += "\n⚠️ الويب مفتوح بلا توكن (WEB_ALLOW_OPEN=1)."
            telegram_bot.send_telegram_message(
                bot_token, chat_id,
                f"🚀 المنظومة اشتغلت.\n{html.escape(line)}{extra}\n🕛 تصفير الكوتا: {key_manager.next_reset_display()} ({Config.DISPLAY_TZ})",
                parse_mode="HTML",
            )
    except Exception as e:
        print(f"⚠️ تعذر إرسال إشعار الإقلاع: {e}")


_DOCTOR_LAST = {"worst": None}


def _periodic_doctor(rt):
    """12 §3.2: فحص دوري صامت كل DOCTOR_INTERVAL_MIN؛ يُبلَّغ المالك فقط عند ❌ جديد (انتقال إلى fail)، ومرة عند التعافي.
    يضغط jobs.ndjson ويطبّق احتفاظ السجلات في نفس الدورة (09 §1 / 03). بلا getMe (الـ poller نفسه يثبت الاتصال)."""
    try:
        lines, worst = observability.doctor_report(bot_state=telegram_bot.STATE, queue=telegram_bot.QUEUE, watchdog=rt.watchdog, check_telegram=False)
        prev = _DOCTOR_LAST["worst"]
        _DOCTOR_LAST["worst"] = worst
        why = [ln.split(":")[0].split(" ", 1)[-1] for ln in lines[1:] if not ln.startswith("✅")]
        print(f"🩺 doctor دوري: {worst}" + (f" ({'، '.join(why)})" if why else ""))
        bad = [ln for ln in lines[1:] if ln.startswith("❌")]
        names = {ln.split(":")[0] for ln in bad}                # مشكلة جديدة بتوصل حتى لو فيه واحدة تانية لسه قايمة (T-242)
        new = names - _DOCTOR_LAST.get("bad", set())
        _DOCTOR_LAST["bad"] = names
        if rt.notifier is not None:
            if worst == observability.FAIL and (prev != observability.FAIL or new):
                rt.notifier.notify("🩺 الفحص الدوري وجد مشكلة:\n" + "\n".join(bad) + "\n/doctor للتقرير الكامل")
            elif prev == observability.FAIL and worst != observability.FAIL:
                rt.notifier.notify("🩺 الفحص الدوري: المشكلة السابقة زالت ✅")
    except Exception as e:
        print(f"⚠️ doctor دوري: {e}")
    try:
        if jobs.compact_if_needed():
            print("🧹 jobs.ndjson ضُغط")
        n = logkit.enforce_retention()
        if n:
            print(f"🧹 سجلات: حُذف {n} ملف قديم")
    except Exception as e:
        print(f"⚠️ تنظيف دوري: {e}")


def _weekly_backup_tick(rt, bot_token, now=None):
    """09 §5: لو حان الموعد (اليوم/الساعة ولم تُنفَّذ هذا الأسبوع) → نسخة تلقائية إلى الشات + backups/ (آخر 4).
    بلا استثناءات؛ الفشل يُسجَّل في backup_state + audit ويُبلَّغ المالك سطراً واحداً."""
    try:
        if not backup.weekly_due(now):
            return None
        audit.set_actor("scheduler")
        def _send(name, data, caption):
            telegram_bot._send_document(bot_token, rt.chat_id, name, data, "application/zip", caption, None)
        res = backup.run_weekly(send_fn=_send if (bot_token and rt.chat_id) else None, now=now)
        if res.get("ok"):
            print(f"🗂️ نسخة أسبوعية: {res.get('files')} ملف، {len(res.get('paths') or [])} جزء، حُذف {res.get('removed')} قديم"
                  + (f" ({res.get('error')})" if res.get('error') else ""))
        else:
            print(f"⚠️ النسخة الأسبوعية فشلت: {res.get('error')}")
            if rt.notifier is not None:
                rt.notifier.notify(f"⚠️ النسخة الاحتياطية الأسبوعية فشلت: {res.get('error')}\n/backup يدوياً · /doctor")
        return res
    except Exception as e:  # pragma: no cover
        print(f"⚠️ جدولة النسخ الأسبوعي: {e}")
        return None


def _renewal_tick(rt, bot_token, now=None):
    """T-214: سؤال تجديد الاستضافة. بلا استثناءات، والرسالة القديمة اللي ماتجاوبش عليها بتتمسح لما الجديدة توصل."""
    if not (bot_token and rt.chat_id):
        return False
    try:
        import renewal_reminder
        return renewal_reminder.tick(
            lambda text, markup: telegram_bot.send_html_get_id(bot_token, rt.chat_id, html.escape(text), reply_markup=markup),
            lambda mid: telegram_bot.delete_message(bot_token, rt.chat_id, mid), now)
    except Exception as e:
        print(f"⚠️ renewal: {type(e).__name__}")
        return False


def _deadline_tick(rt, bot_token, now=None):
    """T-242: تنبيه المواعيد الحرجة اللي اتلقطت من الاقتراحات. بلا استثناءات."""
    if not (bot_token and rt.chat_id):
        return 0
    try:
        import deadline_alerts
        return deadline_alerts.tick(
            lambda text, markup: telegram_bot.send_html_get_id(bot_token, rt.chat_id, html.escape(text), reply_markup=markup), now)
    except Exception as e:
        print(f"⚠️ deadline: {type(e).__name__}")
        return 0


def _daily_backup_tick(rt, now=None):
    """T-242: نسخة محلية كل يوم والبوت فاضي، عشان آخر نسخة ماتعديش 48 ساعة. الأسبوعية هي اللي بتتبعت على تليجرام."""
    try:
        if rt._in_flight() > 0 or not backup.daily_due(now):
            return None
        res = backup.run_daily(now=now)
        print(f"🗂️ نسخة يومية: {res['files']} ملف، {res['bytes'] / 1048576:.1f}MB" if res["ok"] else f"⚠️ النسخة اليومية فشلت: {res['error']}")
        return res
    except Exception as e:
        print(f"⚠️ النسخة اليومية: {type(e).__name__}")
        return None


def _memory_digest_tick(rt):
    """P4: تنظيم وفهرسة الذاكرة في الخلفية فقط وقت الخمول وبلا تداخل (_digest_running)."""
    try:
        if not getattr(Config, "MEMORY_ENABLED", True):
            return None
        if rt._in_flight() > 0:
            return None
        if telegram_bot.QUEUE is not None and telegram_bot.QUEUE.size() > 0:
            return None
        if rt.memory_digest_thread is not None and rt.memory_digest_thread.is_alive():
            return None
        import memory_index
        if memory_index.is_digest_running():
            return None

        def _bg():
            try:
                try:
                    import memory
                    memory.process_pending_profile_rewrite()
                except Exception as pe:
                    print(f"⚠️ memory_rewrite (digest): {logkit.redact(pe)}")
                res = memory_index.digest_new_entries()
                if res.get("processed") or res.get("failed") or res.get("blocked") or res.get("handoff_alert"):
                    cov = res.get("coverage") or {}
                    cov_s = f"{cov.get('digested', 0)}/{cov.get('total', 0)} (متبقٍ {cov.get('pending', 0)})" if cov else "?"
                    if res.get("pool_exhausted"):
                        reset_hm = memory_index.next_pixverse_reset_cairo_str()
                        print(
                            f"⏸️ memory_digest: نفدت حسابات PixVerse (في التبريد حتى {reset_hm} القاهرة) · "
                            f"processed={res.get('processed',0)} · تغطية={cov_s}"
                        )
                    else:
                        models_s = ",".join(dict.fromkeys(res.get("models_used") or [])) or "—"
                        blk_s = f" blocked={res.get('blocked', 0)}" if res.get("blocked") else ""
                        print(
                            f"🧭 memory_digest: processed={res.get('processed',0)} failed={res.get('failed',0)}{blk_s} "
                            f"llm={res.get('llm_calls',0)} models={models_s} · تغطية={cov_s}"
                        )
                    if getattr(Config, "MEMORY_DIGEST_NOTIFY_TG", True) and rt.bot_token and rt.chat_id:
                        try:
                            note = memory_index.format_digest_notification(res)
                            telegram_bot.send_html_get_id(
                                rt.bot_token,
                                rt.chat_id,
                                html.escape(note),
                                disable_notification=True,
                            )
                        except Exception:
                            pass
            except Exception as e:
                print(f"⚠️ memory_digest: {logkit.redact(e)}")
            try:                                            # بعد الفهرسة، عشان تراجع آخر معلومات. مقفولة = مابتعملش حاجة
                if rt._in_flight() == 0:
                    import memory_council

                    def _send(text, markup):
                        if rt.bot_token and rt.chat_id:
                            telegram_bot.send_html_get_id(rt.bot_token, rt.chat_id, html.escape(text), reply_markup=markup, disable_notification=True)

                    run = memory_council.cycle(_send)
                    if run:
                        print(f"🧠 memory_council: {run['status']} judge={run['judge'] or '—'} changes={len(run['changes'])} refused={len(run['refused'])}")
            except Exception as e:
                print(f"⚠️ memory_council: {logkit.redact(e)}")

        t = threading.Thread(target=_bg, daemon=True, name="memory-digest")
        rt.memory_digest_thread = t
        t.start()
        return t
    except Exception as e:
        print(f"⚠️ memory_digest tick: {e}")
        return None


def _next_digest_delay_s():
    """يحسب التأخير القادم لمعالج الذاكرة بالثواني (عشوائي بين MIN و MAX بالدقائق)."""
    lo = max(1, int(getattr(Config, "MEMORY_DIGEST_INTERVAL_MIN", 10) or 10))
    hi = max(lo, int(getattr(Config, "MEMORY_DIGEST_INTERVAL_MAX", lo) or lo))
    if hi <= lo:
        return float(lo * 60)
    return float(random.uniform(lo * 60, hi * 60))


def _digest_interval_label():
    lo = max(1, int(getattr(Config, "MEMORY_DIGEST_INTERVAL_MIN", 10) or 10))
    hi = max(lo, int(getattr(Config, "MEMORY_DIGEST_INTERVAL_MAX", lo) or lo))
    return f"{lo} د" if hi <= lo else f"{lo}–{hi} د (عشوائي)"


_FLIGHT_LAST = {"warned": False}


def _read_int_file(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return int(f.read().strip().split()[0])
    except Exception:
        return None


def _sample_mem_flight_recorder(rt):
    """مسجل رحلة خفيف لـ cgroup/RSS (ملف حلقي ≤ 200 سطر في state/mem_flight.ndjson — صفر خيوط إضافية)."""
    if os.name != "posix" or "PYTEST_CURRENT_TEST" in os.environ:
        return None
    try:
        cur = _read_int_file("/sys/fs/cgroup/memory.current")
        peak = _read_int_file("/sys/fs/cgroup/memory.peak")
        anon = file_c = 0
        if os.path.isfile("/sys/fs/cgroup/memory.stat"):
            with open("/sys/fs/cgroup/memory.stat", "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    if ln.startswith("anon "):
                        anon = int(ln.split()[1])
                    elif ln.startswith("file "):
                        file_c = int(ln.split()[1])
        rss_kb = hwm_kb = threads = 0
        if os.path.isfile("/proc/self/status"):
            with open("/proc/self/status", "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    if ln.startswith("VmRSS:"):
                        rss_kb = int(ln.split()[1])
                    elif ln.startswith("VmHWM:"):
                        hwm_kb = int(ln.split()[1])
                    elif ln.startswith("Threads:"):
                        threads = int(ln.split()[1])
        rec = {
            "ts": round(time.time(), 1),
            "cur_mb": round((cur or 0) / 1048576.0, 1),
            "peak_mb": round((peak or 0) / 1048576.0, 1),
            "anon_mb": round(anon / 1048576.0, 1),
            "file_mb": round(file_c / 1048576.0, 1),
            "rss_mb": round(rss_kb / 1024.0, 1),
            "hwm_mb": round(hwm_kb / 1024.0, 1),
            "threads": threads,
            "in_flight": rt._in_flight(),
        }
        ring_p = os.path.join(Config.DATA_DIR, "state", "mem_flight.ndjson")
        lines = []
        if os.path.isfile(ring_p):
            try:
                with open(ring_p, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.read().splitlines()[-199:]
            except OSError:
                lines = []
        lines.append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
        store.atomic_write_text(ring_p, "\n".join(lines) + "\n", fsync=False)
        warn_mb = float(os.environ.get("MEM_WARN_MB", "185") or 185)
        if rec["cur_mb"] >= warn_mb and not _FLIGHT_LAST["warned"]:
            _FLIGHT_LAST["warned"] = True
            print(f"⚠️ mem_flight: RAM عالية {rec['cur_mb']}MB (anon={rec['anon_mb']} file={rec['file_mb']} rss={rec['rss_mb']} peak={rec['peak_mb']})")
        elif rec["cur_mb"] < warn_mb - 20:
            _FLIGHT_LAST["warned"] = False
        return rec
    except Exception:
        return None


def _idle_loop(rt, web_t, bot_token, tick=1.0):
    """
    حلقة الخيط الرئيسي: تنام بنبضات قصيرة (tick) لا بـ WATCHDOG_INTERVAL*3 دفعة واحدة.
    السبب: SIGTERM قد تُسلَّم لخيط آخر، ومعالج بايثون لا يعمل إلا عندما يستيقظ الخيط الرئيسي —
    نوم 30 ث يعني تأخر الإيقاف الرشيق حتى 30 ث (كشفه اختبار الدخان في 1b). الفحوصات الدورية تبقى كل 30 ث.
    """
    period = Config.WATCHDOG_INTERVAL * 3
    next_check = time.monotonic() + period
    next_flight = time.monotonic() + 15.0
    next_doctor = time.monotonic() + max(60, Config.DOCTOR_INTERVAL_MIN * 60) if Config.DOCTOR_INTERVAL_MIN > 0 else None
    next_digest = time.monotonic() + _next_digest_delay_s()
    web_restarts = 0
    stop_file = os.environ.get("WORKER_STOP_FILE", "").strip()
    while not rt.global_stop.wait(tick):
        if stop_file and os.path.exists(stop_file):
            print("📨 إشارة إيقاف من المشرف (worker.stop) — بدء الإيقاف الرشيق")
            rt.global_stop.set()
            break
        if time.monotonic() >= next_flight:
            next_flight = time.monotonic() + 60.0
            rt.reap_pixverse_refresh()
            _sample_mem_flight_recorder(rt)
        if next_doctor is not None and time.monotonic() >= next_doctor:
            next_doctor = time.monotonic() + Config.DOCTOR_INTERVAL_MIN * 60
            _periodic_doctor(rt)
        if time.monotonic() >= next_digest:
            _delay_s = _next_digest_delay_s()
            next_digest = time.monotonic() + _delay_s
            _delay_m = max(1, round(_delay_s / 60))
            print(f"⏱️ memory_digest: الدورة القادمة بعد ~{_delay_m} د ({_digest_interval_label()})")
            _memory_digest_tick(rt)
        if time.monotonic() < next_check:
            continue
        next_check = time.monotonic() + period
        _weekly_backup_tick(rt, bot_token)
        _daily_backup_tick(rt)
        _renewal_tick(rt, bot_token)
        _deadline_tick(rt, bot_token)
        if web_t is not None and not web_t.is_alive():
            web_restarts += 1
            print(f"🩺 main: خادم الويب توقف — إعادة تشغيل (#{web_restarts})...")
            try:
                web_t = web_service.start_web_server_thread()
            except Exception as e:
                print(f"⚠️ فشل إعادة تشغيل الويب: {e}")
        if rt.watchdog is not None and not rt.watchdog.is_alive():
            rt.watchdog_restarts += 1
            print(f"🩺 main: الـ watchdog توقف — إعادة إنشائه (#{rt.watchdog_restarts})")
            rt.start_watchdog()
        # 401 أوقف الـ poller طوعاً → لا نعيده (التوكن باطل)؛ أي خروج آخر غير متوقع → إعادة
        if bot_token and not rt.poller_alive() and telegram_bot.STATE.get("stopped_reason") not in ("401",):
            print("🩺 main: خيط الـ poller مات بلا سبب معروف — إعادة تشغيل")
            rt.restart_poller()
    return web_t


def main():
    # على الاستضافة stdout غالباً pipe → بدون line buffering لا يظهر شيء في الكونسول إلا عند الامتلاء
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
        sys.stderr.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    _setup_logging()

    print("=" * 70)
    print("🚀 بدء تشغيل منظومة التفريغ الصوتي الذكي 360° (Gemini Multi-Model)")
    print("=" * 70)

    bot_token, _, chat_id = key_manager.get_telegram_config()

    # 0. مرحلة 2 (04 §2.5): قواطع الموديلات تستمر عبر إعادة التشغيل (state/circuit.json — المنتهي يُهمل)
    try:
        key_manager.archive_permanent_invalid_keys()
    except Exception as e:
        print(f"⚠️ تعذر نقل المفاتيح المرفوضة نهائياً: {e}")

    try:
        model_circuit.attach_store(Config.CIRCUIT_FILE)
        active = [x for x in model_circuit.snapshot(Config.MODELS) if x["paused"]]
        if active:
            print("⚡ قواطع محمّلة من الجلسة السابقة: " + ", ".join(
                f"{x['model']} ({x['reason']}، يفتح بعد {x['remaining_s']}ث)" for x in active))
    except Exception as e:
        print(f"⚠️ تعذر تحميل circuit.json: {e} — نكمل بقواطع في الذاكرة فقط.")

    # 11 §4: تجاوزات settings.json (/set) تُطبَّق على Config قبل بدء الويب والطابور واستئناف المهام
    try:
        n_over = panel.apply_persisted_overrides()
        if n_over:
            print(f"⚙️ طُبّق {n_over} تجاوز من settings.json")
    except Exception as e:
        print(f"⚠️ تجاوزات الإعدادات: {e}")

    try:
        import settings as _s
        _env_ord = os.environ.get("MODELS_ORDER", "").strip()
        _set_ord = _s.get("models_order")
        _src = f"تجاوز settings.json" if _set_ord else (f"env MODELS_ORDER={_env_ord}" if _env_ord else "الافتراضي")
        print(f"🛡️ سلسلة التفريغ النشطة: {key_manager.models_chain_text()} (المصدر: {_src})")
    except Exception:
        pass

    # التحقق من وجود واجهة فعالة واحدة على الأقل قبل بدء أي خدمة أو نبض
    if not bot_token and not getattr(Config, "WEB_ENABLED", False):
        print("❌ خطأ إعداد قاتل: TELEGRAM_BOT_TOKEN مفقود وخادم الويب معطّل (WEB_ENABLED=0) — توقف فوري بكود 2.")
        sys.exit(2)

    # 1. خادم الويب — الربط بالمنفذ يتم هنا (في الخيط الرئيسي) كي يُكتشف فشل المنفذ فوراً لا بصمت (G27)
    web_t = None
    web_error = None
    web_token_mode, web_token = None, None
    if getattr(Config, "WEB_ENABLED", False):
        web_token_mode, web_token = web_service.ensure_web_token()          # 13 §1.1 S1 — قبل الربط
        if web_token_mode == "generated":
            print("=" * 64)
            print("🔐 WEB_ACCESS_TOKEN غير مضبوط والويب يستمع على عنوان عام — تم توليد توكن تلقائياً:")
            print(f"   {web_token}")
            print("   ضعه في المتغير WEB_ACCESS_TOKEN ليثبت بين الإقلاعات (أو WEB_ALLOW_OPEN=1 لفتح الويب للعامة عمداً).")
            print("=" * 64)
        elif web_token_mode == "open":
            print("⚠️ WEB_ALLOW_OPEN=1: واجهة الويب مفتوحة بلا توكن على عنوان عام — قرارك الصريح.")
        try:
            web_t = web_service.start_web_server_thread()
            print(f"🌐 واجهة الويب جاهزة للاستخدام: http://{Config.WEB_HOST}:{Config.WEB_PORT}  (health: /health)")
        except Exception as e:
            web_error = f"{type(e).__name__}: {e}"
            print(f"⚠️ تحذير: تعذر تشغيل خادم الويب على {Config.WEB_HOST}:{Config.WEB_PORT}: {web_error} — البوت يكمل بلا ويب.")

    # 2. بوت تليجرام + watchdog مستقل (03b الطبقة 3) + معالجات SIGTERM (الطبقة 0.5)
    rt = Runtime(bot_token, chat_id)
    install_signal_handlers(rt.global_stop)
    rt.start_worker_beat()                 # فقط تحت المشرف (SUPERVISED_CHILD=1) — ملف نبض، لا شبكة
    if Config.SUPERVISED and not os.environ.get("SUPERVISED_CHILD"):
        print("ℹ️ SUPERVISED=1 لكن العملية ليست تحت المشرف (شُغّلت بـ --worker يدوياً؟) — L4 سيخرج بكود 3 بلا من يعيد الإطلاق.")
    # 1b: الطابور الموحّد يبدأ قبل الـ poller ويستأنف المهام المعلقة من الجلسة السابقة (P0)
    try:
        telegram_bot.start_queue(resume=bool(bot_token))
    except Exception as e:
        print(f"⚠️ تعذر بدء الطابور الموحّد: {e}")
    if bot_token:
        telegram_bot.register_commands(bot_token)     # 11 §5
        rt.start_poller()
        rt.start_watchdog()
        rt.start_pixverse_refresh()
        rt.start_model_watcher()
        try:
            _dg_lbl = _digest_interval_label()
            _dg_models = ", ".join(getattr(Config, "MEMORY_DIGEST_MODELS", ("gpt-6.3-astra",)))
            _dg_mode = getattr(Config, "MEMORY_DIGEST_MODEL_MODE", "order")
            _dg_to = int(getattr(Config, "MEMORY_DIGEST_TIMEOUT_SEC", 180.0) or 180)
            _dg_pv = "مفعّل" if getattr(Config, "PIXVERSE_POLISH_CMD", "") else "غير مهيأ"
            print(f"🧭 معالج الذاكرة (PixVerse فقط — {_dg_pv}): كل {_dg_lbl} ({_dg_models} · {_dg_mode} · مهلة {_dg_to}ث)")
        except Exception:
            pass
        time.sleep(1.5)
        _recover_tasks(bot_token, chat_id)
        _startup_ping(bot_token, chat_id, web_error=web_error, web_token=(web_token if web_token_mode == "generated" else None),
                      web_open=(web_token_mode == "open"))
    else:
        print("ℹ️ لم يتم العثور على توكن تليجرام، المنظومة تعمل في وضع الويب فقط.")

    # 3. الخيط الرئيسي خامل: يراقب المراقب (watchdog) والويب فقط، وينتظر إشارة الإيقاف
    try:
        web_t = _idle_loop(rt, web_t, bot_token)
    except KeyboardInterrupt:
        rt.global_stop.set()
    rt.shutdown(reason="إيقاف" if rt.exit_code == 0 else f"L4 ({rt.exit_reason})")   # أيضاً في وضع الويب-فقط
    sys.exit(rt.exit_code)


def entry(argv=None):
    """
    نقطة الدخول (1c): SUPERVISED=0 (افتراضي) → main() مباشرة كما كان تماماً (لا عملية إضافية).
    SUPERVISED=1 وبدون --worker → نعمل كمشرف نحيف يطلق "main.py --worker" ويراقبه (الطبقة 4).
    --worker → العامل الحقيقي (تحت المشرف أو يدوياً).
    """
    argv = sys.argv[1:] if argv is None else argv
    if "--worker" in argv or not Config.SUPERVISED:
        return main()
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    return sys.exit(supervisor.Supervisor().run())


if __name__ == "__main__":
    entry()
