"""
Deterministic Telemetry Classifiers for Audio & Video Evaluation
=================================================================
Moves rigid numeric threshold classification and rollup logic out of LLM prompts
into deterministic Python, reducing prompt token usage and improving reliability
across all LLM providers (Ollama, OpenRouter Free, and paid frontier models).
"""

import math
from typing import Any, Dict, List, Optional, Tuple


def _is_valid_pct(value: Any) -> bool:
    """Returns True if value is a finite number in [0.0, 100.0]."""
    if value is None or isinstance(value, bool):
        return False
    try:
        num = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num) and 0.0 <= num <= 100.0


def classify_audio_telemetry(sanitized: Dict[str, Any]) -> Dict[str, Any]:
    """
    Deterministically classifies the 9 sanitized audio telemetry metrics into
    factor statuses, reliability levels, and overall_readiness matching the
    standard audio_evaluation schema.
    """
    wpm = int(sanitized.get("speaking_pace_wpm", 0))
    vol = float(sanitized.get("avg_volume_db", -20.0))
    silence = float(sanitized.get("silence_ratio_pct", 0.0))
    fillers = float(sanitized.get("filler_rate_per_min", 0.0))
    pauses = int(sanitized.get("pause_count", 0))
    duration = float(sanitized.get("speaking_duration_seconds", 0.0))
    noise = str(sanitized.get("background_noise_level", "LOW")).upper()
    clipping = bool(sanitized.get("clipping_detected", False))

    short_duration = duration < 15.0
    high_noise = noise == "HIGH"
    pause_rate = (pauses / duration) * 60.0 if duration > 0 else 0.0

    # Individual signal bands
    if fillers < 2.0:
        filler_band = "STRONG"
    elif fillers <= 5.0:
        filler_band = "ADEQUATE"
    else:
        filler_band = "NEEDS_WORK"

    if 10.0 <= silence <= 25.0:
        silence_band = "STRONG"
    elif (8.0 <= silence < 10.0) or (25.0 < silence <= 40.0):
        silence_band = "ADEQUATE"
    else:
        silence_band = "NEEDS_WORK"

    if pause_rate < 3.0:
        pause_rate_band = "STRONG"
    elif pause_rate <= 5.0:
        pause_rate_band = "ADEQUATE"
    else:
        pause_rate_band = "NEEDS_WORK"

    # 1. Pace
    if short_duration:
        pace_status, pace_rel = "INSUFFICIENT_DATA", "UNRELIABLE"
        pace_note: Optional[str] = "Speaking duration is under 15 seconds."
    else:
        if 120 <= wpm <= 160:
            pace_status = "STRONG"
        elif (100 <= wpm <= 119) or (161 <= wpm <= 180):
            pace_status = "ADEQUATE"
        else:
            pace_status = "NEEDS_WORK"

        if wpm < 100 and silence < 15.0:
            pace_rel = "CAUTION"
            pace_note = "Low WPM alongside low silence ratio may indicate ASR word-count underestimation."
        else:
            pace_rel = "HIGH"
            pace_note = None

    # 2. Volume
    if clipping:
        vol_status, vol_rel = "NEEDS_WORK", "UNRELIABLE"
        vol_note: Optional[str] = "Microphone clipping distortion detected."
    else:
        if -26.0 <= vol <= -14.0:
            vol_status = "STRONG"
        elif (-35.0 <= vol < -26.0) or (-14.0 < vol <= -10.0):
            vol_status = "ADEQUATE"
        else:
            vol_status = "NEEDS_WORK"
        vol_rel, vol_note = "HIGH", None

    # 3. Filler Word Usage
    filler_status = filler_band
    if fillers < 1.0 and (pause_rate > 5.0 or silence > 40.0 or silence < 8.0):
        filler_rel = "CAUTION"
        filler_note: Optional[str] = "ASR may under-detect disfluencies when pause or silence metrics indicate hesitation."
    else:
        filler_rel, filler_note = "HIGH", None

    # 4. Pausing
    if short_duration:
        pausing_status, pausing_rel = "INSUFFICIENT_DATA", "UNRELIABLE"
        pausing_note: Optional[str] = "Speaking duration is under 15 seconds."
    else:
        if silence_band == "STRONG" and pause_rate_band == "STRONG":
            pausing_status = "STRONG"
        elif silence_band == "NEEDS_WORK" and pause_rate_band == "NEEDS_WORK":
            pausing_status = "ADEQUATE" if high_noise else "NEEDS_WORK"
        else:
            pausing_status = "ADEQUATE"

        if high_noise:
            pausing_rel = "CAUTION"
            pausing_note = "HIGH ambient noise can interfere with silence and pause detection."
        else:
            pausing_rel, pausing_note = "HIGH", None

    # 5. Fluency (composite: filler_band, silence_band, pause_rate_band)
    if short_duration:
        fluency_status, fluency_rel = "INSUFFICIENT_DATA", "UNRELIABLE"
        fluency_note: Optional[str] = "Speaking duration is under 15 seconds."
    else:
        fluency_signals = [filler_band, silence_band, pause_rate_band]
        f_strong = fluency_signals.count("STRONG")
        f_nw = fluency_signals.count("NEEDS_WORK")
        if f_strong >= 2 and f_nw == 0:
            fluency_status = "STRONG"
        elif f_nw >= 2:
            fluency_status = "NEEDS_WORK"
        else:
            fluency_status = "ADEQUATE"

        if high_noise or filler_rel == "CAUTION":
            fluency_rel = "CAUTION"
            fluency_note = pausing_note or filler_note
        else:
            fluency_rel, fluency_note = "HIGH", None

    # 6. Confidence / Vocal Presence (composite: vol_status, pace_status, filler_band; pitch is supporting)
    if short_duration:
        conf_status, conf_rel = "INSUFFICIENT_DATA", "UNRELIABLE"
        conf_note: Optional[str] = "Speaking duration is under 15 seconds."
    else:
        conf_signals = [vol_status, pace_status, filler_band]
        c_strong = conf_signals.count("STRONG")
        c_nw = conf_signals.count("NEEDS_WORK")
        if c_nw >= 2:
            conf_status = "NEEDS_WORK"
        elif c_strong >= 2 and c_nw == 0:
            conf_status = "STRONG"
        else:
            conf_status = "ADEQUATE"

        if clipping:
            conf_rel, conf_note = "UNRELIABLE", "Audio clipping distortion affects vocal presence reading."
        elif pace_rel == "CAUTION":
            conf_rel, conf_note = "CAUTION", pace_note
        else:
            conf_rel, conf_note = "HIGH", None

    # Overall rollup
    all_statuses = [conf_status, fluency_status, pace_status, vol_status, filler_status, pausing_status]
    insuff_cnt = all_statuses.count("INSUFFICIENT_DATA")
    nw_cnt = all_statuses.count("NEEDS_WORK")
    strong_cnt = all_statuses.count("STRONG")

    if short_duration or insuff_cnt >= 2:
        overall_readiness = "INSUFFICIENT_DATA"
    elif nw_cnt >= 2:
        overall_readiness = "NEEDS_WORK"
    elif strong_cnt >= 4 and nw_cnt == 0:
        overall_readiness = "STRONG"
    else:
        overall_readiness = "ADEQUATE"

    if short_duration or clipping:
        confidence_in_reading = "LOW"
    elif high_noise or pace_rel == "CAUTION" or filler_rel == "CAUTION":
        confidence_in_reading = "MEDIUM"
    else:
        confidence_in_reading = "HIGH"

    return {
        "summary": {
            "overall_readiness": overall_readiness,
            "confidence_in_reading": confidence_in_reading,
            "confidence_rationale": "",
            "executive_summary": "",
            "primary_vocal_strength": "",
            "primary_vocal_gap": None,
        },
        "factors": {
            "confidence_vocal_presence": {
                "status": conf_status,
                "reliability": conf_rel,
                "reliability_note": conf_note,
                "observation": "",
            },
            "fluency": {
                "status": fluency_status,
                "reliability": fluency_rel,
                "reliability_note": fluency_note,
                "observation": "",
            },
            "pace": {
                "status": pace_status,
                "reliability": pace_rel,
                "reliability_note": pace_note,
                "wpm_recorded": wpm,
                "observation": "",
            },
            "volume": {
                "status": vol_status,
                "reliability": vol_rel,
                "reliability_note": vol_note,
                "avg_volume_db": vol,
                "observation": "",
            },
            "filler_word_usage": {
                "status": filler_status,
                "reliability": filler_rel,
                "reliability_note": filler_note,
                "filler_rate_per_min": fillers,
                "observation": "",
            },
            "pausing": {
                "status": pausing_status,
                "reliability": pausing_rel,
                "reliability_note": pausing_note,
                "silence_ratio_pct": silence,
                "pause_count": pauses,
                "observation": "",
            },
        },
        "recording_environment_context": {
            "background_noise_level": noise,
            "clipping_detected": clipping,
            "speaking_duration_seconds": duration,
            "noise_impact_observation": "",
        },
        "key_findings": [],
    }


def _classify_video_pct(
    value: Any,
    strong_fn,
    adequate_fn,
) -> Tuple[str, Optional[float]]:
    if not _is_valid_pct(value):
        return "INSUFFICIENT_DATA", None
    num = round(float(value), 1)
    if strong_fn(num):
        return "STRONG", num
    if adequate_fn(num):
        return "ADEQUATE", num
    return "NEEDS_WORK", num


def classify_video_telemetry(sanitized: Dict[str, Any]) -> Dict[str, Any]:
    """
    Deterministically classifies the 5 sanitized video telemetry metrics into
    factor statuses and reliability levels matching the standard video_evaluation schema.
    """
    face_raw = sanitized.get("face_visibility_pct")
    eye_raw = sanitized.get("eye_contact_pct")
    screen_raw = sanitized.get("screen_attention_pct")
    distract_raw = sanitized.get("distraction_level_pct")
    stress_raw = sanitized.get("stress_level", "Normal")

    face_valid = _is_valid_pct(face_raw)
    face_val = round(float(face_raw), 1) if face_valid else 0.0

    all_pcts_valid = all(_is_valid_pct(v) for v in (face_raw, eye_raw, screen_raw, distract_raw))
    if not face_valid or face_val < 70.0 or not all_pcts_valid:
        base_rel = "LOW"
        low_vis_note: Optional[str] = "Face visibility below 70% or invalid telemetry reduces tracking reliability."
    elif face_val >= 90.0:
        base_rel = "HIGH"
        low_vis_note = None
    else:
        base_rel = "MEDIUM"
        low_vis_note = "Moderate face visibility (70.0%-89.9%) introduces minor tracking uncertainty."

    framing_status, framing_num = _classify_video_pct(
        face_raw, lambda v: v >= 90.0, lambda v: 70.0 <= v < 90.0
    )

    # Tracking dependency rule: if face_visibility_pct < 70.0%, gaze/orientation/distraction -> INSUFFICIENT_DATA
    if not face_valid or face_val < 70.0:
        eye_status = "INSUFFICIENT_DATA"
        eye_num = round(float(eye_raw), 1) if _is_valid_pct(eye_raw) else 0.0
        screen_status = "INSUFFICIENT_DATA"
        screen_num = round(float(screen_raw), 1) if _is_valid_pct(screen_raw) else 0.0
        distract_status = "INSUFFICIENT_DATA"
        distract_num = round(float(distract_raw), 1) if _is_valid_pct(distract_raw) else 0.0
        dep_note: Optional[str] = "Face visibility is below 70.0%, so gaze and orientation cannot be reliably tracked."
    else:
        eye_status, eye_num = _classify_video_pct(eye_raw, lambda v: v >= 65.0, lambda v: 40.0 <= v < 65.0)
        screen_status, screen_num = _classify_video_pct(screen_raw, lambda v: v >= 75.0, lambda v: 50.0 <= v < 75.0)
        distract_status, distract_num = _classify_video_pct(distract_raw, lambda v: v < 25.0, lambda v: 25.0 <= v <= 50.0)
        dep_note = low_vis_note

    # Observable physical tension (independent of face visibility rule)
    if isinstance(stress_raw, (int, float)) and not isinstance(stress_raw, bool):
        s_num = float(stress_raw)
        if not math.isfinite(s_num) or s_num < 0.0 or s_num > 100.0:
            tension_status, tension_rel, tension_note = "INSUFFICIENT_DATA", "LOW", "Invalid stress_level metric."
        elif s_num < 10.0:
            tension_status, tension_rel, tension_note = "STRONG", base_rel, low_vis_note
        elif s_num < 20.0:
            tension_status, tension_rel, tension_note = "ADEQUATE", base_rel, low_vis_note
        else:
            tension_status, tension_rel, tension_note = "NEEDS_WORK", base_rel, low_vis_note
    elif isinstance(stress_raw, str) and stress_raw.strip():
        s_low = stress_raw.strip().lower()
        if s_low == "normal":
            tension_status = "STRONG"
        elif s_low == "tensed":
            tension_status = "NEEDS_WORK"
        else:
            tension_status = "ADEQUATE"
        tension_rel, tension_note = base_rel, low_vis_note
    else:
        tension_status, tension_rel, tension_note = "INSUFFICIENT_DATA", "LOW", "Missing stress_level metric."

    return {
        "summary": {
            "confidence_in_reading": base_rel,
            "confidence_rationale": "",
            "overall_summary": "",
            "primary_setup_strength": None,
            "primary_setup_gap": None,
        },
        "factors": {
            "camera_framing_centering": {
                "status": framing_status,
                "reliability": base_rel,
                "reliability_note": low_vis_note,
                "face_visibility_pct": framing_num if framing_num is not None else 0.0,
                "observation": "",
            },
            "camera_angle_gaze_alignment": {
                "status": eye_status,
                "reliability": base_rel,
                "reliability_note": dep_note,
                "eye_contact_pct": eye_num if eye_num is not None else 0.0,
                "observation": "",
            },
            "primary_display_orientation": {
                "status": screen_status,
                "reliability": base_rel,
                "reliability_note": dep_note,
                "screen_attention_pct": screen_num if screen_num is not None else 0.0,
                "observation": "",
            },
            "off_screen_gaze_duration": {
                "status": distract_status,
                "reliability": base_rel,
                "reliability_note": dep_note,
                "distraction_level_pct": distract_num if distract_num is not None else 0.0,
                "observation": "",
            },
            "observable_physical_tension": {
                "status": tension_status,
                "reliability": tension_rel,
                "reliability_note": tension_note,
                "stress_level": stress_raw,
                "observation": "",
            },
        },
        "recording_environment_context": {
            "setup_quality_context": "",
        },
        "key_findings": [],
    }


def merge_audio_evaluation(
    deterministic: Dict[str, Any],
    llm_payload: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Merges deterministic audio classifications with LLM-generated prose into the
    canonical audio_evaluation payload, keeping Python statuses authoritative.
    """
    merged = {
        "summary": dict(deterministic["summary"]),
        "factors": {k: dict(v) for k, v in deterministic["factors"].items()},
        "recording_environment_context": dict(deterministic["recording_environment_context"]),
        "key_findings": list(deterministic.get("key_findings", [])),
    }
    if not isinstance(llm_payload, dict):
        return merged

    src = llm_payload.get("audio_evaluation", llm_payload)
    if not isinstance(src, dict):
        return merged

    src_summary = src.get("summary")
    if isinstance(src_summary, dict):
        for field in ("confidence_rationale", "executive_summary", "primary_vocal_strength", "primary_vocal_gap"):
            if field in src_summary and src_summary[field] is not None:
                merged["summary"][field] = src_summary[field]

    src_factors = src.get("factors")
    if isinstance(src_factors, dict):
        for factor_key, factor_obj in merged["factors"].items():
            src_f = src_factors.get(factor_key)
            if isinstance(src_f, dict) and isinstance(src_f.get("observation"), str):
                factor_obj["observation"] = src_f["observation"]

    src_env = src.get("recording_environment_context")
    if isinstance(src_env, dict) and isinstance(src_env.get("noise_impact_observation"), str):
        merged["recording_environment_context"]["noise_impact_observation"] = src_env["noise_impact_observation"]

    if isinstance(src.get("key_findings"), list):
        merged["key_findings"] = src["key_findings"]

    return merged


def merge_video_evaluation(
    deterministic: Dict[str, Any],
    llm_payload: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Merges deterministic video classifications with LLM-generated prose into the
    canonical video_evaluation payload, keeping Python statuses authoritative.
    """
    merged = {
        "summary": dict(deterministic["summary"]),
        "factors": {k: dict(v) for k, v in deterministic["factors"].items()},
        "recording_environment_context": dict(deterministic["recording_environment_context"]),
        "key_findings": list(deterministic.get("key_findings", [])),
    }
    if not isinstance(llm_payload, dict):
        return merged

    src = llm_payload.get("video_evaluation", llm_payload)
    if not isinstance(src, dict):
        return merged

    src_summary = src.get("summary")
    if isinstance(src_summary, dict):
        for field in ("confidence_rationale", "overall_summary", "primary_setup_strength", "primary_setup_gap"):
            if field in src_summary:
                merged["summary"][field] = src_summary[field]

    src_factors = src.get("factors")
    if isinstance(src_factors, dict):
        for factor_key, factor_obj in merged["factors"].items():
            src_f = src_factors.get(factor_key)
            if isinstance(src_f, dict) and isinstance(src_f.get("observation"), str):
                factor_obj["observation"] = src_f["observation"]

    src_env = src.get("recording_environment_context")
    if isinstance(src_env, dict) and isinstance(src_env.get("setup_quality_context"), str):
        merged["recording_environment_context"]["setup_quality_context"] = src_env["setup_quality_context"]

    if isinstance(src.get("key_findings"), list):
        merged["key_findings"] = src["key_findings"]

    return merged
