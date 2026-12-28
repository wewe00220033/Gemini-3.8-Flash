# -*- coding: utf-8 -*-
"""اختبارات التحسينات المنقولة والمحدّثة: القاموس (then:apply + عزل السياق) و.opus وfc_business وSilero VAD."""
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import types
import wave
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_glossary_orig_norm_isolates_local_context_and_supports_apply(tmp_path):
    """منع تسرب سياق الكلمة المتكررة في الفويسات الطويلة مع حفظ السياق الأصلي محلياً بعد الاستبدالات الأطول."""
    import glossary

    p = tmp_path / "gl.json"
    doc = {
        "schema_version": 1,
        "entries": [
            {
                "id": "g_long",
                "patterns": ["فوتشامب"],
                "replacement": "FUT Champions",
                "kind": "spelling",
                "scope": "both",
                "status": "confirmed",
                "context_rules": [],
                "hits": 0,
                "created": "2026-12-08T00:00:00Z",
            },
            {
                "id": "g_short",
                "patterns": ["وانك"],
                "replacement": "Rank",
                "kind": "spelling",
                "scope": "polished_only",
                "status": "confirmed",
                "context_rules": [{"if_near_any": ["فوتشامب", "1"], "then": "apply"}],
                "hits": 0,
                "created": "2026-12-08T00:00:00Z",
            },
        ],
        "tombstones": [],
    }
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    g = glossary.Glossary(str(p))

    # حتى بعد استبدال «فوتشامب» → «FUT Champions»، السياق الأصلي يلتقط «فوتشامب» في الموضع الأول فقط دون تسريب للآخر
    sample = (
        "جبت وانك في فوتشامب من بدري اوي واحنا بنلعب مع بعض طول اليوم "
        "وبعدين بقولك وانت جاي بكرة وانك مش مركز ليه يا صاحبي"
    )
    out, n = g.apply(sample, target="polished", count_hits=False)
    assert n == 2
    assert out.startswith("جبت Rank في FUT Champions")
    assert out.endswith("وانك مش مركز ليه يا صاحبي")

    # علامة الترقيم الملاصقة لرمز قصير (len <= 3 مثل "1،") لا تمنع المطابقة
    punct_out, punct_n = g.apply("وانك 1، مبروك", target="polished", count_hits=False)
    assert punct_n == 1 and punct_out == "Rank 1، مبروك"


def test_bundled_glossary_json_has_141_entries_and_guest_vs_gist(tmp_path):
    """التأكد من توافق قواعد glossary.json الـ 141 وتمييز Guest (ألعاب) عن Gist (برمجة)."""
    import shutil
    import glossary

    copy_p = tmp_path / "glossary.json"
    shutil.copy2(ROOT / "glossary.json", copy_p)
    g = glossary.Glossary(str(copy_p))
    assert len(g.doc["entries"]) == 253

    guest_out, _ = g.apply("حساب جيست على البلايستيشن", target="polished", count_hits=False)
    assert "Guest" in guest_out and "Gist" not in guest_out

    gist_out, _ = g.apply("رفعت كود جيست على جيت هاب", target="polished", count_hits=False)
    assert "Gist" in gist_out and "Guest" not in gist_out

    # تغطية تعريبات الموديلات الصوتية (T1 و3.5) المكتشفة في الاختبار الحي
    asr_out, _ = g.apply("رفعت على الجيتاب وعملت ريستارت وشفت التوبيك في البرومطات بعد التنكيح", target="raw", count_hits=False)
    assert "GitHub" in asr_out and "restart" in asr_out and "topic" in asr_out and "Prompts" in asr_out and "التنقيح" in asr_out

    # تغطية g_157..g_162 المؤكدة من المالك (2026-12-20)
    new_out, _ = g.apply("جربت بري فيرسر و مهارة ديجليت سيتاب و الديجليت و Healthy Club و تيم ميل مع كنده", target="polished", count_hits=False)
    assert "PixVerse" in new_out and "delegate-setup" in new_out and "Delegate" in new_out
    assert "design-hillclimb" in new_out and "Temp-Mail" in new_out and "كِندة" in new_out
    gym_out, _ = g.apply("رحت الجيم في healthy club تمرين", target="polished", count_hits=False)
    assert "design-hillclimb" not in gym_out

    # تغطية g_163..g_168 المؤكدة من المالك (2026-12-20)
    m_out, _ = g.apply("جربت دوكو بتاع البطة و كلود هالك 5.5 و ستة لونا و كيمي كي 3 و لايت إل إل إم بروكسي وعملت رولد", target="polished", count_hits=False)
    assert "Doko بتاع البطة" in m_out and "Claude Haiku" in m_out and "و 6 Luna و" in m_out
    assert "Kimi K3" in m_out and "LiteLLM Proxy" in m_out and "Reload" in m_out
    # g_169: كل النطق الذي ظهر فعلاً في تفريغ فويسات المالك (2026-12-22)
    for heard in ("ريسيو بريست", "ريشيو ريسيت", "ratio preset", "Ratio Reset", "ريشيو بريست", "راشيو بريست",
                  "ريسيو ريسيت", "ريسيو ريست", "ريشيو ريست", "ريسيو فيرست", "ريشو فيرست"):
        r_out, _ = g.apply(f"ابحث الأول {heard} قبل ما نبني", target="polished", count_hits=False)
        assert r_out == "ابحث الأول Reuse-First قبل ما نبني"
    # «بريسيو ريسيت» = الباء + «ريسيو ريسيت» منذ إضافة الصيغة الثانية
    assert g.apply("اشتغل بريسيو ريسيت", target="polished", count_hits=False)[0] == "اشتغل بـ Reuse-First"
    # g_170..g_172 المؤكدة من المالك (2026-12-23)
    for said, want in (("لما عمل كومباكت وقف", "لما عمل Compact وقف"), ("بياخد الكونفاكت بس", "بياخد الـ Compact بس"),
                       ("بتفتح في الستريب", "بتفتح في الـ Startup"), ("شغال في اللب لا نهايه", "شغال في الـ Loop لا نهائي"),
                       ("اشتغلوا في لوب لا نهاية", "اشتغلوا في Loop لا نهائي"), ("اشترت باودر كومباكت", "اشترت باودر كومباكت"),
                       ("بناكل اللب والسوداني", "بناكل اللب والسوداني"), ("الموضوع بلا نهاية", "الموضوع بلا نهاية")):
        assert g.apply(said, target="polished", count_hits=False)[0] == want
    hulk_out, _ = g.apply("شفت فيلم هالك الأخضر", target="polished", count_hits=False)
    assert "Claude Haiku" not in hulk_out
    duck_person_out, _ = g.apply("رايح أسلم على بطة", target="polished", count_hits=False)
    assert "DuckDuckGo" not in duck_person_out


def test_transcribe_audio_file_opus_mime_and_shadowed_guards(tmp_path, monkeypatch):
    """دعم امتداد .opus كـ audio/ogg وصمود _extract_text_interactions لو وُجد موديول guards آخر محجوباً."""
    import transcriber

    opus = tmp_path / "voice.opus"
    opus.write_bytes(b"OggS-dummy")
    seen = {}
    monkeypatch.setattr(
        transcriber,
        "transcribe_audio_bytes",
        lambda b, mime: seen.update({"bytes": b, "mime": mime}) or ("نص", "gemini-3.6-flash", "k1"),
    )
    txt, model, key_name = transcriber.transcribe_audio_file(str(opus))
    assert (txt, model, key_name) == ("نص", "gemini-3.6-flash", "k1")
    assert seen["mime"] == "audio/ogg"

    dummy_guards = types.ModuleType("guards")
    monkeypatch.setitem(sys.modules, "guards", dummy_guards)
    monkeypatch.delitem(sys.modules, "_vt_guards_local", raising=False)
    tagged = transcriber._extract_text_interactions(
        {
            "steps": [
                {
                    "content": [
                        {
                            "type": "text",
                            "text": "أهلاً بيك تمام الحمد لله",
                            "annotations": [
                                {"start_index": 0, "end_index": 9, "speaker": "spk_0"},
                                {"start_index": 10, "end_index": 24, "speaker": "spk_1"},
                            ],
                        }
                    ]
                }
            ]
        }
    )
    assert "🗣️1:" in tagged and "🗣️2:" in tagged and "أهلاً بيك" in tagged


def test_fc_business_role_in_roles_json_fits_layer_a_budget(fresh_env):
    """دور fc_business الاختياري في roles.json متوافق مع ميزانية TRANSCRIBE_LAYER_A_MAX_CHARS."""
    import shutil
    import prompts
    from config import Config

    roles_path = ROOT / "roles.json"
    if not roles_path.is_file():
        pytest.skip("roles.json غير موجود محلياً")
    shutil.copy2(roles_path, Config.ROLES_FILE)
    prompts.reset_cache()
    roles = prompts.all_roles()
    assert "fc_business" in roles and "general" in roles
    assert prompts.layer_a_extra_len("fc_business", "PS5, USDT") <= Config.TRANSCRIBE_LAYER_A_MAX_CHARS


def test_vad_gate_thresholds_sha256_silence_and_bytes(tmp_path):
    """اختبار Silero VAD: عتبات القرار + حماية SHA-256 + fail_open + فحص الصمت من الذاكرة."""
    import vad_gate

    assert vad_gate.evaluate_vad_probabilities([0.8] * 15, threshold=0.35, min_speech_ms=450.0)["has_speech"] is True
    assert vad_gate.evaluate_vad_probabilities([0.9] * 10, threshold=0.35, min_speech_ms=450.0)["has_speech"] is False
    assert vad_gate.evaluate_vad_probabilities([0.1] * 30, threshold=0.35, min_speech_ms=450.0)["has_speech"] is False

    # بصمة نموذج مفسدة ترفع خطأ داخل الجلسة لكن نقطة الدخول الآمنة ترجع fail_open
    bad_onnx = tmp_path / "bad.onnx"
    bad_onnx.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="onnx_sha256_mismatch"):
        vad_gate._get_onnx_session(bad_onnx)
    fo = vad_gate.check_voice_bytes(b"corrupt-audio", mime_type="audio/ogg", model_path=bad_onnx)
    assert fo["status"] == "fail_open" and fo["has_speech"] is True

    # لو onnxruntime + numpy + models/silero_vad.onnx متاحة: ملف WAV صامت يُرفض محلياً status=ok, has_speech=False
    model_p = ROOT / "models" / "silero_vad.onnx"
    if (
        model_p.is_file()
        and importlib.util.find_spec("onnxruntime") is not None
        and importlib.util.find_spec("numpy") is not None
    ):
        sil_wav = tmp_path / "silence.wav"
        with wave.open(str(sil_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 16000)
        res_file = vad_gate.check_voice_file(sil_wav, model_path=model_p)
        res_bytes = vad_gate.check_voice_bytes(sil_wav.read_bytes(), mime_type="audio/wav", model_path=model_p)
        assert res_file["status"] == "ok" and res_file["has_speech"] is False
        assert res_bytes["status"] == "ok" and res_bytes["has_speech"] is False


def test_telegram_process_job_skips_confirmed_silence_without_calling_gemini(fresh_env, monkeypatch):
    """عند تأكيد صمت الصوت عبر VAD، يتخطى process_job التفريغ ويُسجل skipped (terminal) بدون نداء Gemini."""
    import importlib
    import jobs
    import telegram_bot
    import voice_queue
    from config import Config

    importlib.reload(telegram_bot)
    telegram_bot.key_manager = fresh_env.key_manager
    monkeypatch.setattr(Config, "VAD_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(telegram_bot, "_download_with_retry", lambda *a, **kw: b"dummy-audio")
    sent = []
    monkeypatch.setattr(
        telegram_bot,
        "send_telegram_message",
        lambda token, chat_id, text, **kw: sent.append(text) or True,
    )
    monkeypatch.setattr(
        telegram_bot,
        "transcribe_audio_bytes_ex",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("يجب ألا يُستدعى Gemini للصوت الصامت")),
    )
    import vad_gate
    monkeypatch.setattr(
        vad_gate,
        "check_voice_bytes",
        lambda *a, **kw: {"status": "ok", "has_speech": False, "speech_ms": 0.0, "reason": "no_speech"},
    )

    job = voice_queue.Job(
        source="telegram",
        file_id="F1",
        mime_type="audio/ogg",
        label="voice",
        chat_id="1",
        message_id=77,
        file_unique_id="U1",
        meta={"token": "TOK"},
        job_id="vad_sil_01",
    )
    jobs.record(job.job_id, "received", chat_id="1", message_id=77, file_id="F1")
    out = telegram_bot.process_job(job)
    assert out["skipped_silence"] is True
    assert any("صامت" in m for m in sent)
    assert not any(j["job_id"] == "vad_sil_01" for j in jobs.pending_jobs())


def test_vad_early_exit_stops_chunks_and_clears_reaction_and_covers_web(fresh_env, monkeypatch):
    """التحقق من Early-Exit على 15 إطار (480ms) ومسح ريأكشن 👀 ودعم صيغ الموبايل ومسار الويب."""
    import importlib
    import numpy as np
    import telegram_bot
    import vad_gate
    import voice_queue
    from config import Config

    class _FakeInput:
        def __init__(self, name):
            self.name = name

    class _MockStreamingSession:
        def __init__(self):
            self.calls = 0

        def get_inputs(self):
            return [_FakeInput("input"), _FakeInput("state"), _FakeInput("sr")]

        def get_outputs(self):
            return [_FakeInput("output"), _FakeInput("stateN")]

        def run(self, out_names, feeds):
            self.calls += 1
            return [np.array([[0.95]], dtype=np.float32), feeds["state"]]

    sess = _MockStreamingSession()
    long_samples = np.zeros(vad_gate.FRAME_SAMPLES * 50, dtype=np.float32)
    res = vad_gate.run_vad_on_samples(long_samples, session=sess, threshold=0.35, min_speech_ms=450.0)
    assert res["has_speech"] is True and res["early_exit"] is True
    assert sess.calls == 15  # 15 * 32ms = 480ms >= 450ms؛ لم يكمل 50 إطاراً

    for mime in ("video/quicktime", "audio/x-m4a", "audio/amr", "video/webm"):
        assert mime in vad_gate._MIME_TO_EXT

    # التحقق من مسح ريأكشن 👀 عند رفض فويس تليجرام + تخطي مسار الويب عند الصمت
    importlib.reload(telegram_bot)
    telegram_bot.key_manager = fresh_env.key_manager
    monkeypatch.setattr(Config, "VAD_ALLOW_IN_TESTS", True)
    monkeypatch.setattr(Config, "REACTION_ENABLED", True)
    reactions = []
    monkeypatch.setattr(
        telegram_bot,
        "set_reaction",
        lambda token, cid, mid, emoji=None: reactions.append(emoji) or True,
    )
    monkeypatch.setattr(telegram_bot, "_download_with_retry", lambda *a, **kw: b"dummy-audio")
    monkeypatch.setattr(telegram_bot, "send_telegram_message", lambda *a, **kw: True)
    monkeypatch.setattr(
        vad_gate,
        "check_voice_bytes",
        lambda *a, **kw: {"status": "ok", "has_speech": False, "speech_ms": 0.0, "reason": "no_speech"},
    )

    tg_job = voice_queue.Job(
        source="telegram", file_id="F2", mime_type="audio/ogg", label="voice",
        chat_id="1", message_id=88, file_unique_id="U2", meta={"token": "TOK"}, job_id="vad_react_1",
    )
    out_tg = telegram_bot.process_job(tg_job)
    assert out_tg["skipped_silence"] is True and reactions == [""]

    web_job = voice_queue.Job(
        source="web", file_id=None, mime_type="audio/webm", label="web",
        chat_id=None, message_id=None, meta={"audio_bytes": b"silent", "transcribe_fn": lambda *a: (_ for _ in ()).throw(AssertionError("called"))},
        job_id="vad_web_1",
    )
    out_web = telegram_bot.process_job(web_job)
    assert out_web["skipped_silence"] is True


def test_glossary_diacritics_al_prefix_hints_order_and_parse_args(tmp_path):
    """التشكيل + السوابق المركبة + حفظ الـ التعريف دون همزات + ترتيب التلميحات بالـ hits + أسبقية = على :."""
    import shutil
    import glossary

    p = tmp_path / "glossary.json"
    shutil.copy2(ROOT / "glossary.json", p)
    g = glossary.Glossary(str(p))

    out1, n1 = g.apply("جَرَّبْتُ مُودِيلٌ وشَلَبِيً وَفُوتْشَامْبِلْ وبالموديل وكالموديل", target="polished", count_hits=False)
    assert n1 == 5
    assert "Model" in out1 and "ChatGPT" in out1 and "FUT Champions" in out1
    assert "وبالـ Model" in out1 and "وكالـ Model" in out1
    assert "ٌ" not in out1 and "ً" not in out1

    # منع ابتلاع «ال» في g_112 دون تحريف كلمات مجردة أو كلمات تبدأ بهمزة أ/إ
    out_fut, _ = g.apply("لعبت الفوت والفوتشامبل ووالفوت وفوت علينا", target="polished", count_hits=False)
    assert "الـ FUT" in out_fut and "والـ FUT" in out_fut and "فوت علينا" in out_fut

    g.add("أليكسا", "Alexa", kind="spelling")
    out_alexa, _ = g.apply("شغّل أليكسا", target="raw", count_hits=False)
    assert out_alexa == "شغّل Alexa"

    # parse_add_args يفضّل = و -> على :
    assert glossary.Glossary.parse_add_args("127.0.0.1:8000 = LocalServer") == ("127.0.0.1:8000", "LocalServer")
    assert glossary.Glossary.parse_add_args("موضوع: test -> TopicTag") == ("موضوع: test", "TopicTag")

    # ترتيب hints_for_prompt يقدّم الأعلى hits
    e_zero = g.find("g_008")
    e_high = g.find("g_017")
    e_zero["hits"] = 0
    e_high["hits"] = 99
    top_hints = g.hints_for_prompt(limit=3)
    assert "JSON" in top_hints


def test_web_root_token_redirects_sets_cookie_and_netsession_compat(fresh_env, monkeypatch):
    """redirect ?token= من / وإخفاؤه في cookie + احترام netsession.post_compat للنداء الحقيقي والموك."""
    import http.client
    import importlib
    import threading
    from http.server import HTTPServer
    import requests
    import netsession
    import web_service
    from config import Config

    assert Config.MAX_UPLOAD_MB == 20
    importlib.reload(web_service)
    monkeypatch.setattr(web_service.Config, "WEB_ACCESS_TOKEN", "s3cret")
    monkeypatch.setattr(web_service.WebRequestHandler, "_is_local", lambda self: False)

    httpd = HTTPServer(("127.0.0.1", 0), web_service.WebRequestHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/?token=s3cret")
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 302
        assert resp.getheader("Location") == "/"
        assert "HttpOnly" in (resp.getheader("Set-Cookie") or "")
        conn.close()
    finally:
        httpd.shutdown()

    import requests.api as req_api
    called = []
    monkeypatch.setattr(netsession, "post", lambda url, **kw: called.append(("netsession", url)) or "ns_ok")
    assert netsession.post_compat("https://x.test", post_override=req_api.post) == "ns_ok"
    with pytest.raises(AssertionError, match="forbidden"):
        netsession.post_compat("https://x.test", post_override=requests.post)
    assert netsession.post_compat("https://x.test", post_override=lambda url, **kw: "mock_ok") == "mock_ok"
    assert called == [("netsession", "https://x.test")]


@pytest.mark.parametrize("said, wanted", [
    ("فكرة إنك تخش على خمس خمسات، تلات خمسات، لينكند، بتاع المشاريع", "فكرة إنك تخش على خمسات، LinkedIn، بتاع المشاريع"),
    ("ممكن بـ مستقل أو ثلاث خمسات أو خمس خمسات ده", "ممكن بـ مستقل أو خمسات ده"),
    ("مشاريع للناس زي إنسكت، زي كده", "مشاريع للناس زي Instinct، زي كده"),
    ("جرّب scraper cloud في الكود", "جرّب cloudscraper في الكود"),
    ("cloudscraper، أو scraper cloud مش فاكر", "cloudscraper، أو scraper cloud مش فاكر"),
    ("معايا خمس خمسات جنيه فكة", "معايا خمس خمسات جنيه فكة"),
    ("تلات خمسات يبقوا كام", "تلات خمسات يبقوا كام"),
    ("انسكت عليه كتير في المشروع", "انسكت عليه كتير في المشروع"),
])
def test_t191_words(tmp_path, said, wanted):
    import glossary
    path = tmp_path / "gl.json"
    shutil.copy2(ROOT / "glossary.json", path)
    assert glossary.Glossary(str(path)).apply(said, "polished", False)[0] == wanted
