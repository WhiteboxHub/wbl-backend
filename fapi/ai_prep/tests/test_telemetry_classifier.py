"""Unit tests for deterministic audio & video telemetry classification and slim prompt wiring."""

import json
import pytest

from fapi.ai_prep.core.llm_evaluation.engine import EvalEngine
from fapi.ai_prep.core.llm_evaluation.telemetry_classifier import (
    classify_audio_telemetry,
    classify_video_telemetry,
    merge_audio_evaluation,
    merge_video_evaluation,
)
from fapi.ai_prep.core.scores_engine import ScoresEngine


def test_audio_classifier_strong_profile():
    res = classify_audio_telemetry(
        {
            "speaking_pace_wpm": 140,
            "avg_volume_db": -18.0,
            "mean_pitch_hz": 165.0,
            "silence_ratio_pct": 18.0,
            "filler_rate_per_min": 1.0,
            "pause_count": 2,
            "speaking_duration_seconds": 60.0,
            "background_noise_level": "LOW",
            "clipping_detected": False,
        }
    )
    assert res["summary"]["overall_readiness"] == "STRONG"
    assert res["summary"]["confidence_in_reading"] == "HIGH"
    for key in ("confidence_vocal_presence", "fluency", "pace", "volume", "filler_word_usage", "pausing"):
        assert res["factors"][key]["status"] == "STRONG"


def test_audio_classifier_short_duration_and_clipping():
    res = classify_audio_telemetry(
        {
            "speaking_pace_wpm": 140,
            "avg_volume_db": -5.0,
            "mean_pitch_hz": 150.0,
            "silence_ratio_pct": 15.0,
            "filler_rate_per_min": 1.0,
            "pause_count": 1,
            "speaking_duration_seconds": 10.0,
            "background_noise_level": "HIGH",
            "clipping_detected": True,
        }
    )
    assert res["summary"]["overall_readiness"] == "INSUFFICIENT_DATA"
    assert res["summary"]["confidence_in_reading"] == "LOW"
    assert res["factors"]["pace"]["status"] == "INSUFFICIENT_DATA"
    assert res["factors"]["volume"]["status"] == "NEEDS_WORK"
    assert res["factors"]["volume"]["reliability"] == "UNRELIABLE"


def test_video_classifier_tracking_dependency_rule():
    res = classify_video_telemetry(
        {
            "is_video_mode": True,
            "face_visibility_pct": 60.0,
            "eye_contact_pct": 85.0,
            "screen_attention_pct": 90.0,
            "distraction_level_pct": 10.0,
            "stress_level": "Normal",
        }
    )
    assert res["summary"]["confidence_in_reading"] == "LOW"
    assert res["factors"]["camera_framing_centering"]["status"] == "NEEDS_WORK"
    assert res["factors"]["camera_angle_gaze_alignment"]["status"] == "INSUFFICIENT_DATA"
    assert res["factors"]["primary_display_orientation"]["status"] == "INSUFFICIENT_DATA"
    assert res["factors"]["off_screen_gaze_duration"]["status"] == "INSUFFICIENT_DATA"
    assert res["factors"]["observable_physical_tension"]["status"] == "STRONG"


def test_merge_and_validate_audio_and_video():
    engine = EvalEngine()
    audio_prompt = engine.build_audio_prompt(
        {
            "speaking_pace_wpm": 135,
            "avg_volume_db": -20.0,
            "silence_ratio_pct": 15.0,
            "filler_rate_per_min": 1.5,
            "pause_count": 2,
            "speaking_duration_seconds": 60.0,
        }
    )
    assert "deterministic_classification" in audio_prompt
    assert "overall_readiness: STRONG" in audio_prompt["user_prompt"]

    llm_audio_prose = {
        "audio_evaluation": {
            "summary": {
                "confidence_rationale": "60s clean sample.",
                "executive_summary": "You spoke at a steady pace.",
                "primary_vocal_strength": "Steady pacing",
                "primary_vocal_gap": None,
            },
            "factors": {
                "pace": {"status": "NEEDS_WORK", "observation": "Your pace was 135 WPM."},
            },
            "recording_environment_context": {"noise_impact_observation": "Low ambient noise."},
            "key_findings": [{"factor": "Pace", "finding": "135 WPM", "why_it_matters": "Clear delivery."}],
        }
    }
    merged_audio = merge_audio_evaluation(audio_prompt["deterministic_classification"], llm_audio_prose)
    # Python deterministic status must remain authoritative over LLM prose
    assert merged_audio["factors"]["pace"]["status"] == "STRONG"
    assert merged_audio["factors"]["pace"]["observation"] == "Your pace was 135 WPM."

    val_audio = ScoresEngine().validate_and_parse(json.dumps({"audio_evaluation": merged_audio}))
    assert val_audio["is_valid"] is True

    video_prompt = engine.build_video_prompt(
        {
            "is_video_mode": True,
            "face_visibility_pct": 95.0,
            "eye_contact_pct": 75.0,
            "screen_attention_pct": 80.0,
            "distraction_level_pct": 15.0,
            "stress_level": "Normal",
        }
    )
    merged_video = merge_video_evaluation(video_prompt["deterministic_classification"], {"video_evaluation": {}})
    val_video = ScoresEngine().validate_and_parse(json.dumps({"video_evaluation": merged_video}))
    assert val_video["is_valid"] is True


def test_technical_transcript_extraction_and_injection():
    from fapi.ai_prep.orchestrator.llm_orchestrator import (
        _extract_question_transcripts,
        _inject_technical_transcripts,
    )

    questions = [
        {"id": 0, "question_text": "Zero ID question.", "transcript": "Zero ID answer."},
        {"id": 101, "question_text": "Explain Python GIL.", "transcript": "The GIL is a mutex."},
        {"id": 102, "question_text": "What is SQL indexing?"},
        {"id": 103, "question_text": "What is Redis?"},
    ]
    full_text = (
        "[Question 1: Zero ID question.]\nZero ID answer.\n\n"
        "[Question 2: Explain Python GIL.]\nThe GIL is a mutex.\n\n"
        "[Question 3: What is SQL indexing?]\nB-trees speed up lookups.\n\n"
        "[Question 4: What is Redis?]\n[No response or skipped by candidate]"
    )

    mapping = _extract_question_transcripts(questions, full_text)
    assert mapping == {
        "0": "Zero ID answer.",
        "101": "The GIL is a mutex.",
        "102": "B-trees speed up lookups.",
        "103": "",
    }

    payload = {
        "technical_evaluation": {
            "question_evaluations": [
                {"question_id": 0, "rating": "GOOD"},
                {"question_id": 101, "rating": "GOOD"},
                {"question_id": 102, "rating": "EXCELLENT"},
                {"question_id": 103, "rating": "POOR"},
            ]
        }
    }
    _inject_technical_transcripts(payload, mapping)
    q_evals = payload["technical_evaluation"]["question_evaluations"]
    assert q_evals[0]["transcript"] == "Zero ID answer."
    assert q_evals[1]["transcript"] == "The GIL is a mutex."
    assert q_evals[2]["transcript"] == "B-trees speed up lookups."
    assert q_evals[3]["transcript"] == ""
