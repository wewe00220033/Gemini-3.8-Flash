# -*- coding: utf-8 -*-
"""اختبارات التحسينات المنقولة والمحدّثة: القاموس (then:apply + عزل السياق) و.opus وfc_business وSilero VAD."""
import importlib.util
import json
import os
import pathlib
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
    assert len(g.doc["entries"]) == 141

    guest_out, _ = g.apply("حساب جيست على البلايستيشن", target="polished", count_hits=False)
    assert "Guest" in guest_out and "Gist" not in guest_out

    gist_out, _ = g.apply("رفعت كود جيست على جيت هاب", target="polished", count_hits=False)
    assert "Gist" in gist_out and "Guest" not in gist_out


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
