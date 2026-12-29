"""
LLM Orchestrator — Evaluation Pipeline Coordinator.

Responsibilities:
  1. DB: Fetch and decrypt the candidate's active LLM API key.
  2. Prompt: Use EvalEngine to compile system + user prompts for each evaluation type.
  3. Execute: Dispatch concurrent async LLM calls via asyncio.gather().
  4. Validate: Parse and validate each LLM response with ScoresEngine.
  5. Return: Structured evaluation dicts ready for crud.save_assessment_report().

Architecture rule:
  - This layer owns ALL DB reads related to LLM config (zero DB inside llm_client.py).
  - llm_client.py receives a plain decrypted API key — it never queries the DB.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

from fapi.ai_prep import crud
from fapi.ai_prep.clients.llm_client import call_llm, is_openrouter_free_config
from fapi.ai_prep.core.assessment_engine.engine import AssessmentEngine
from fapi.ai_prep.core.llm_evaluation import EvalEngine
from fapi.ai_prep.core.llm_evaluation.telemetry_classifier import (
    merge_audio_evaluation,
    merge_video_evaluation,
)
from fapi.ai_prep.core.scores_engine import ScoresEngine

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


# =============================================================================
# SECTION 1 — DB: Fetch and Decrypt Candidate LLM API Key
# =============================================================================


def get_candidate_llm_config(db: Any, candidate_id: int) -> Dict[str, Any]:
    """
    Fetches the decrypted candidate LLM configuration via the crud layer.
    Isolates orchestrator from raw DB queries according to system architecture rules.
    """
    return crud.get_candidate_llm_config(db, candidate_id)



# =============================================================================
# SECTION 2 — Single LLM call wrapper (prompt → raw JSON string)
# =============================================================================


async def _invoke_llm(
    *,
    call_label: str,
    system_prompt: str,
    user_prompt: str,
    api_key: str,
    provider: Optional[str],
    model: Optional[str],
    max_tokens: int = 8192,
    timeout_seconds: float = 240.0,
) -> str:
    """
    Fire one LLM request and return the raw response string.

    Args:
        call_label:      Human-readable label for logging (e.g. "audio_eval").
        system_prompt:   System instruction block.
        user_prompt:     Candidate-specific user message.
        api_key:         Plain-text decrypted API key.
        provider:        Provider hint (e.g. "openai"). None → auto-detected from key prefix.
        model:           Model override. None → llm_client uses provider default.
        max_tokens:      Max output tokens (defaults to 8192 for large evaluation reports).
        timeout_seconds: Network request timeout in seconds (default 240.0).

    Returns:
        Raw LLM text response string.
    """
    logger.info(
        "[LLMOrchestrator] Invoking LLM: call=%s provider=%s model=%s max_tokens=%d timeout=%ds",
        call_label, provider, model, max_tokens, int(timeout_seconds),
    )

    response_text = await call_llm(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        api_key=api_key,
        provider=provider,
        model=model,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
    )

    logger.info(
        "[LLMOrchestrator] LLM responded: call=%s chars=%d",
        call_label, len(response_text),
    )
    return response_text


# =============================================================================
# SECTION 3 — Validate one LLM response through ScoresEngine
# =============================================================================


def _validate_response(call_label: str, raw_text: str) -> Dict[str, Any]:
    """
    Parse and validate a raw LLM text response through ScoresEngine.

    Returns:
        The parsed_report dict on success.

    Raises:
        ValueError: If ScoresEngine flags validation errors.
    """
    scores_engine = ScoresEngine()
    result = scores_engine.validate_and_parse(raw_text)

    if not result["is_valid"]:
        errors = "; ".join(result.get("validation_errors", []))
        logger.error(
            "[LLMOrchestrator] Validation failed: call=%s errors=%s",
            call_label, errors,
        )
        raise ValueError(
            f"LLM response validation failed for '{call_label}': {errors}"
        )

    logger.info("[LLMOrchestrator] Validation passed: call=%s", call_label)
    return result["parsed_report"]


# =============================================================================
# SECTION 4 — Core Async Evaluation Runner
# =============================================================================


def _prepare_prompts(
    eval_engine: Any,
    assessment_type: str,
    transcript_text: str,
    resume_json: Optional[Any],
    audio_telemetry: Dict[str, Any],
    video_telemetry: Dict[str, Any],
    is_video_mode: bool,
    can_eval_audio: bool,
    questions: Optional[List[Dict[str, Any]]] = None,  
    job_description: Optional[str] = None,
) -> Tuple[Dict[str, str], Optional[Dict[str, str]], Optional[Dict[str, str]]]:
    """Prepares and compiles prompts for transcript, audio, and video evaluation."""
    qa_context = None
    if questions:
        qa_context = AssessmentEngine().build_qa_context(
            questions=questions,
            transcript={"full_text": transcript_text},
        )
    transcript_prompt = eval_engine.build_prompt(
        assessment_type=assessment_type,
        transcript_text=transcript_text,
        resume_json=resume_json,
        qa_context=qa_context, 
        jd_text=job_description,
    )
    audio_prompt = eval_engine.build_audio_prompt(audio_telemetry) if can_eval_audio else None
    video_prompt = eval_engine.build_video_prompt(video_telemetry) if is_video_mode else None
    return transcript_prompt, audio_prompt, video_prompt


def _extract_question_transcripts(
    questions: Optional[List[Dict[str, Any]]],
    transcript_text: str,
) -> Dict[str, str]:
    """
    Extracts per-question transcripts keyed by str(question_id) from either:
      1. Individual question dicts (q['transcript']), or
      2. '[Question N: ...]' tagged blocks inside transcript_text.
    """
    mapping: Dict[str, str] = {}
    if not questions:
        return mapping

    index_to_qid: Dict[int, str] = {}
    for idx, q in enumerate(questions, start=1):
        if not isinstance(q, dict):
            continue
        q_id = q.get("id")
        if q_id is None:
            q_id = q.get("question_id")
        if q_id is None:
            q_id = idx
        qid_str = str(q_id)
        index_to_qid[idx] = qid_str
        q_tr = q.get("transcript")
        if isinstance(q_tr, str) and q_tr.strip():
            mapping[qid_str] = q_tr.strip()

    if transcript_text and "[Question " in transcript_text:
        pattern = re.compile(r"\[Question\s+(\d+):[^\]]*\]\s*(.*?)(?=\[Question\s+\d+:|\Z)", re.DOTALL)
        for match in pattern.finditer(transcript_text):
            q_num = int(match.group(1))
            qid_str = index_to_qid.get(q_num)
            if not qid_str or qid_str in mapping:
                continue
            body = match.group(2).strip()
            if body == "[No response or skipped by candidate]":
                body = ""
            mapping[qid_str] = body

    return mapping


def _inject_technical_transcripts(
    transcript_eval: Dict[str, Any],
    question_transcripts: Optional[Dict[str, str]],
) -> None:
    """Attaches per-question transcripts by question_id when omitted by the LLM."""
    if not isinstance(transcript_eval, dict) or not question_transcripts:
        return
    tech = transcript_eval.get("technical_evaluation")
    if not isinstance(tech, dict):
        return
    q_evals = tech.get("question_evaluations")
    if not isinstance(q_evals, list):
        return
    for q_eval in q_evals:
        if not isinstance(q_eval, dict):
            continue
        if not str(q_eval.get("transcript") or "").strip():
            qid = q_eval.get("question_id")
            if qid is not None and str(qid) in question_transcripts:
                q_eval["transcript"] = question_transcripts[str(qid)]
            elif "transcript" not in q_eval:
                q_eval["transcript"] = ""


def _merge_and_validate_telemetry(
    call_label: str,
    raw_text: str,
    deterministic: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Parses raw LLM prose JSON and merges it with Python's deterministic
    telemetry classification before validating against ScoresEngine.
    """
    if not deterministic:
        return _validate_response(call_label, raw_text)

    parsed = ScoresEngine().validate_and_parse(raw_text).get("parsed_report") or {}
    if call_label == "audio_eval":
        merged = merge_audio_evaluation(deterministic, parsed)
        return _validate_response(call_label, json.dumps({"audio_evaluation": merged}))
    if call_label == "video_eval":
        merged = merge_video_evaluation(deterministic, parsed)
        return _validate_response(call_label, json.dumps({"video_evaluation": merged}))
    return _validate_response(call_label, raw_text)


def _assemble_evaluation_results(
    results_map: Dict[str, Any],
    can_eval_audio: bool,
    audio_telemetry: Dict[str, Any],
    is_video_mode: bool,
    eval_engine: Any,
    audio_deterministic: Optional[Dict[str, Any]] = None,
    video_deterministic: Optional[Dict[str, Any]] = None,
    question_transcripts: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Validates raw LLM responses and falls back cleanly for partial telemetry failures."""
    # 1. Transcript evaluation (primary required component)
    transcript_res = results_map.get("transcript_eval")
    if isinstance(transcript_res, Exception):
        raise transcript_res
    transcript_eval = _validate_response("transcript_eval", transcript_res)
    _inject_technical_transcripts(transcript_eval, question_transcripts)

    # 2. Audio evaluation (graceful fallback if LLM call or validation failed)
    audio_res = results_map.get("audio_eval")
    audio_eval = None
    if can_eval_audio and audio_res and not isinstance(audio_res, Exception):
        try:
            audio_eval = _merge_and_validate_telemetry("audio_eval", audio_res, audio_deterministic)
        except Exception as err:
            logger.warning("[LLMOrchestrator] Audio eval validation failed: %s. Using fallback.", err)

    if audio_eval is None:
        duration = 0.0
        if audio_telemetry and isinstance(audio_telemetry, dict):
            raw_dur = (
                audio_telemetry.get("speaking_duration_seconds")
                or audio_telemetry.get("duration")
                or 0.0
            )
            try:
                duration = float(raw_dur)
            except (ValueError, TypeError):
                duration = 0.0
        audio_eval = eval_engine.build_insufficient_audio_evaluation(speaking_duration=duration)

    # 3. Video evaluation (optional component)
    video_eval = None
    if is_video_mode and "video_eval" in results_map:
        video_res = results_map.get("video_eval")
        if video_res and not isinstance(video_res, Exception):
            try:
                video_eval = _merge_and_validate_telemetry("video_eval", video_res, video_deterministic)
            except Exception as err:
                logger.warning("[LLMOrchestrator] Video eval validation failed: %s. Setting to None.", err)

    return {
        "transcript_evaluation": transcript_eval,
        "audio_evaluation": audio_eval,
        "video_evaluation": video_eval,
    }


# =============================================================================


async def run_evaluation(
    *,
    candidate_id: int,
    assessment_type: str,
    transcript_text: str,
    audio_telemetry: Dict[str, Any],
    video_telemetry: Dict[str, Any],
    resume_json: Optional[Any] = None,
    questions: Optional[List[Dict[str, Any]]] = None,
    job_description: Optional[str] = None,
    llm_config: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Core async orchestration: compile prompts → concurrent LLM calls → validate → return.

    Note: llm_config must be pre-fetched by the caller via get_candidate_llm_config()
    before invoking this function. This function performs no DB access.
    """
    eval_engine = EvalEngine()

    api_key: str = llm_config.get("api_key") or ""
    provider: Optional[str] = llm_config.get("provider")
    model: Optional[str] = llm_config.get("model")
    is_video_mode: bool = bool(video_telemetry.get("is_video_mode", False))

    logger.info(
        "[LLMOrchestrator] Building prompts: candidate=%d type=%s video_mode=%s",
        candidate_id, assessment_type, is_video_mode,
    )

    can_eval_audio: bool = eval_engine.has_evaluable_audio(audio_telemetry)
    transcript_prompt, audio_prompt, video_prompt = _prepare_prompts(
        eval_engine, assessment_type, transcript_text, resume_json,
        audio_telemetry, video_telemetry, is_video_mode, can_eval_audio, questions=questions , job_description=job_description,
    )

    is_free_openrouter = is_openrouter_free_config(provider=provider, model=model, api_key=api_key)

    eval_max_tokens = 8192
    eval_timeout_seconds = 240.0
    if assessment_type == "TECHNICAL" and questions and len(questions) > 5:
        eval_max_tokens = 16384
        eval_timeout_seconds = 300.0  # 5 minutes for large multi-question technical evaluation
    if is_free_openrouter:
        eval_max_tokens = max(eval_max_tokens, 16384)

    if provider == "OllamaBrowser":
        from fapi.ai_prep.clients import ollama_browser_bridge as bridge
        if not bridge.enabled():
            raise RuntimeError("Local development evaluation disabled.")
        if assessment_type == "INTRO":
            from fapi.ai_prep.core.llm_evaluation.local_intro import compact_intro_prompt, intro_schema
            transcript_prompt = dict(transcript_prompt, system_prompt=compact_intro_prompt(),
                                     json_schema=intro_schema())
        results_map = {}
        for label, prompt in (("transcript_eval", transcript_prompt),
                              ("audio_eval", audio_prompt if can_eval_audio else None),
                              ("video_eval", video_prompt if is_video_mode else None)):
            if prompt:
                schema = prompt.get("json_schema")
                # Structured local evaluations can need more than 4K output tokens.
                # Retry once with a larger bounded budget when Ollama explicitly reports truncation.
                limit = 8192 if schema else eval_max_tokens
                try:
                    try:
                        raw = await bridge.infer(
                            candidate_id, model, prompt["system_prompt"], prompt["user_prompt"],
                            limit, 720.0, json_schema=schema)
                    except RuntimeError as first_error:
                        if "reached its token limit" not in str(first_error).lower() or limit >= 12288:
                            raise
                        retry_limit = 12288
                        logger.warning(
                            "[LLMOrchestrator] Retrying truncated local evaluation: call=%s max_tokens=%d",
                            label, retry_limit,
                        )
                        raw = await bridge.infer(
                            candidate_id, model, prompt["system_prompt"], prompt["user_prompt"],
                            retry_limit, 720.0, json_schema=schema)
                    if schema:
                        import json
                        from jsonschema import validate
                        validate(json.loads(raw), schema)
                    _validate_response(label, raw)
                    results_map[label] = raw
                except Exception as exc:
                    if label == "transcript_eval":
                        raise RuntimeError(f"Local transcript evaluation failed: {type(exc).__name__}: {str(exc)[:500]}") from exc
                    logger.warning("Local optional evaluation failed: %s: %s", label, type(exc).__name__)
                    results_map[label] = exc
        question_transcripts = _extract_question_transcripts(questions, transcript_text)
        result = _assemble_evaluation_results(
            results_map=results_map,
            can_eval_audio=can_eval_audio,
            audio_telemetry=audio_telemetry,
            is_video_mode=is_video_mode,
            eval_engine=eval_engine,
            audio_deterministic=audio_prompt.get("deterministic_classification") if audio_prompt else None,
            video_deterministic=video_prompt.get("deterministic_classification") if video_prompt else None,
            question_transcripts=question_transcripts,
        )
        result["transcript_evaluation"]["evaluation_source"] = "browser_ollama_unverified"
        result["transcript_evaluation"]["evaluation_model"] = model
        return result

    call_labels: List[str] = ["transcript_eval"]
    coroutines = [
        _invoke_llm(
            call_label="transcript_eval",
            system_prompt=transcript_prompt["system_prompt"],
            user_prompt=transcript_prompt["user_prompt"],
            api_key=api_key,
            provider=provider,
            model=model,
            max_tokens=eval_max_tokens,
            timeout_seconds=eval_timeout_seconds,
        )
    ]

    if can_eval_audio and audio_prompt:
        call_labels.append("audio_eval")
        coroutines.append(
            _invoke_llm(
                call_label="audio_eval",
                system_prompt=audio_prompt["system_prompt"],
                user_prompt=audio_prompt["user_prompt"],
                api_key=api_key,
                provider=provider,
                model=model,
            )
        )
    else:
        logger.info(
            "[LLMOrchestrator] Candidate=%d: No audio speech recorded or duration <= 0s. Skipping audio call.",
            candidate_id,
        )

    if is_video_mode and video_prompt:
        call_labels.append("video_eval")
        coroutines.append(
            _invoke_llm(
                call_label="video_eval",
                system_prompt=video_prompt["system_prompt"],
                user_prompt=video_prompt["user_prompt"],
                api_key=api_key,
                provider=provider,
                model=model,
            )
        )

    if is_free_openrouter:
        logger.info(
            "[LLMOrchestrator] Dispatching %d sequential LLM call(s) for OpenRouter Free mode: %s",
            len(coroutines),
            call_labels,
        )
        results_map: Dict[str, Any] = {}
        for idx, (label, coro) in enumerate(zip(call_labels, coroutines)):
            if idx > 0:
                await asyncio.sleep(0.5)
            try:
                results_map[label] = await coro
            except Exception as exc:
                results_map[label] = exc
    else:
        logger.info("[LLMOrchestrator] Dispatching %d concurrent LLM call(s): %s", len(coroutines), call_labels)
        raw_results = await asyncio.gather(*coroutines, return_exceptions=True)
        results_map = dict(zip(call_labels, raw_results))

    question_transcripts = _extract_question_transcripts(questions, transcript_text)
    logger.info("[LLMOrchestrator] Validating LLM responses for candidate=%d...", candidate_id)
    return _assemble_evaluation_results(
        results_map=results_map,
        can_eval_audio=can_eval_audio,
        audio_telemetry=audio_telemetry,
        is_video_mode=is_video_mode,
        eval_engine=eval_engine,
        audio_deterministic=audio_prompt.get("deterministic_classification") if audio_prompt else None,
        video_deterministic=video_prompt.get("deterministic_classification") if video_prompt else None,
        question_transcripts=question_transcripts,
    )
