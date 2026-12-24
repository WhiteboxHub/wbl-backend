"""
Assessment Orchestrator — Top-Level Evaluation Pipeline Coordinator.

Architecture Rules (MUST NOT VIOLATE):
  - This layer owns ALL communication: DB reads/writes, engine calls, orchestrator calls.
  - ZERO business logic lives here — all decisions are delegated to engines.
  - Routes call this orchestrator; this orchestrator never calls routes.
  - The Assessment Orchestrator is the ONLY entry point for triggering evaluation.

Responsibilities:
  1. DB: Load assessment, telemetry data, and candidate config via CRUD.
  2. Engine: Delegate context building to AssessmentEngine (pure logic).
  3. LLM: Dispatch evaluation via LLMOrchestrator (handles API calls).
  4. DB: Persist report and update assessment status via CRUD.
  5. Return: Structured result dict ready for the route response.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Union, TYPE_CHECKING

from sqlalchemy.orm import Session
from fapi.db.database import SessionLocal
from fapi.ai_prep import crud
from fapi.ai_prep.models import AiPrepQuestionORM
from fapi.ai_prep.core.assessment_engine import AssessmentEngine
from fapi.ai_prep.orchestrator import llm_orchestrator
try:
    import sentry_sdk
except ImportError:
    class _DummySentry:
        @staticmethod
        def set_tag(*args, **kwargs): pass
        @staticmethod
        def capture_exception(*args, **kwargs): pass
        @staticmethod
        def capture_message(*args, **kwargs): pass
    sentry_sdk = _DummySentry()
from fapi.ai_prep.utils.stream_manager import stream_manager

logger = logging.getLogger(__name__)



def enrich_questions_with_ground_truth(
    db: Session, questions: Optional[List[Dict[str, Any]]]
) -> Optional[List[Dict[str, Any]]]:
    """
    Enriches questions with ground_truth from question bank if missing.
    Coerces IDs to integer for robust dictionary mapping and parses JSON strings.
    """
    if not questions or not any(not q.get("ground_truth") for q in questions):
        return questions

    id_map: Dict[int, Dict[str, Any]] = {}
    for q in questions:
        raw_id = q.get("id") or q.get("question_id")
        if raw_id is not None:
            try:
                int_id = int(raw_id)
                id_map[int_id] = q
            except (ValueError, TypeError):
                pass

    if not id_map:
        return questions

    try:
        db_qs = (
            db.query(AiPrepQuestionORM.id, AiPrepQuestionORM.ground_truth)
            .filter(AiPrepQuestionORM.id.in_(list(id_map.keys())))
            .all()
        )
        for q_id, gt_val in db_qs:
            q = id_map.get(q_id)
            if q and not q.get("ground_truth"):
                if isinstance(gt_val, str):
                    try:
                        gt_val = json.loads(gt_val)
                    except (json.JSONDecodeError, ValueError):
                        pass
                q["ground_truth"] = gt_val
    except Exception as e:
        logger.warning("[enrich_questions_with_ground_truth] Could not enrich questions: %s", e)

    return questions


@contextmanager
def _get_worker_db(db: Optional[Session] = None):
    """
    Context manager for thread pool worker database operations.
    If db is provided and is NOT a real SQLAlchemy Session (e.g. MagicMock in tests),
    yields db directly. Otherwise, creates a worker-scoped SessionLocal() instance.
    """
    if db is not None and not isinstance(db, Session):
        yield db
    else:
        session = SessionLocal()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


# =============================================================================
# SECTION 1 — Assessment Data Loading (DB → plain dicts)
# =============================================================================


def _load_assessment_context(
    db: "Session",
    assessment_id: Union[int, str],
) -> Dict[str, Any]:
    """
    Loads all data required for evaluation from the database via CRUD.
    Returns a flat dict of plain Python objects — no ORM objects passed further.

    Raises:
        ValueError: If the assessment or candidate cannot be found, or data is missing.
    """
    if isinstance(assessment_id, int) or str(assessment_id).isdigit():
        assessment = crud.get_assessment_by_id(db, int(assessment_id))
    else:
        assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)

    if not assessment:
        raise ValueError(f"Assessment ID {assessment_id} not found.")

    candidate_id = assessment.candidate_id
    assessment_type = str(assessment.assessment_type or "INTRO").upper()
    media_type = str(assessment.media_type or "VIDEO").upper()
    job_description = assessment.job_description

    # Load telemetry data
    data_record = crud.get_assessment_data_by_assessment_id(db, assessment_id)
    questions: List[Dict[str, Any]] = []
    transcript: Dict[str, Any] = {}
    audio_telemetry: Dict[str, Any] = {}
    video_telemetry: Dict[str, Any] = {}

    if data_record:
        questions = data_record.questions or []
        transcript = data_record.transcript or {}
        audio_telemetry = data_record.audio_telemetry or {}
        video_telemetry = data_record.video_telemetry or {}

    # Enrich questions with ground_truth from question bank if missing (strictly for HIRING_MANAGER)
    if assessment_type == "HIRING_MANAGER" and questions:
        questions = enrich_questions_with_ground_truth(db, questions)

    # Set is_video_mode flag on video_telemetry for engines
    if "is_video_mode" not in video_telemetry:
        video_telemetry["is_video_mode"] = (media_type == "VIDEO")

    # Load candidate LLM config
    llm_config = crud.get_candidate_llm_config(db, candidate_id)
    consent = assessment.consent or {}
    if consent.get("evaluation_source") == "browser_ollama_unverified":
        llm_config = {"is_configured": True, "provider": "OllamaBrowser",
                      "model": consent.get("local_evaluation_model")}
    elif llm_config and llm_config.get("provider") == "OllamaBrowser":
        raise ValueError("Assessment was not created as a local development assessment.")

    # Load resume JSON for context enrichment
    resume_json = crud.get_candidate_resume_json(db, candidate_id)

    resolved_id = assessment.id if (hasattr(assessment, "id") and assessment.id is not None) else assessment_id
    return {
        "assessment_id": resolved_id,
        "candidate_id": candidate_id,
        "assessment_type": assessment_type,
        "media_type": media_type,
        "job_description": job_description,
        "questions": questions,
        "transcript": transcript,
        "audio_telemetry": audio_telemetry,
        "video_telemetry": video_telemetry,
        "llm_config": llm_config,
        "resume_json": resume_json,
    }


# =============================================================================
# SECTION 2 — Core Evaluation Runner (main entry point)
# =============================================================================


async def run_full_evaluation(
    db: Optional["Session"] = None,
    assessment_id: Union[int, str] = None,
    in_memory_transcript_text: Optional[str] = None,
    in_memory_audio_telemetry: Optional[Dict[str, Any]] = None,
    in_memory_video_telemetry: Optional[Dict[str, Any]] = None,
    openai_api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Full async evaluation pipeline: load → build contexts → LLM eval → save report.

    This is the primary entry point called by routes after the candidate submits
    and triggers evaluation.

    Args:
        db:                         SQLAlchemy session (provided by route dependency).
        assessment_id:              The assessment to evaluate.
        in_memory_transcript_text:  Optional in-memory transcript text override.
        in_memory_audio_telemetry:  Optional in-memory audio telemetry override.
        in_memory_video_telemetry:  Optional in-memory video telemetry override.
        openai_api_key:             Optional candidate OpenAI API key override.

    Returns:
        Dict with keys: assessment_id, status, report (audio, video, transcript evals).

    Raises:
        ValueError: If assessment not found or LLM config is missing.
        Exception:  Propagates any unrecoverable LLM or network error.
    """
    logger.info("[AssessmentOrchestrator] Starting full evaluation: assessment_id=%s", str(assessment_id))

    def _load_ctx_worker():
        with _get_worker_db(db) as worker_db:
            return _load_assessment_context(worker_db, assessment_id)

    def _update_status_worker(status: str):
        with _get_worker_db(db) as worker_db:
            crud.update_assessment_status(worker_db, assessment_id, status)

    def _save_report_worker(report: Dict[str, Any]):
        with _get_worker_db(db) as worker_db:
            crud.save_assessment_report(worker_db, assessment_id, report)

    # Step 1: Load all context from DB (offloaded to thread pool)
    stream_manager.publish_progress(
        assessment_id,
        status="EVALUATING",
        step="Loading Assessment Context & Telemetry",
        progress=40,
    )
    ctx = await asyncio.to_thread(_load_ctx_worker)
    candidate_id = ctx["candidate_id"]
    assessment_type = ctx["assessment_type"]

    try:
        sentry_sdk.set_tag("candidate_id", str(candidate_id))
        sentry_sdk.set_tag("assessment_id", str(assessment_id))
    except Exception:
        pass

    logger.info(
        "[AssessmentOrchestrator] Context loaded: candidate=%d type=%s media=%s",
        candidate_id, assessment_type, ctx["media_type"],
    )

    # Step 2: Validate LLM config is available
    from fapi.ai_prep.clients.llm_client import detect_provider_from_key, enforce_llm_config

    llm_config = ctx.get("llm_config")
    if openai_api_key and (not llm_config or not llm_config.get("api_key")):
        detected_prov = detect_provider_from_key(openai_api_key)
        llm_config = {"is_configured": True, "api_key": openai_api_key, "provider": detected_prov}

    # Browser-local Ollama has no server-side API key. Keep it out of cloud-key enforcement.
    is_local = bool(llm_config and llm_config.get("provider") == "OllamaBrowser")
    if not is_local:
        llm_config = enforce_llm_config(llm_config)

    ctx["llm_config"] = llm_config
    if not is_local and openai_api_key and (not llm_config or not llm_config.get("api_key")):
        llm_config = {"is_configured": True, "api_key": openai_api_key, "provider": "openai"}
        ctx["llm_config"] = llm_config

    if (
        not llm_config
        or not isinstance(llm_config, dict)
        or not llm_config.get("is_configured")
        or (not is_local and not llm_config.get("api_key"))
    ):
        await asyncio.to_thread(_update_status_worker, "FAILED")
        stream_manager.publish_progress(
            assessment_id,
            status="FAILED",
            step="Candidate has no active LLM API key configured",
            progress=0,
            error="Missing LLM configuration",
        )
        raise ValueError(
            f"Candidate {candidate_id} has no active LLM API key configured. "
            "Cannot run evaluation."
        )

    # Step 3: Build transcript text & telemetry from in-memory overrides or DB dicts
    if in_memory_transcript_text is not None and in_memory_transcript_text.strip():
        transcript_text = in_memory_transcript_text.strip()
    else:
        transcript_text = _extract_transcript_text(ctx["transcript"])

    audio_telemetry = (
        in_memory_audio_telemetry
        if in_memory_audio_telemetry is not None
        else ctx["audio_telemetry"]
    )
    video_telemetry = (
        in_memory_video_telemetry
        if in_memory_video_telemetry is not None
        else ctx["video_telemetry"]
    )

    logger.info(
        "[AssessmentOrchestrator] Dispatching LLM evaluation: candidate=%d type=%s",
        candidate_id, assessment_type,
    )

    # Step 4: Dispatch evaluation, save report, and mark COMPLETED
    t0 = time.time()
    try:
        stream_manager.publish_progress(
            assessment_id,
            status="EVALUATING",
            step="Analyzing Candidate Performance with AI",
            progress=65,
        )
        evaluation_result = await llm_orchestrator.run_evaluation(
            candidate_id=candidate_id,
            assessment_type=assessment_type,
            transcript_text=transcript_text,
            audio_telemetry=audio_telemetry,
            video_telemetry=video_telemetry,
            resume_json=ctx["resume_json"],
            questions=ctx.get("questions") or [],
            job_description=ctx.get("job_description"), 
            llm_config=llm_config,
        )

        duration_ms = int((time.time() - t0) * 1000)
        logger.info(
            "[AssessmentOrchestrator] LLM evaluation complete. Persisting report: assessment=%s (took %dms)",
            str(assessment_id), duration_ms,
        )

        stream_manager.publish_progress(
            assessment_id,
            status="EVALUATING",
            step="Persisting Evaluation Report",
            progress=90,
        )

        parsed_report = {
            "transcript_evaluation": evaluation_result.get("transcript_evaluation"),
            "audio_evaluation": evaluation_result.get("audio_evaluation"),
            "video_evaluation": evaluation_result.get("video_evaluation"),
        }

        # Step 5: Score processing and report persistence (SCORES_ENGINE)
        await asyncio.to_thread(_save_report_worker, parsed_report)

        # Step 6: Mark assessment as COMPLETED (offloaded to thread pool)
        await asyncio.to_thread(_update_status_worker, "COMPLETED")
        stream_manager.publish_progress(
            assessment_id,
            status="COMPLETED",
            step="Report Generated",
            progress=100,
        )

    except Exception as exc:

        logger.error(
            "[AssessmentOrchestrator] Evaluation pipeline failed for assessment=%s: %s",
            str(assessment_id), exc,
        )
        try:
            await asyncio.to_thread(_update_status_worker, "FAILED")
        except Exception as status_exc:
            logger.error(
                "[AssessmentOrchestrator] Failed to update status to FAILED for assessment=%s: %s",
                str(assessment_id), status_exc,
            )
        stream_manager.publish_progress(
            assessment_id,
            status="FAILED",
            step="Processing Failed",
            progress=0,
            error=str(exc),
        )
        raise

    logger.info(
        "[AssessmentOrchestrator] Evaluation pipeline complete: assessment=%s",
        str(assessment_id),
    )

    return {
        "assessment_id": assessment_id,
        "status": "COMPLETED",
        "report": parsed_report,
    }


# =============================================================================
# SECTION 3 — Question Selection (DB + Engine coordination)
# =============================================================================


def get_questions_for_assessment(
    db: "Session",
    assessment_type: str,
    candidate_id: Optional[int] = None,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Fetches questions from DB and delegates adaptive selection to AssessmentEngine.

    For INTRO and JD_INTRO: always returns 1 question.
    For TECHNICAL and other rounds:
        - Looks up the candidate's most recent completed report strictly for
          THIS same assessment round type (e.g. previous TECHNICAL attempt).
        - Extracts the previous readiness verdict ('STRONG', 'GOOD', etc.).
        - Collects question IDs already asked to this candidate in this round type.
        - Delegates to AssessmentEngine for difficulty adaptation and Round-Robin selection.
    """
    normalized_type = (assessment_type or "").upper().strip()

    items, _ = crud.list_questions(db, category=normalized_type, is_active=True, limit=None)
    available = [
        {
            "id": q.id,
            "category": q.category,
            "subject": q.subject,
            "concept": q.concept,
            "scope": q.scope,
            "difficulty_level": q.difficulty_level,
            "time_limit_seconds": q.time_limit_seconds if q.time_limit_seconds is not None else 120,
            "question_text": q.question_text,
            "ground_truth": q.ground_truth,
            "is_active": q.is_active,
        }
        for q in items
    ]

    previous_readiness: Optional[str] = None
    previously_asked_ids: List[int] = []
    weak_ids: Set[int] = set()
    concept_ladder: Dict[str, str] = {}

    engine_cls = AssessmentEngine()
    if normalized_type not in engine_cls.SINGLE_QUESTION_TYPES and candidate_id:
        # 1. Fetch previous completed report strictly for THIS assessment type
        past_reports = crud.get_candidate_completed_reports(
            db,
            candidate_id=candidate_id,
            assessment_type=normalized_type,
            limit=1,
        )
        if past_reports:
            latest_report = past_reports[0]
            transcript_eval = latest_report.transcript_evaluation or {}
            eval_body = transcript_eval.get(f"{normalized_type.lower()}_evaluation")
            if isinstance(eval_body, dict):
                overall = eval_body.get("overall_assessment", {}) if isinstance(eval_body.get("overall_assessment"), dict) else {}
                previous_readiness = overall.get("readiness") or overall.get("rating") or eval_body.get("readiness")

            logger.info(
                "[AssessmentOrchestrator] Candidate %d previous %s readiness: '%s'",
                candidate_id, normalized_type, previous_readiness,
            )

        # 2. Collect candidate history: single profile query for TECHNICAL; original query for other round types
        if normalized_type == "TECHNICAL":
            mastered_ids, weak_ids, concept_ladder = crud.get_candidate_technical_profile(
                db, candidate_id=candidate_id
            )
            previously_asked_ids = list(mastered_ids)
        else:
            previously_asked_ids = crud.get_candidate_previously_asked_question_ids(
                db,
                candidate_id=candidate_id,
                assessment_type=normalized_type,
            )

        logger.info(
            "[AssessmentOrchestrator] Candidate %d previously asked %d question(s) in %s.",
            candidate_id, len(previously_asked_ids), normalized_type,
        )

    return engine_cls.select_questions_for_assessment(
        assessment_type=normalized_type,
        available_questions=available,
        limit=limit,
        previous_readiness=previous_readiness,
        previously_asked_ids=previously_asked_ids,
        weak_question_ids=weak_ids,
        concept_ladder=concept_ladder,
        sanitize=False,
    )



# =============================================================================
# SECTION 4 — Eligibility Check (DB + Engine coordination)
# =============================================================================


def check_candidate_eligibility(
    db: "Session",
    candidate_id: int,
) -> Dict[str, Any]:
    """
    Checks whether a candidate meets all prerequisites to start an assessment.
    Delegates pure eligibility logic to AssessmentEngine.

    Args:
        db:           Database session.
        candidate_id: The candidate's ID.

    Returns:
        Dict with keys: eligible, candidate_id, llm_check, resume_check, message.
    """
    llm_check = crud.check_candidate_llm_key(db, candidate_id)
    resume_check = crud.check_candidate_resume(db, candidate_id)

    engine = AssessmentEngine()
    eligible = engine.is_candidate_eligible(llm_check, resume_check)
    message = engine.compute_eligibility_message(llm_check, resume_check)

    return {
        "eligible": eligible,
        "candidate_id": candidate_id,
        "llm_check": llm_check,
        "resume_check": resume_check,
        "message": message,
    }


# =============================================================================
# SECTION 5 — Helpers
# =============================================================================


def _extract_transcript_text(transcript: Dict[str, Any]) -> str:
    """
    Safely extracts full transcript text from a transcript dict.
    Handles multiple known field name variants.
    """
    if not transcript or not isinstance(transcript, dict):
        return ""

    return (
        transcript.get("full_text")
        or transcript.get("text")
        or transcript.get("transcript_text")
        or ""
    ).strip()
