# -*- coding: utf-8 -*-
"""اختبارات دمج gemini-transcribe-1 وترتيب الموديلات المرن وتصليح multi-part وglossary."""

import importlib
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import glossary
import panel
import settings
import transcriber


def test_default_model_order_and_short_aliases(fresh_env, monkeypatch):
    monkeypatch.delenv("MODELS_ORDER", raising=False)
    importlib.reload(config)
    assert config.Config.MODELS == [
        "gemini-3.6-flash",
        "gemini-transcribe-1",
        "gemini-3.5-transcribe",
    ]
    assert config.Config.MODEL_DAILY_QUOTA["gemini-transcribe-1"] == 300
    assert config.Config.MODEL_TRANSPORT["gemini-transcribe-1"] == "transcribe_config"

    # اختصارات MODELS_ORDER تعمل فوراً
    monkeypatch.setenv("MODELS_ORDER", "1,3.6,3.5")
    importlib.reload(config)
    assert config.Config.MODELS == [
        "gemini-transcribe-1",
        "gemini-3.6-flash",
        "gemini-3.5-transcribe",
    ]


def test_runtime_hot_swap_models_order_and_t1_settings_persist(fresh_env):
    settings.reset_cache()
    ok, val = panel.validate_setting("models_order", "1,3.5,3.6")
    assert ok is True
    assert val == "gemini-transcribe-1,gemini-3.5-transcribe,gemini-3.6-flash"
    _old, new = panel.apply_setting("models_order", val)
    assert "transcribe-1,3.5-transcribe,3.6-flash" == new
    assert config.Config.MODELS == [
        "gemini-transcribe-1",
        "gemini-3.5-transcribe",
        "gemini-3.6-flash",
    ]

    ok_bad, _msg = panel.validate_setting("models_order", "unknown_x,fake_y")
    assert ok_bad is False

    ok_m, m_val = panel.validate_setting("transcribe_mode", "SMART")
    assert ok_m and m_val == "smart"
    panel.apply_setting("transcribe_mode", m_val)
    assert config.Config.TRANSCRIBE_1_MODE == "SMART"

    # محاكاة إعادة إقلاع: settings.json يعيد الترتيب والوضع تلقائياً
    config.Config.MODELS = ["gemini-3.6-flash", "gemini-transcribe-1", "gemini-3.5-transcribe"]
    config.Config.TRANSCRIBE_1_MODE = "VERBATIM"
    settings.reset_cache()
    applied = panel.apply_persisted_overrides()
    assert applied >= 2
    assert config.Config.MODELS[0] == "gemini-transcribe-1"
    assert config.Config.TRANSCRIBE_1_MODE == "SMART"


def test_transcriber_multipart_extract_and_diarization(fresh_env):
    # 1) فويس طويل مقسّم على أجزاء متعددة لا يضيع بعد parts[0]
    resp_multi = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "حاسس لسه في حاجات ناقصة.", "audioTranscription": {"text": "حاسس لسه في حاجات ناقصة.", "languageCode": "ar"}},
                        {"text": "تمام؟", "audioTranscription": {"text": "تمام؟", "languageCode": "ar"}},
                        {"text": "وكمان نراجع كل الجوانب.", "audioTranscription": {"text": "وكمان نراجع كل الجوانب.", "languageCode": "ar"}},
                    ]
                }
            }
        ]
    }
    full = transcriber._extract_text(resp_multi)
    assert "حاسس لسه في حاجات ناقصة." in full
    assert "تمام؟" in full
    assert "وكمان نراجع كل الجوانب." in full

    # 2) متحدث واحد (مونولوج) لا يطبع 🗣️1:، بينما متحدثان متمايزان يُنسّقان بـ 🗣️1/🗣️2
    mono = {
        "candidates": [{"content": {"parts": [{"text": "أهلاً", "audioTranscription": {"text": "أهلاً", "speakerLabel": "spk:0"}}]}}]
    }
    assert transcriber._extract_text(mono) == "أهلاً"

    multi_spk = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "أخبار الشغل إيه؟", "audioTranscription": {"text": "أخبار الشغل إيه؟", "speakerLabel": "spk:0"}},
                        {"text": "كله تمام يا صاحبي.", "audioTranscription": {"text": "كله تمام يا صاحبي.", "speakerLabel": "spk:1"}},
                    ]
                }
            }
        ]
    }
    tagged = transcriber._extract_text(multi_spk)
    assert "🗣️1: أخبار الشغل إيه؟" in tagged
    assert "🗣️2: كله تمام يا صاحبي." in tagged


def test_transcribe_1_payload_respects_mutual_exclusion_and_no_wasted_prompt(fresh_env, monkeypatch, tmp_path):
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shutil.copy2(os.path.join(root_dir, "glossary.json"), config.Config.GLOSSARY_FILE)

    monkeypatch.setattr(transcriber, "_is_speakers_enabled", lambda: False)
    payload_vocab = transcriber._build_payload("QUJD", "audio/mp4", "gemini-transcribe-1", context_text="سياق جلسة")
    # لا يُرسل برومبت نصي مهمل افتراضياً
    assert len(payload_vocab["contents"][0]["parts"]) == 1
    at_cfg = payload_vocab["generationConfig"]["audioTranscriptionConfig"]
    assert at_cfg["mode"] == "VERBATIM"
    assert "languageCodes" not in at_cfg
    assert "diarization" not in at_cfg
    assert isinstance(at_cfg.get("customVocabulary"), list) and "GitHub" in at_cfg["customVocabulary"]

    # عند تفعيل المتحدثين: يفعّل diarization ويحذف customVocabulary منعاً لخطأ 400
    monkeypatch.setattr(transcriber, "_is_speakers_enabled", lambda: True)
    payload_spk = transcriber._build_payload("QUJD", "audio/mp4", "gemini-transcribe-1")
    at_spk = payload_spk["generationConfig"]["audioTranscriptionConfig"]
    assert at_spk.get("diarization") is True
    assert "customVocabulary" not in at_spk
