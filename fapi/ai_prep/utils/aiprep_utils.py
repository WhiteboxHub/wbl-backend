"""Business logic and utility functions for AI Prep Tool.
Follows WBL Backend code architecture standards separating routing and logic.
"""
import os
import re
import uuid
import json
import base64
import shutil
import subprocess
import logging
import asyncio
import time
import tempfile
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime
import copy
from fractions import Fraction
try:
    import av
except ImportError:
    av = None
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
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from fastapi import HTTPException, status, BackgroundTasks, UploadFile, Request
from fastapi.responses import StreamingResponse, FileResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_

from fapi.db import database as db_database


def SessionLocal():
    """Returns a short-lived SQLAlchemy Session dynamically resolved from database module."""
    return db_database.SessionLocal()


from fapi.core.cache import cache_result, invalidate_cache
from fapi.ai_prep import crud
from fapi.ai_prep.config import settings
from fapi.ai_prep.orchestrator import assessment_orchestrator, llm_orchestrator
from fapi.ai_prep.core.audio_engine import AudioMetricsEngine, get_transcription_provider, InvalidProviderConfigError
from fapi.ai_prep.core.video_processor_engine import VideoProcessorEngine
from fapi.ai_prep.utils.stream_manager import stream_manager
from fapi.db.models import (
    AuthUserORM,
    CandidateORM,
    CandidateMarketingORM,
    CandidateLlmApiKeyORM,
)
from fapi.ai_prep.models import (
    AiPrepAssessmentORM,
    AiPrepAssessmentDataORM,
    AiPrepAssessmentReportORM,
    AiPrepQuestionORM,
)
from fapi.ai_prep.schemas import (
    AssessmentTypeResponse,
    AssessmentTypeListResponse,
    AssessmentTypeCreate,
    LLMKeyStatusResponse,
    ResumeStatusResponse,
    PreAssessmentCheckResponse,
    CreateAssessmentRequest,
    CreateAssessmentResponse,
    CreateAssessmentData,
    SubmitAssessmentRequest,
    SubmitAssessmentDataRequest,
    SubmitAssessmentDataResponse,
    UpdateMediaURLRequest,
    UpdateMediaURLResponse,
    TriggerEvaluationResponse,
    AssessmentDetailResponse,
    AssessmentDataResponse,
    AssessmentReportResponse,
    AssessmentListResponse,
    AssessmentListItem,
    MediaChunkUploadResponse,
    MediaChunkUploadData,
    ChunkUploadResponse,
    ChunkStatusResponse,
    AssembleMediaRequest,
    AssembleMediaResponse,
    LocalMediaUploadResponse,
    StorageInfoResponse,
    ProcessingStatusResponse,
    AudioUploadResponse,
    QuestionCreateRequest,
    QuestionUpdateRequest,
    QuestionResponse,
    QuestionListResponse,
    CandidateSubmitAssessmentRequest,
    CandidateSubmitAssessmentResponse,
    CandidateSubmitAssessmentData,
    AssessmentMetaResponse,
    AssessmentTranscriptData,
    AssessmentTelemetryData,
    AssessmentSubmitReportData,
    CandidateAssessmentDetailTranscript,
    CandidateAssessmentDataDetail,
    CandidateAssessmentReportDetail,
    CandidateAssessmentDetailData,
    CandidateAssessmentDetailResponse,
    CandidateAssessmentUnifiedResponse,
    CandidateAssessmentUnifiedData,
    AssessmentTelemetryContainer,
    AssessmentEvalData,
)

logger = logging.getLogger(__name__)

STORAGE_BASE_DIR = os.getenv("AIPREP_LOCAL_STORAGE_DIR", "./storage/aiprep")

# Strong reference set to prevent fire-and-forget background tasks from being garbage-collected mid-execution
_ACTIVE_BACKGROUND_TASKS: Set[asyncio.Task] = set()


def _track_background_task(task: asyncio.Task) -> asyncio.Task:
    """Retains a strong reference to an asyncio Task until completion to prevent GC mid-execution."""
    _ACTIVE_BACKGROUND_TASKS.add(task)
    task.add_done_callback(_ACTIVE_BACKGROUND_TASKS.discard)
    return task


# ---------------------------------------------------------------------------
# In-Memory Assessment Types Catalog
# ---------------------------------------------------------------------------

def get_default_assessment_types() -> List[Dict[str, Any]]:
    """Returns in-memory catalog of standard assessment types."""
    return [
        {
            "id": 1,
            "code": "INTRO",
            "title": "Intro Assessment",
            "description": "Standard introductory background, soft skills, and career narrative assessment.",
            "category": "GENERAL",
            "time_estimate_mins": 4,
            "is_active": True,
        },
        {
            "id": 2,
            "code": "JD_INTRO",
            "title": "JD Intro Assessment",
            "description": "Job description-aligned introductory walkthrough focusing on specific tech stack and role requirements.",
            "category": "ROLE_SPECIFIC",
            "time_estimate_mins": 4,
            "is_active": True,
        },
        {
            "id": 3,
            "code": "RECRUITER",
            "title": "Recruiter Screen",
            "description": "Recruiter-style screening covering motivation, cultural fit, transitions, and logistics.",
            "category": "SCREENING",
            "time_estimate_mins": 10,
            "is_active": True,
        },
        {
            "id": 4,
            "code": "HIRING_MANAGER",
            "title": "Hiring Manager Round",
            "description": "In-depth hiring manager interview exploring project ownership, delivery, accountability, and problem-solving.",
            "category": "MANAGEMENT",
            "time_estimate_mins": 15,
            "is_active": True,
        },
        {
            "id": 5,
            "code": "SYSTEM_DESIGN",
            "title": "System Design",
            "description": "Architectural breakdown covering high-level architecture, scalability, trade-offs, and GenAI/RAG pipelines.",
            "category": "TECHNICAL",
            "time_estimate_mins": 25,
            "is_active": True,
        },
        {
            "id": 6,
            "code": "TECHNICAL",
            "title": "Technical Assessment",
            "description": "Deep technical evaluation covering core engineering, frameworks, databases, and algorithms.",
            "category": "TECHNICAL",
            "time_estimate_mins": 15,
            "is_active": True,
        },
    ]


# ---------------------------------------------------------------------------
# Dynamic DB & Authorization Helpers
# ---------------------------------------------------------------------------

def is_staff_or_admin(user: AuthUserORM) -> bool:
    """Helper to check if authenticated user possesses staff or admin privileges."""
    try:
        from fapi.utils.auth_dependencies import staff_or_admin_required
        staff_or_admin_required(current_user=user)
        return True
    except HTTPException:
        return False


def _resolve_candidate_id(
    db: Session,
    current_user: AuthUserORM,
    requested_id: Optional[Union[int, str]] = None,
) -> int:
    """Securely resolves candidate ID and enforces strict multi-tenant authorization."""
    uname = (getattr(current_user, "uname", "") or "").strip().lower()
    role = (getattr(current_user, "role", None) or "").lower()
    is_employee = bool(
        getattr(current_user, "is_employee", False)
        or role in ("admin", "staff", "employee")
        or uname == "admin"
    )

    # 1. Parse requested_id if provided ("me" resolves cleanly to the authenticated user)
    req_int: Optional[int] = None
    if requested_id is not None and str(requested_id).strip().lower() != "me":
        try:
            req_int = int(requested_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid candidate ID format.")

    # 2. Staff / Admin can query any requested candidate ID
    if is_employee:
        if req_int is not None:
            return req_int

    # 3. For Candidates & Guests: Authenticate by email (case-insensitive) across primary and secondary emails
    candidate = (
        db.query(CandidateORM)
        .execution_options(include_guests=True)
        .filter(
            or_(
                func.lower(CandidateORM.email) == uname,
                func.lower(CandidateORM.secondaryemail) == uname,
            )
        )
        .first()
    )

    # If no candidate record is bound to this user's login email
    if not candidate:
        if is_employee:
            return req_int if req_int is not None else getattr(current_user, "id", 0)
        raise HTTPException(
            status_code=404,
            detail="No candidate profile is associated with this authenticated account.",
        )

    # 4. Strict Ownership Guard (Candidates can only access their own profile)
    if req_int is not None and req_int != candidate.id:
        raise HTTPException(
            status_code=403, detail="Candidates can only access their own data."
        )

    return candidate.id


def _check_candidate_llm_db(db: Session, candidate_id: int) -> Dict[str, Any]:
    """Queries candidate_llm_api_keys dynamically for the candidate via crud."""
    return crud.check_candidate_llm_key(db, candidate_id)


def _check_candidate_resume_db(db: Session, candidate_id: int) -> Dict[str, Any]:
    """Queries candidate_marketing and candidate tables dynamically."""
    cand = db.query(CandidateORM).execution_options(include_guests=True).filter(CandidateORM.id == candidate_id).first()
    candidate_name = cand.full_name if (cand and cand.full_name) else f"Candidate #{candidate_id}"

    mktg = (
        db.query(CandidateMarketingORM)
        .filter(CandidateMarketingORM.candidate_id == candidate_id)
        .order_by(desc(CandidateMarketingORM.id))
        .first()
    )

    has_resume = bool((cand and cand.resume_json) or (mktg and mktg.resume_url))
    parsed_json = None
    raw_json = cand.resume_json if (cand and cand.resume_json is not None) else (mktg.candidate_json if mktg else None)
    if raw_json:
        if isinstance(raw_json, dict):
            parsed_json = raw_json
        elif isinstance(raw_json, str):
            try:
                parsed_json = json.loads(raw_json)
            except Exception:
                parsed_json = None

    if not has_resume and not parsed_json:
        return {
            "status": "failure",
            "has_resume": False,
            "has_parsed_json": False,
            "candidate_name": candidate_name,
            "current_title": None,
            "skills": [],
            "message": "Candidate has not uploaded or synced a resume in 'My Resume'.",
        }

    current_title: Optional[str] = None
    if parsed_json:
        raw_title = parsed_json.get("current_title") or parsed_json.get("title")
        current_title = str(raw_title).strip() if raw_title else None

    return {
        "status": "valid",
        "has_resume": True,
        "has_parsed_json": bool(parsed_json),
        "candidate_name": candidate_name,
        "current_title": current_title,
        "skills": [],
        "message": "Candidate resume is verified and ready in 'My Resume'.",
    }


# In-memory probe cache: {api_key_hash: (has_credits: bool, error_message: str, timestamp: float)}
_LLM_KEY_PROBE_CACHE: Dict[str, Tuple[bool, str, float]] = {}
_LLM_KEY_PROBE_TTL_SECONDS = 300.0  # 5 minutes


def _probe_llm_key_credits(api_key: str, provider: Optional[str] = None) -> Tuple[bool, str]:
    """Probes the configured LLM API key with a minimal single-token request to verify token/quota availability.

    Returns:
        (has_credits: bool, message: str)
        If has_credits is False, message contains details for the candidate.
    """
    clean_key = (api_key or "").strip()
    if not clean_key:
        return False, "Active LLM API Key is missing or invalid in 'My LLM Setup'."

    # Hash key for safe in-memory cache lookup
    cache_key = f"{clean_key[:8]}...{clean_key[-4:]}:{provider or 'openai'}"
    now = time.time()
    cached = _LLM_KEY_PROBE_CACHE.get(cache_key)
    if cached and (now - cached[2]) < _LLM_KEY_PROBE_TTL_SECONDS:
        return cached[0], cached[1]

    norm_provider = (provider or "").strip().lower()
    if not norm_provider:
        norm_provider = "openai" if clean_key.startswith("sk-") else "gemini"

    # Minimal probe payload: single user token
    has_credits = True
    msg = ""

    if norm_provider in ("openai", "gpt"):
        url = "https://api.openai.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {clean_key}",
            "Content-Type": "application/json",
            "User-Agent": "AIPrep-Backend/2.0",
        }
        payload = {
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "1"}],
            "max_tokens": 1,
            "temperature": 0.0,
        }
        try:
            data_bytes = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                _ = resp.read()
                has_credits = True
                msg = "Key is active and has available quota."
        except urllib.error.HTTPError as http_err:
            status_code = http_err.code
            try:
                err_text = http_err.read().decode("utf-8", errors="ignore")
            except Exception:
                err_text = str(http_err)

            lower_err = err_text.lower()
            if status_code == 429 and ("insufficient_quota" in lower_err or "quota" in lower_err or "exceeded your current quota" in lower_err):
                has_credits = False
                msg = "Your OpenAI API key has zero credits/tokens remaining. Please recharge your account to attempt the assessments."
            elif status_code in (401, 403):
                has_credits = False
                msg = "Your OpenAI API key is invalid or has expired. Please check your credentials in 'My LLM Setup'."
            else:
                logger.warning("OpenAI probe returned unexpected status %s: %s", status_code, err_text)
                # For non-quota transient errors (e.g., standard rate-limit 429 concurrency, 500s), do not lock the user out
                has_credits = True
                msg = "Quota probe skipped due to upstream response."
        except Exception as exc:
            logger.warning("OpenAI credit probe network exception: %s", exc)
            # On transient network timeouts, allow candidate through to avoid blocking on network glitches
            has_credits = True
            msg = "Quota probe skipped due to timeout."

    elif norm_provider in ("gemini", "google"):
        # For Gemini, ping generateContent with 1 token
        from urllib.parse import quote
        sanitized_key = quote(clean_key, safe="")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={sanitized_key}"
        headers = {"Content-Type": "application/json"}
        payload = {
            "contents": [{"parts": [{"text": "1"}]}],
            "generationConfig": {"maxOutputTokens": 1, "temperature": 0.0},
        }
        try:
            data_bytes = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                _ = resp.read()
                has_credits = True
                msg = "Key is active and has available quota."
        except urllib.error.HTTPError as http_err:
            status_code = http_err.code
            try:
                err_text = http_err.read().decode("utf-8", errors="ignore")
            except Exception:
                err_text = str(http_err)
            lower_err = err_text.lower()
            if status_code in (400, 403) and ("api_key_invalid" in lower_err or "key not valid" in lower_err):
                has_credits = False
                msg = "Your Gemini API key is invalid. Please update your key in 'My LLM Setup'."
            elif status_code == 429 and ("resource_exhausted" in lower_err or "quota" in lower_err):
                has_credits = False
                msg = "Your Gemini API key quota is exhausted. Please recharge your account to attempt the assessments."
            else:
                has_credits = True
                msg = "Quota probe passed."
        except Exception as exc:
            logger.warning("Gemini credit probe network exception: %s", exc)
            has_credits = True
            msg = "Quota probe skipped."

    else:
        # Other OpenAI-compatible providers
        has_credits = True
        msg = "Key is configured."

    _LLM_KEY_PROBE_CACHE[cache_key] = (has_credits, msg, now)
    return has_credits, msg


def _verify_prerequisites(db: Session, candidate_id: int):
    """Enforces prerequisite checks before starting an assessment."""
    llm_status = _check_candidate_llm_db(db, candidate_id)
    resume_status = _check_candidate_resume_db(db, candidate_id)

    errors = []
    if not llm_status["is_configured"]:
        errors.append(llm_status.get("message") or "Active LLM API Key is missing or invalid in 'My LLM Setup'.")
    else:
        # Check if the active key has tokens/quota remaining
        llm_cfg = crud.get_candidate_llm_config(db, candidate_id)
        raw_key = llm_cfg.get("api_key")
        if raw_key:
            has_credits, probe_msg = _probe_llm_key_credits(raw_key, provider=llm_status.get("provider"))
            if not has_credits:
                llm_status["has_credits"] = False
                llm_status["message"] = probe_msg
                errors.append(probe_msg)

    if not resume_status["has_resume"] and not resume_status["has_parsed_json"]:
        errors.append("Resume has not been uploaded or parsed in 'My Resume'.")

    if errors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "AssessmentPrerequisitesFailed",
                "message": "Cannot start assessment. Prerequisites not met.",
                "reasons": errors,
                "llm_check": llm_status,
                "resume_check": resume_status,
            },
        )


# ---------------------------------------------------------------------------
# 1. Candidate Business Logic Functions
# ---------------------------------------------------------------------------

@cache_result(ttl=120, prefix="aiprep")
def candidate_check_llm_keys_logic(db: Session, current_user: AuthUserORM) -> LLMKeyStatusResponse:
    """Candidate self-check for configured LLM key dynamically from DB."""
    try:
        candidate_id = _resolve_candidate_id(db, current_user)
        result = _check_candidate_llm_db(db, candidate_id)
        return LLMKeyStatusResponse(**result)
    except HTTPException as e:
        if e.status_code == 404:
            return LLMKeyStatusResponse(
                status="failure",
                is_configured=False,
                provider=None,
                model=None,
                voice_enabled=False,
                message="Candidate profile record not found. Please configure an API key in setup.",
                available_models=[],
            )
        raise


@cache_result(ttl=120, prefix="aiprep")
def candidate_check_resume_status_logic(db: Session, current_user: AuthUserORM) -> ResumeStatusResponse:
    """Candidate self-check for parsed resume status dynamically from DB."""
    try:
        candidate_id = _resolve_candidate_id(db, current_user)
        result = _check_candidate_resume_db(db, candidate_id)
        return ResumeStatusResponse(**result)
    except HTTPException as e:
        if e.status_code == 404:
            cand_name = getattr(current_user, "fullname", None) or getattr(current_user, "uname", "Candidate")
            return ResumeStatusResponse(
                status="failure",
                has_resume=False,
                has_parsed_json=False,
                candidate_name=cand_name,
                current_title=None,
                skills=[],
                message="Candidate profile record not found. Please complete profile setup.",
            )
        raise


@cache_result(ttl=120, prefix="aiprep")
def assessment_readiness_precheck_logic(
    db: Session, current_user: AuthUserORM, candidate_id: Union[int, str]
) -> PreAssessmentCheckResponse:
    """Checks whether candidate has active LLM key in 'My LLM Setup' and resume in 'My Resume'.

    Only allows candidate to proceed with assessment if both prerequisites are met;
    otherwise specifies the respective setup required.
    """
    resolved_id = _resolve_candidate_id(db, current_user, requested_id=candidate_id)

    cand = db.query(CandidateORM).execution_options(include_guests=True).filter(CandidateORM.id == resolved_id).first()
    if not cand:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candidate with ID {resolved_id} not found.",
        )

    llm_check = _check_candidate_llm_db(db, resolved_id)
    resume_check = _check_candidate_resume_db(db, resolved_id)

    has_active_llm = bool(llm_check.get("is_configured"))
    has_credits = True
    llm_quota_error = None

    if has_active_llm:
        # Probe candidate's active key to verify available token quota
        llm_cfg = crud.get_candidate_llm_config(db, resolved_id)
        raw_key = llm_cfg.get("api_key")
        if raw_key:
            has_credits, probe_msg = _probe_llm_key_credits(raw_key, provider=llm_check.get("provider"))
            llm_check["has_credits"] = has_credits
            if not has_credits:
                llm_check["message"] = probe_msg
                llm_quota_error = probe_msg
        else:
            llm_check["has_credits"] = True

    has_resume = bool(resume_check.get("has_resume") or resume_check.get("has_parsed_json"))
    eligible = bool(has_active_llm and has_credits and has_resume)
    allowed_to_proceed = eligible

    if eligible:
        message = "Candidate is ready to proceed with assessment."
        action_required = None
    elif not has_active_llm and not has_resume:
        message = "Cannot proceed with assessment. Active LLM key missing in 'My LLM Setup' and resume missing in 'My Resume'."
        action_required = "both"
    elif not has_active_llm:
        message = "Cannot proceed with assessment. Please configure an active LLM key in 'My LLM Setup'."
        action_required = "my-llm-setup"
    elif not has_credits:
        message = llm_quota_error or "Cannot proceed with assessment. Please recharge your account to attempt the assessments."
        action_required = "recharge-llm-key"
    else:
        message = "Cannot proceed with assessment. Please upload or sync your resume in 'My Resume'."
        action_required = "my-resume"

    return PreAssessmentCheckResponse(
        eligible=eligible,
        allowed_to_proceed=allowed_to_proceed,
        candidate_id=resolved_id,
        llm_check=LLMKeyStatusResponse(**llm_check),
        resume_check=ResumeStatusResponse(**resume_check),
        message=message,
        action_required=action_required,
    )


def candidate_pre_check_logic(db: Session, current_user: AuthUserORM) -> PreAssessmentCheckResponse:
    """Verifies both LLM key and resume readiness before starting assessment."""
    try:
        candidate_id = _resolve_candidate_id(db, current_user)
        return assessment_readiness_precheck_logic(db, current_user, candidate_id)
    except HTTPException as e:
        if e.status_code == 404:
            cand_name = getattr(current_user, "fullname", None) or getattr(current_user, "uname", "Candidate")
            return PreAssessmentCheckResponse(
                eligible=False,
                allowed_to_proceed=False,
                candidate_id=getattr(current_user, "id", 0),
                llm_check=LLMKeyStatusResponse(
                    status="failure",
                    is_configured=False,
                    message="Candidate profile record not found.",
                ),
                resume_check=ResumeStatusResponse(
                    status="failure",
                    has_resume=False,
                    has_parsed_json=False,
                    candidate_name=cand_name,
                    message="Candidate profile record not found. Please complete profile setup.",
                ),
                message="Prerequisites missing: setup required",
                action_required="both",
            )
        raise




def candidate_create_assessment_logic(
    db: Session,
    current_user: AuthUserORM,
    candidate_id: Union[int, str],
    payload: CreateAssessmentRequest,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> CreateAssessmentResponse:
    """Dynamically validates prerequisites and creates a new assessment row in DB."""
    if payload.candidate_id is not None and str(payload.candidate_id) != str(candidate_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"candidate_id in request body ({payload.candidate_id}) does not match candidate id in URL path ({candidate_id}).",
        )
    resolved_candidate_id = _resolve_candidate_id(db, current_user, requested_id=candidate_id)
    try:
        sentry_sdk.set_tag("endpoint", "candidate_create_assessment")
        sentry_sdk.set_tag("candidate_id", str(resolved_candidate_id))
    except Exception:
        pass
    _verify_prerequisites(db, resolved_candidate_id)
    selected_config = crud.get_candidate_llm_config(db, resolved_candidate_id)
    assessment_consent = dict(payload.consent or {})
    assessment_consent.pop("local_evaluation_model", None)
    assessment_consent.pop("evaluation_source", None)
    if selected_config.get("provider") == "OllamaBrowser":
        assessment_consent["evaluation_source"] = "browser_ollama_unverified"
        assessment_consent["local_evaluation_model"] = selected_config["model"]

    assessment_type_str = (
        payload.assessment_type.value
        if hasattr(payload.assessment_type, "value")
        else str(payload.assessment_type)
    ).upper().strip()

    # Step 1: Retrieve the question BEFORE creating the assessment row.
    # If no active question exists for this type the function must fail here
    # without creating any database record.
    try:
        questions_list = assessment_orchestrator.get_questions_for_assessment(
            db=db,
            assessment_type=assessment_type_str,
            candidate_id=resolved_candidate_id,
        )
    except Exception as exc:
        logger.error(
            "Question bank retrieval failed for type '%s': %s",
            assessment_type_str, exc,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The question could not be loaded. Please try again or contact support.",
        )

    if not questions_list:
        logger.warning(
            "No active questions found in the question bank for type '%s'.",
            assessment_type_str,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The question could not be loaded. Please try again or contact support.",
        )

    # Step 2: Question confirmed — validate prerequisites and create assessment record.
    if assessment_type_str == "JD_INTRO":
        jd = (payload.job_description or "").strip()
        words = [w for w in jd.split() if w]
        if len(words) < 30 or len(jd) < 50:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A valid job description (minimum 30 words) is required for JD Walkthrough assessments. Please provide complete job details including role duties and requirements.",
            )

    media_type_str = (
        payload.media_type.value
        if hasattr(payload.media_type, "value")
        else str(payload.media_type)
    ).upper().strip()

    db_assessment = crud.create_assessment(
        db=db,
        candidate_id=resolved_candidate_id,
        assessment_type=assessment_type_str,
        media_type=media_type_str,
        job_description=payload.job_description,
        ip_address=ip_address,
        user_agent=user_agent,
        consent=assessment_consent,
    )

    # Step 3: Persist the selected question snapshot into ai_prep_assessment_data.
    try:
        crud.save_assessment_data(
            db=db,
            assessment_id=db_assessment.id,
            questions=questions_list,
            transcript={},
            audio_telemetry={},
            video_telemetry={},
        )
    except Exception as exc:
        db.rollback()
        logger.error(f"Failed to persist assessment questions into assessment_data: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist assessment questions",
        )

    formatted_questions = []
    for q in questions_list:
        formatted_questions.append({
            "id": q.get("id") or q.get("question_id"),
            "question_text": q.get("question_text"),
            "subject": q.get("subject"),
            "concept": q.get("concept"),
            "difficulty_level": q.get("difficulty_level"),
            "scope": q.get("scope"),
            "time_limit_seconds": q.get("time_limit_seconds"),
        })

    try:
        invalidate_cache("aiprep")
    except Exception:
        pass

    return CreateAssessmentResponse(
        status="success",
        data=CreateAssessmentData(
            assessment_id=db_assessment.id,
            assessment_uuid=db_assessment.assessment_uuid,
            candidate_id=resolved_candidate_id,
            assessment_type=db_assessment.assessment_type,
            media_type=db_assessment.media_type,
            status=db_assessment.status,
            started_at=db_assessment.started_at,
            questions=formatted_questions,
        ),
    )


@cache_result(ttl=300, prefix="aiprep")
def candidate_list_assessments_logic(
    db: Session,
    current_user: AuthUserORM,
    candidate_id: Optional[Union[int, str]] = None,
    limit: Optional[int] = 50,
    offset: int = 0,
) -> AssessmentListResponse:
    """Lists assessments belonging to the candidate dynamically from DB.

    Authorization:
    - Candidates can only access their own assessments; attempting to access another
      candidate's ID raises HTTP 403 Forbidden.
    - Staff / Admin users can view any candidate's assessments.
    """
    resolved_candidate_id = _resolve_candidate_id(db, current_user, requested_id=candidate_id)
    cand = db.query(CandidateORM).execution_options(include_guests=True).filter(CandidateORM.id == resolved_candidate_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found.")
    candidate_name = cand.full_name if (cand and cand.full_name) else None
    candidate_email = cand.email if (cand and cand.email) else None

    items, total = crud.list_candidate_assessments(
        db=db,
        candidate_id=resolved_candidate_id,
        limit=limit,
        offset=offset,
    )

    return AssessmentListResponse(
        items=[
            AssessmentListItem(
                id=a.id,
                assessment_uuid=a.assessment_uuid,
                candidate_id=a.candidate_id,
                candidate_name=candidate_name,
                candidate_email=candidate_email,
                score=a.report_record.overall_score if a.report_record else None,
                assessment_type=a.assessment_type,
                media_type=a.media_type,
                status=a.status,
                job_description=a.job_description,
                youtube_url=a.youtube_url,
                consent=a.consent,
                started_at=a.started_at,
                completed_at=a.completed_at,
                cancelled_at=getattr(a, "cancelled_at", None),
                created_at=a.created_at,
            )
            for a in items
        ],
        total=total,
    )


def _build_hiring_manager_eval_dict(
    hm_eval: Dict[str, Any],
    audio_eval: Optional[Dict[str, Any]] = None,
    video_eval: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Builds the unified assessment_eval dictionary for a hiring manager evaluation.
    Isolates hiring manager mapping logic from other assessment types.
    """
    oa = hm_eval.get("overall_assessment") or {}
    if not isinstance(oa, dict):
        oa = {}

    q_evals = hm_eval.get("question_evaluations") or []
    comp_evals = hm_eval.get("competency_evaluations") or hm_eval.get("pillar_evaluations") or []

    tested_competencies = set()
    if isinstance(q_evals, list):
        for q in q_evals:
            if isinstance(q, dict):
                c = q.get("competency") or q.get("pillar")
                if c:
                    tested_competencies.add(str(c).strip().lower())

    # 1. Sanitize competency evaluations against tested questions
    if isinstance(comp_evals, list):
        for comp in comp_evals:
            if isinstance(comp, dict):
                c_name = str(comp.get("competency") or comp.get("pillar") or "").strip().lower()
                if c_name and c_name not in tested_competencies:
                    comp["rating"] = "NOT_TESTED"
                    comp["summary"] = "Not evaluated in this interview session."
                    comp["strengths"] = []
                    comp["gaps"] = []
                    comp["what_to_work_on"] = "No questions were assigned to this competency in this session."
                    comp["evidence"] = []
                    if "checkpoints" in comp and isinstance(comp["checkpoints"], dict):
                        for cp_k in comp["checkpoints"]:
                            comp["checkpoints"][cp_k] = "NOT_APPLICABLE"

    # 2. Enforce deterministic overall rating caps based on question evaluations
    if isinstance(q_evals, list) and q_evals:
        weak_count = 0
        answered_count = 0
        for q in q_evals:
            if isinstance(q, dict):
                state = str(q.get("response_state") or "").upper().strip()
                q_rating = str(q.get("rating") or "").upper().strip()
                is_unanswered = (state == "UNANSWERED") or (
                    state != "ANSWERED"
                    and not q_rating
                    and not q.get("covered_points")
                    and not q.get("evidence")
                )
                if is_unanswered or q_rating in ("POOR", "WEAK"):
                    weak_count += 1
                if not is_unanswered and q_rating not in ("POOR", "WEAK") and (
                    state == "ANSWERED" or q_rating or q.get("covered_points") or q.get("evidence")
                ):
                    answered_count += 1

        current_rating = str(oa.get("readiness") or oa.get("rating") or "").upper().strip()
        is_canonical = current_rating in ("STRONG", "NEEDS_POLISH", "WEAK") or "readiness" in oa
        target_weak = "WEAK" if is_canonical else "POOR"
        target_avg = "NEEDS_POLISH" if is_canonical else "AVERAGE"

        def _set_overall(r: str):
            oa["rating"] = r
            if "readiness" in oa or is_canonical:
                oa["readiness"] = r

        if answered_count == 0 or weak_count >= 2:
            _set_overall(target_weak)
            if answered_count == 0 and not oa.get("executive_summary"):
                oa["executive_summary"] = "Candidate did not provide substantive spoken answers to the interview questions."
        elif weak_count == 1:
            if current_rating in ("GOOD", "EXCELLENT", "STRONG"):
                _set_overall(target_avg)

        # Sparse session rule: fewer than 4 answered questions or fewer than 2 competencies tested cannot achieve GOOD or STRONG
        if len(q_evals) >= 4 and (answered_count < 4 or len(tested_competencies) < 2):
            if str(oa.get("rating") or oa.get("readiness") or "").upper().strip() in ("GOOD", "EXCELLENT", "STRONG"):
                _set_overall(target_avg)

    a_eval = audio_eval or {}
    audio_inner = a_eval.get("audio_evaluation") if isinstance(a_eval, dict) else {}
    if not audio_inner and isinstance(a_eval, dict) and ("factors" in a_eval or "summary" in a_eval):
        audio_inner = a_eval
    if not isinstance(audio_inner, dict):
        audio_inner = {}

    v_eval = video_eval or {}
    video_inner = v_eval.get("video_evaluation") if isinstance(v_eval, dict) else {}
    if not video_inner and isinstance(v_eval, dict) and ("factors" in v_eval or "summary" in v_eval):
        video_inner = v_eval
    if not isinstance(video_inner, dict):
        video_inner = {}

    top_strengths = oa.get("top_strengths") or []
    priority_improvements = oa.get("priority_improvements") or []

    return {
        "insufficient_content": False,
        "readiness": oa.get("rating") or oa.get("readiness"),
        "summary": oa.get("executive_summary") or oa.get("summary"),
        "strongest_signal": oa.get("strongest_signal") or (top_strengths[0] if top_strengths else None),
        "biggest_gap": oa.get("biggest_gap") or (priority_improvements[0] if priority_improvements else None),
        "audio": audio_inner,
        "language": {},
        "video": video_inner,
        "general": None,
        "hiring_manager_evaluation": hm_eval,
    }


def build_assessment_eval_dict(
    transcript_eval: Optional[Dict[str, Any]] = None,
    audio_eval: Optional[Dict[str, Any]] = None,
    video_eval: Optional[Dict[str, Any]] = None,
    insufficient_content: bool = False,
) -> Dict[str, Any]:
    """
    Builds the unified assessment_eval dictionary from persisted or in-memory evaluation records.
    - If insufficient_content is True, sets the flag to True and sets all evaluation blocks to None.
    - If insufficient_content is False, extracts readiness, summary, strongest_signal, biggest_gap,
      audio, language, video, and general evaluation blocks.
    """
    if insufficient_content:
        return {
            "insufficient_content": True,
            "readiness": None,
            "summary": None,
            "strongest_signal": None,
            "biggest_gap": None,
            "audio": None,
            "language": None,
            "video": None,
            "general": None,
        }

    # If insufficient_content is False but no evaluation records exist yet (e.g. EVALUATING or unsubmitted)
    if not transcript_eval and not audio_eval and not video_eval:
        return {
            "insufficient_content": False,
            "readiness": None,
            "summary": None,
            "strongest_signal": None,
            "biggest_gap": None,
            "audio": None,
            "language": None,
            "video": None,
            "general": None,
        }

    # Detect evaluation type: technical takes priority if present
    t_eval = transcript_eval or {}

    tech_eval = t_eval.get("technical_evaluation") if isinstance(t_eval, dict) else None
    if isinstance(tech_eval, dict):
        # ── Technical Assessment path ──────────────────────────────────────
        oa = tech_eval.get("overall_assessment") or {}
        if not isinstance(oa, dict):
            oa = {}

        a_eval = audio_eval or {}
        audio_inner = a_eval.get("audio_evaluation") if isinstance(a_eval, dict) else {}
        if not audio_inner and isinstance(a_eval, dict) and ("factors" in a_eval or "summary" in a_eval):
            audio_inner = a_eval
        if not isinstance(audio_inner, dict):
            audio_inner = {}

        v_eval = video_eval or {}
        video_inner = v_eval.get("video_evaluation") if isinstance(v_eval, dict) else {}
        if not video_inner and isinstance(v_eval, dict) and ("factors" in v_eval or "summary" in v_eval):
            video_inner = v_eval
        if not isinstance(video_inner, dict):
            video_inner = {}

        top_strengths = oa.get("top_strengths") or []
        priority_improvements = oa.get("priority_improvements") or []

        return {
            "insufficient_content": False,
            "readiness": oa.get("rating") or oa.get("readiness"),
            "summary": oa.get("summary") or oa.get("executive_summary"),
            "strongest_signal": top_strengths[0] if top_strengths else None,
            "biggest_gap": priority_improvements[0] if priority_improvements else None,
            "audio": audio_inner,
            "language": {},
            "video": video_inner,
            "general": None,
            "technical_evaluation": tech_eval,
        }

    hm_eval = t_eval.get("hiring_manager_evaluation") if isinstance(t_eval, dict) else None
    if isinstance(hm_eval, dict):
        return _build_hiring_manager_eval_dict(hm_eval, audio_eval, video_eval)

    # ── JD Intro Assessment path ──────────────────────────────────────────
    jd_intro_eval = t_eval.get("jd_intro_evaluation") if isinstance(t_eval, dict) else None
    if isinstance(jd_intro_eval, dict):
        oa = jd_intro_eval.get("overall_assessment") or {}
        req_coverage = jd_intro_eval.get("requirement_coverage") or []
        readiness = oa.get("readiness")
        # Enforce consistency based on 70/30 weighting and coverage
        if isinstance(req_coverage, list) and req_coverage:
            must_haves = [
                r for r in req_coverage
                if isinstance(r, dict) and str(r.get("importance", "")).upper() == "MUST_HAVE"
            ]
            nice_to_haves = [
                r for r in req_coverage
                if isinstance(r, dict) and str(r.get("importance", "")).upper() == "NICE_TO_HAVE"
            ]

            def calc_cov(items):
                if not items:
                    return 0.0
                pts = 0.0
                for it in items:
                    s = it.get("status")
                    ir = it.get("in_resume")
                    # Resume alone earns ZERO credit; candidate MUST speak the skill to earn weight
                    if s == "COVERED":
                        pts += 1.0 if ir is not False else 0.5
                    elif s == "PARTIAL":
                        pts += 0.5
                    # NOT_MENTIONED earns 0.0 points, regardless of in_resume being True
                return (pts / len(items)) * 100.0

            m_pct = calc_cov(must_haves) if must_haves else 0.0
            n_pct = calc_cov(nice_to_haves) if nice_to_haves else 0.0
            if must_haves and nice_to_haves:
                tot_pct = (m_pct * 0.70) + (n_pct * 0.30)
            elif must_haves:
                tot_pct = m_pct
            else:
                tot_pct = calc_cov(req_coverage)

            if tot_pct < 35.0:
                target_readiness = "WEAK"
                target_alignment = "WEAK_FIT"
            elif tot_pct < 50.0:
                target_readiness = "NEEDS_POLISH"
                target_alignment = "PARTIAL_FIT"
            elif tot_pct <= 80.0:
                target_readiness = "GOOD"
                target_alignment = "GOOD_FIT"
            else:
                target_readiness = "STRONG"
                target_alignment = "STRONG_FIT"

            readiness = target_readiness
            oa["readiness"] = target_readiness
            oa["jd_alignment"] = target_alignment
        summary = oa.get("summary")
        strongest_signal = oa.get("strongest_signal")
        biggest_gap = oa.get("biggest_gap")
        # Audio telemetry metrics
        a_eval = audio_eval or {}
        audio_inner = a_eval.get("audio_evaluation") if isinstance(a_eval, dict) else {}
        if not audio_inner and isinstance(a_eval, dict) and ("factors" in a_eval or "summary" in a_eval):
            audio_inner = a_eval
        if not isinstance(audio_inner, dict):
            audio_inner = {}
        audio_factors = audio_inner.get("factors") or {}
        # Video composure metrics
        v_eval = video_eval or {}
        video_inner = v_eval.get("video_evaluation") if isinstance(v_eval, dict) else {}
        if not video_inner and isinstance(v_eval, dict) and ("factors" in v_eval or "summary" in v_eval):
            video_inner = v_eval
        if not isinstance(video_inner, dict):
            video_inner = {}
        # Language summary block
        language_dict = {
            "fluency": audio_factors.get("fluency") or {},
            "filler_word_usage": audio_factors.get("filler_word_usage") or {},
            "pace": audio_factors.get("pace") or {},
            "introduction_quality": jd_intro_eval.get("introduction_quality") or {},
        }
        # General / JD-aligned diagnostic feedback block
        fa = jd_intro_eval.get("final_assessment") or {}
        general_dict = {
            "jd_validation": jd_intro_eval.get("jd_validation") or {},
            "jd_analysis": jd_intro_eval.get("jd_analysis") or {},
            "requirement_coverage": jd_intro_eval.get("requirement_coverage") or [],
            "role_alignment": jd_intro_eval.get("role_alignment") or {},
            "career_story": jd_intro_eval.get("career_story") or {},
            "current_role_and_project": jd_intro_eval.get("current_role_and_project") or {},
            "technical_alignment": jd_intro_eval.get("technical_alignment") or {},
            "value_proposition": jd_intro_eval.get("value_proposition") or {},
            "tailoring_quality": jd_intro_eval.get("tailoring_quality") or {},
            "strongest_points": jd_intro_eval.get("strongest_points") or [],
            "critical_gaps": jd_intro_eval.get("critical_gaps") or [],
            "priority_improvements": jd_intro_eval.get("priority_improvements") or [],
            "suggested_opening": jd_intro_eval.get("suggested_opening") or {},
            "final_assessment": fa,
            "most_important_improvement": fa.get("most_important_improvement"),
            "skill_breakdown": oa.get("skill_breakdown") or {},
        }
        return {
            "insufficient_content": False,
            "readiness": readiness,
            "summary": summary,
            "strongest_signal": strongest_signal,
            "biggest_gap": biggest_gap,
            "audio": audio_inner,
            "language": language_dict,
            "video": video_inner,
            "general": general_dict,
            "jd_intro_evaluation": jd_intro_eval,
        }

    # ── Intro / Recruiter Assessment path ─────────────────────────────────
    intro_eval = {}
    if isinstance(t_eval, dict):
        intro_eval = (
            t_eval.get("recruiter_evaluation")
            or t_eval.get("intro_evaluation")
            or {}
        )
        if not intro_eval and "overall_assessment" in t_eval:
            intro_eval = t_eval
    if not isinstance(intro_eval, dict):
        intro_eval = {}

    oa = intro_eval.get("overall_assessment") or {}
    if not isinstance(oa, dict):
        oa = {}
    top_strengths = oa.get("top_strengths") or []
    priority_improvements = oa.get("priority_improvements") or []
    readiness = oa.get("readiness") or oa.get("rating")
    summary = oa.get("summary") or oa.get("executive_summary")
    strongest_signal = oa.get("strongest_signal") or (top_strengths[0] if top_strengths else None)
    biggest_gap = oa.get("biggest_gap") or (priority_improvements[0] if priority_improvements else None)

    # Extract audio_eval
    a_eval = audio_eval or {}
    audio_inner = a_eval.get("audio_evaluation") if isinstance(a_eval, dict) else {}
    if not audio_inner and isinstance(a_eval, dict) and ("factors" in a_eval or "summary" in a_eval):
        audio_inner = a_eval
    if not isinstance(audio_inner, dict):
        audio_inner = {}

    audio_factors = audio_inner.get("factors") or {}
    if not isinstance(audio_factors, dict):
        audio_factors = {}

    # Extract video_eval
    v_eval = video_eval or {}
    video_inner = v_eval.get("video_evaluation") if isinstance(v_eval, dict) else {}
    if not video_inner and isinstance(v_eval, dict) and ("factors" in v_eval or "summary" in v_eval):
        video_inner = v_eval
    if not isinstance(video_inner, dict):
        video_inner = {}

    # Build language block
    language_dict = {
        "fluency": audio_factors.get("fluency") or {},
        "filler_word_usage": audio_factors.get("filler_word_usage") or {},
        "pace": audio_factors.get("pace") or {},
        "introduction_quality": intro_eval.get("introduction_quality") or intro_eval.get("communication_and_delivery") or {},
    }

    # Build general block
    fa = intro_eval.get("final_assessment") or {}
    if not isinstance(fa, dict):
        fa = {}

    ai_eng_raw = intro_eval.get("ai_engineering") or intro_eval.get("agentic_ai") or {}
    ai_eng_dict = dict(ai_eng_raw) if isinstance(ai_eng_raw, dict) else {}
    if "readiness" not in ai_eng_dict:
        ai_eng_dict["readiness"] = ai_eng_dict.get("overall_status")
    if "summary" not in ai_eng_dict:
        ai_eng_dict["summary"] = ai_eng_dict.get("observation")

    general_dict = {
        "career_story": intro_eval.get("career_story") or intro_eval.get("background_and_experience") or {},
        "current_project_clarity": intro_eval.get("current_project") or {},
        "ai_engineering_depth": fa.get("ai_engineering_depth"),
        "software_engineering_depth": fa.get("software_engineering_depth") or fa.get("production_engineering_depth"),
        "production_engineering_depth": fa.get("production_engineering_depth"),
        "transition_quality": fa.get("transition_quality"),
        "most_important_improvement": fa.get("most_important_improvement"),
        "ai_engineering": ai_eng_dict,
        "software_engineering": intro_eval.get("software_engineering") or {},
        "rag_and_retrieval": intro_eval.get("rag_and_retrieval") or {},
        "cloud_and_infrastructure": intro_eval.get("cloud_and_infrastructure") or {},
        "cicd_and_delivery": intro_eval.get("cicd_and_delivery") or {},
        "models_and_ai_platforms": intro_eval.get("models_and_ai_platforms") or {},
        "ai_engineering_evolution": intro_eval.get("ai_engineering_evolution") or {},
        "current_role": intro_eval.get("current_role") or {},
        "technology_inventory": intro_eval.get("technology_inventory") or {},
        "strongest_points": intro_eval.get("strongest_points") or [],
        "critical_gaps": intro_eval.get("critical_gaps") or [],
        "priority_improvements": intro_eval.get("priority_improvements") or [],
        # Recruiter-specific dimensions
        "background_and_experience": intro_eval.get("background_and_experience") or intro_eval.get("career_story") or {},
        "role_motivation": intro_eval.get("role_motivation") or {},
        "communication_and_delivery": intro_eval.get("communication_and_delivery") or {},
        "logistics_and_expectations": intro_eval.get("logistics_and_expectations") or {},
        "question_evaluations": intro_eval.get("question_evaluations") or [],
    }

    # Pass through any other extra fields from intro_eval
    for k, v in intro_eval.items():
        if k not in ("overall_assessment", "introduction_quality", "final_assessment", "agentic_ai", "current_project") and k not in general_dict:
            general_dict[k] = v

    result = {
        "insufficient_content": False, 
        "readiness": readiness,
        "summary": summary,
        "strongest_signal": strongest_signal,
        "biggest_gap": biggest_gap,
        "audio": audio_inner,
        "language": language_dict,
        "video": video_inner,
        "general": general_dict,
    }
    if t_eval.get("recruiter_evaluation") or "background_and_experience" in intro_eval:
        result["recruiter_evaluation"] = intro_eval
        result["question_evaluations"] = intro_eval.get("question_evaluations") or []
    return result


@cache_result(ttl=300, prefix="aiprep")
def candidate_get_assessment_detail_logic(
    db: Session,
    current_user: AuthUserORM,
    candidate_id: Union[int, str],
    assessment_id: Union[int, str],
) -> CandidateAssessmentUnifiedResponse:
    """
    Returns the complete details of a specific assessment for a candidate.

    Authorization:
    - Candidates can only access their own assessments; attempting to access another
      candidate's data raises HTTP 403 at two independent enforcement points:
        1. _resolve_candidate_id() rejects a mismatched candidate_id path param.
        2. An ownership check confirms the fetched assessment belongs to the resolved candidate.
    - Staff / admin users may access any candidate's assessment via the same endpoint.
    """
    # --- Fetch assessment (by integer PK or UUID string) ---
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")

    is_staff = is_staff_or_admin(current_user)

    # --- Ownership check: Candidates can only access their own assessment ---
    # Staff / admin users are authorized to inspect any candidate's assessment.
    if not is_staff:
        resolved_candidate_id = _resolve_candidate_id(db, current_user, requested_id=candidate_id)
        if assessment.candidate_id != resolved_candidate_id:
            raise HTTPException(
                status_code=403,
                detail="You do not have permission to access this assessment.",
            )
    else:
        resolved_candidate_id = assessment.candidate_id

    try:
        sentry_sdk.set_tag("endpoint", "candidate_get_assessment_detail")
        sentry_sdk.set_tag("candidate_id", str(resolved_candidate_id))
        sentry_sdk.set_tag("assessment_id", str(assessment_id))
    except Exception:
        pass

    # --- Build `telemetry` block (transcript + telemetry) ---
    if assessment.data_record:
        raw_transcript = assessment.data_record.transcript or {}
        if isinstance(raw_transcript, dict):
            transcript_data = {
                "full_text": raw_transcript.get("full_text", ""),
                "word_count": raw_transcript.get("word_count", 0),
                "segments": raw_transcript.get("segments", []),
            }
        elif isinstance(raw_transcript, str):
            words = [w for w in raw_transcript.split() if w]
            transcript_data = {
                "full_text": raw_transcript,
                "word_count": len(words),
                "segments": [],
            }
        else:
            transcript_data = {
                "full_text": "",
                "word_count": 0,
                "segments": [],
            }
        raw_audio_tel = assessment.data_record.audio_telemetry
        audio_telemetry = dict(raw_audio_tel) if isinstance(raw_audio_tel, dict) else {}

        # Ensure duration, pace, and fillers are populated if missing in older assessment records
        if not audio_telemetry.get("duration_seconds") and not audio_telemetry.get("total_audio_duration_seconds"):
            dur_total = None
            if assessment.completed_at and assessment.started_at:
                dur_total = (assessment.completed_at - assessment.started_at).total_seconds()
            if dur_total and dur_total > 0:
                audio_telemetry["duration_seconds"] = round(dur_total, 1)
                audio_telemetry["total_audio_duration_seconds"] = round(dur_total, 1)

        if not audio_telemetry.get("speaking_duration_sec") and not audio_telemetry.get("speaking_duration_seconds"):
            dur = None
            if assessment.completed_at and assessment.started_at:
                dur = (assessment.completed_at - assessment.started_at).total_seconds()
            elif transcript_data.get("segments"):
                segs = transcript_data["segments"]
                if segs and isinstance(segs[-1], dict) and segs[-1].get("end"):
                    dur = float(segs[-1]["end"])
            if dur and dur > 0:
                audio_telemetry["speaking_duration_sec"] = round(dur, 1)
                audio_telemetry["speaking_duration_seconds"] = round(dur, 1)

        dur_sec = float(audio_telemetry.get("speaking_duration_sec") or audio_telemetry.get("speaking_duration_seconds") or 0.0)
        word_count = transcript_data.get("word_count", 0)
        if not audio_telemetry.get("words_per_minute") and not audio_telemetry.get("wpm"):
            if dur_sec > 0 and word_count > 0:
                audio_telemetry["words_per_minute"] = int(round((word_count / dur_sec) * 60.0))

        filler_val = audio_telemetry.get("filler_word_count")
        if filler_val is None:
            filler_val = audio_telemetry.get("filler_count")
        
        if filler_val is None or int(filler_val or 0) <= 0:
            full_txt = transcript_data.get("full_text", "")
            if not full_txt and assessment.data_record and assessment.data_record.questions:
                q_texts = [
                    str(q.get("transcript") or q.get("transcript_text") or "")
                    for q in assessment.data_record.questions
                    if isinstance(q, dict)
                ]
                full_txt = " ".join([t for t in q_texts if t])

            if full_txt:
                import re
                filler_patterns = {
                    "um": r"\bum+\b",
                    "uh": r"\buh+\b",
                    "er": r"\ber+\b",
                    "ah": r"\bah+\b",
                    "like": r"\blike\b",
                    "you know": r"\byou know\b",
                    "actually": r"\bactually\b",
                    "basically": r"\bbasically\b",
                    "sort of": r"\bsort of\b",
                    "kind of": r"\bkind of\b",
                    "i mean": r"\bi mean\b",
                    "right": r"\bright\b",
                }
                detected_fillers = 0
                detected_breakdown = {}
                for f, pattern in filler_patterns.items():
                    matches = re.findall(pattern, full_txt.lower())
                    if matches:
                        count = len(matches)
                        if f in ["like", "actually", "basically", "right"]:
                            if count > 1:
                                excess = count - 1
                                detected_fillers += excess
                                detected_breakdown[f] = excess
                        else:
                            detected_fillers += count
                            detected_breakdown[f] = count
                if detected_fillers > 0:
                    audio_telemetry["filler_word_count"] = detected_fillers
                    audio_telemetry["filler_count"] = detected_fillers
                    audio_telemetry["filler_words"] = list(detected_breakdown.keys())
                    audio_telemetry["filler_breakdown"] = detected_breakdown
        raw_video_tel = assessment.data_record.video_telemetry
        video_telemetry = raw_video_tel if isinstance(raw_video_tel, dict) else {}
    else:
        transcript_data = {
            "full_text": "",
            "word_count": 0,
            "segments": [],
        }
        audio_telemetry = {}
        video_telemetry = {}

    # --- Build `assessment_eval` block ---
    status_str = (
        assessment.status.value
        if hasattr(assessment.status, "value")
        else str(assessment.status or "")
    ).upper()

    if assessment.report_record:
        # Full evaluation completed and report exists in DB
        assessment_eval_dict = build_assessment_eval_dict(
            transcript_eval=assessment.report_record.transcript_evaluation,
            audio_eval=assessment.report_record.audio_evaluation,
            video_eval=assessment.report_record.video_evaluation,
            insufficient_content=False,
        )
    elif status_str == "COMPLETED":
        # Assessment finished without a report: gatekeeper rejected it during submission
        assessment_eval_dict = build_assessment_eval_dict(
            insufficient_content=True,
        )
    else:
        # Still EVALUATING, IN_PROGRESS, PENDING, or FAILED: not rejected by gatekeeper
        assessment_eval_dict = build_assessment_eval_dict(
            insufficient_content=False,
        )

    assessment_eval_obj = AssessmentEvalData(**assessment_eval_dict)

    # Sanitize any accidental hardcoded demo YouTube URLs or legacy mock URLs previously stored in DB
    if assessment.youtube_url and ("UF8uR6Z6KLc" in assessment.youtube_url or "aiprep_rec_" in assessment.youtube_url):
        assessment.youtube_url = None
        try:
            crud.update_assessment_media_url(db, assessment.id, None)
        except Exception:
            pass

    has_valid_youtube = bool(
        assessment.youtube_url and
        "UF8uR6Z6KLc" not in assessment.youtube_url and
        "aiprep_rec_" not in assessment.youtube_url
    )

    # Check if a recorded media file exists in storage for direct playback
    has_recording = False
    recording_url = None
    assembled_media = None
    if assessment.candidate_id and assessment.id:
        adir = os.path.join(STORAGE_BASE_DIR, str(assessment.candidate_id), str(assessment.id))
        if os.path.exists(adir):
            candidate_files = []
            for fname in os.listdir(adir):
                fpath = os.path.join(adir, fname)
                if os.path.isfile(fpath) and os.path.getsize(fpath) > 0 and any(fname.endswith(ext) for ext in (".webm", ".mp4", ".wav", ".mp3", ".ogg")):
                    candidate_files.append((fname, fpath))
            if candidate_files:
                has_recording = True
                media_type_path = "audio" if "AUDIO" in str(assessment.media_type or "").upper() else "video"
                recording_url = f"/api/aiprep/assessments/{assessment.id}/{media_type_path}"

    # Extract questions list from assessment data record
    questions_list = []
    ALLOWED_QUESTION_FIELDS = {
        "id", "question_id", "question_text", "category", "difficulty",
        "order", "processing_status", "transcript", "audio_telemetry", "word_count"
    }
    if assessment.data_record and assessment.data_record.questions:
        for q in assessment.data_record.questions:
            if isinstance(q, dict):
                clean_q = {k: v for k, v in q.items() if k in ALLOWED_QUESTION_FIELDS}
                # Ensure clean question_id is exposed
                clean_q["question_id"] = clean_q.get("question_id") or clean_q.get("id")
                questions_list.append(clean_q)

    return CandidateAssessmentUnifiedResponse(
        id=assessment.id,
        assessment_uuid=str(assessment.assessment_uuid) if assessment.assessment_uuid else None,
        candidate_id=assessment.candidate_id,
        assessment_type=assessment.assessment_type,
        media_type=assessment.media_type,
        status=assessment.status,
        started_at=assessment.started_at,
        completed_at=assessment.completed_at,
        youtube_url=assessment.youtube_url,
        consent=assessment.consent,
        job_description=assessment.job_description,
        has_recording=has_recording,
        recording_url=recording_url,
        assembled_media=assembled_media,
        questions=assessment.data_record.questions if assessment.data_record and assessment.data_record.questions else [],
        data=CandidateAssessmentUnifiedData(
            questions=questions_list, 
            transcript=transcript_data,
            audio_telemetry=audio_telemetry,
            video_telemetry=video_telemetry,
            assessment_eval=assessment_eval_obj,
            assembled_media=assembled_media,
        ),
    )


MIN_TRANSCRIPT_WORDS_THRESHOLD = int(os.getenv("AIPREP_MIN_WORDS_THRESHOLD", "10"))
MIN_INTERVIEW_DURATION_SECONDS = float(os.getenv("AIPREP_MIN_DURATION_SECONDS", "20.0"))


def evaluate_gatekeeper_flag(
    word_count: int,
    duration_seconds: float,
    min_words: int = MIN_TRANSCRIPT_WORDS_THRESHOLD,
    min_duration: float = MIN_INTERVIEW_DURATION_SECONDS,
) -> bool:
    """
    Evaluates gatekeeper flag for assessment content sufficiency.
    Returns True if content is INSUFFICIENT (Flag is ON).

    CRITICAL REQUIREMENTS:
    - Strictly considers ONLY the words of the transcript and interview duration time.
    - Does NOT consider silence percentage or acoustic DSP metrics.
    - If candidate took the whole interview in silence or mute, word_count is 0 (< min_words),
      evaluating to True (insufficient_content: True).
    - If interview duration is less than min_duration seconds, evaluating to True.
    - This flag is evaluated in-memory and is NOT stored in the database.
    """
    if word_count < min_words:
        return True
    if duration_seconds < min_duration:
        return True
    return False


def _stitch_assessment_chunks(
    candidate_id: int,
    assessment_id: int,
    total_chunks_uploaded: Optional[int] = None,
) -> str:
    """Stitches chunks from chunks/ into assembled.webm, or returns existing assembled media."""
    from fapi.ai_prep.core.video_processor_engine import validate_chunk_sequence

    assessment_dir = os.path.abspath(os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment_id)))
    video_path = os.path.join(assessment_dir, "assembled.webm")
    audio_path = os.path.join(assessment_dir, "audio.wav")
    chunk_dir = os.path.join(assessment_dir, "chunks")

    if os.path.exists(chunk_dir):
        uploaded = []
        try:
            for fname in os.listdir(chunk_dir):
                if fname.startswith("chunk_") and fname.endswith(".webm"):
                    try:
                        num = int(fname.replace("chunk_", "").replace(".webm", ""))
                        uploaded.append(num)
                    except ValueError:
                        pass
        except (PermissionError, OSError) as err:
            logger.error("Could not read chunk directory %s: %s", chunk_dir, err)
            raise HTTPException(status_code=500, detail="Failed to access chunk storage on server")

        if uploaded:
            uploaded = sorted(list(set(uploaded)))
            total_expected = total_chunks_uploaded if (total_chunks_uploaded and total_chunks_uploaded > 0) else len(uploaded)
            start_index = 0 if (0 in uploaded or (uploaded and min(uploaded) == 0)) else 1

            seq_val = validate_chunk_sequence(existing_chunks=uploaded, total_expected=total_expected, start_index=start_index)
            if not seq_val["is_valid"]:
                logger.warning("Chunk assembly rejected for assessment %s: %s", assessment_id, seq_val["error"])
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Incomplete chunk sequence. {seq_val['error']}",
                )

            chunk_files = []
            for i in range(start_index, start_index + total_expected):
                p1 = os.path.join(chunk_dir, f"chunk_{i}.webm")
                p2 = os.path.join(chunk_dir, f"chunk_{i:04d}.webm")
                if os.path.exists(p1):
                    chunk_files.append(p1)
                elif os.path.exists(p2):
                    chunk_files.append(p2)
                else:
                    chunk_files.append(p1)

            try:
                os.makedirs(assessment_dir, exist_ok=True)
                with open(video_path, "wb") as outfile:
                    for cf in chunk_files:
                        if not os.path.exists(cf):
                            raise FileNotFoundError(f"Chunk file missing: {cf}")
                        with open(cf, "rb") as infile:
                            shutil.copyfileobj(infile, outfile, length=1024 * 1024)
                # Remux with -c copy to ensure WebM has proper Duration and Cues for seeking
                remux_video = os.path.join(assessment_dir, "assembled_indexed.webm")
                try:
                    ffmpeg_bin = getattr(settings, "FFMPEG_PATH", "ffmpeg")
                    subprocess.run(
                        [ffmpeg_bin, "-y", "-i", video_path, "-c", "copy", remux_video],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=30,
                    )
                    if os.path.exists(remux_video) and os.path.getsize(remux_video) > 0:
                        os.replace(remux_video, video_path)
                except Exception as rx_err:
                    logger.warning("Fast remux for chunk assembly seek indexing failed: %s", rx_err)
            except Exception as asm_err:
                logger.error("Chunk assembly failed for assessment %s: %s", assessment_id, asm_err)
                raise HTTPException(status_code=500, detail=f"Failed to assemble media chunks: {asm_err}")

    if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
        return video_path
    if os.path.exists(audio_path) and os.path.getsize(audio_path) > 0:
        return audio_path

    raise HTTPException(status_code=400, detail="No media chunks or recordings found to assemble for this assessment")


def _stitch_question_chunks(
    candidate_id: int,
    assessment_id: int,
    all_questions: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Stitches individual per-question audio/video chunks into assembled.webm for YouTube upload and persistent playback."""
    assessment_dir = os.path.abspath(os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment_id)))
    video_path = os.path.join(assessment_dir, "assembled.webm")
    questions_dir = os.path.join(assessment_dir, "questions")

    if not os.path.exists(questions_dir):
        if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
            return video_path
        return ""

    chunk_files = []
    if all_questions:
        for q in all_questions:
            if isinstance(q, dict) and (q.get("id") or q.get("question_id")):
                qid = str(q.get("id") or q.get("question_id"))
                q_vfile = os.path.join(questions_dir, qid, "video.webm")
                q_afile = os.path.join(questions_dir, qid, "audio.webm")
                target_f = q_vfile if (os.path.exists(q_vfile) and os.path.getsize(q_vfile) > 0) else (q_afile if (os.path.exists(q_afile) and os.path.getsize(q_afile) > 0) else None)
                if target_f:
                    chunk_files.append(os.path.abspath(target_f))

    if not chunk_files and os.path.exists(questions_dir):
        try:
            for qid_dir in sorted(os.listdir(questions_dir)):
                q_vfile = os.path.join(questions_dir, qid_dir, "video.webm")
                q_afile = os.path.join(questions_dir, qid_dir, "audio.webm")
                target_f = q_vfile if (os.path.exists(q_vfile) and os.path.getsize(q_vfile) > 0) else (q_afile if (os.path.exists(q_afile) and os.path.getsize(q_afile) > 0) else None)
                if target_f:
                    chunk_files.append(os.path.abspath(target_f))
        except Exception as scan_err:
            logger.warning("Error scanning questions directory %s: %s", questions_dir, scan_err)

    if not chunk_files:
        if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
            return video_path
        return ""

    # Detect if any chunk contains video
    has_video = any("video" in os.path.basename(cf) for cf in chunk_files)
    if not has_video and av:
        try:
            with av.open(chunk_files[0]) as probe_c:
                if any(s.type == "video" for s in probe_c.streams):
                    has_video = True
        except Exception:
            pass

    os.makedirs(assessment_dir, exist_ok=True)

    # 1. Video Concatenation
    if has_video:
        ffmpeg_bin = getattr(settings, "FFMPEG_PATH", "ffmpeg")
        concat_list_path = os.path.abspath(os.path.join(assessment_dir, f"concat_{assessment_id}.txt"))
        temp_indexed_files = []
        try:
            # Pre-index each question chunk with FFmpeg (-c copy) to populate exact Duration and Cues header
            indexed_chunks = []
            for idx, cf in enumerate(chunk_files):
                abs_cf = os.path.abspath(cf)
                indexed_target = os.path.abspath(os.path.join(assessment_dir, f"_idx_{idx}_{os.path.basename(cf)}"))
                remux_cmd = [
                    ffmpeg_bin, "-y", "-i", abs_cf, "-c", "copy", indexed_target
                ]
                r = subprocess.run(remux_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                if r.returncode == 0 and os.path.exists(indexed_target) and os.path.getsize(indexed_target) > 0:
                    indexed_chunks.append(indexed_target)
                    temp_indexed_files.append(indexed_target)
                else:
                    indexed_chunks.append(abs_cf)

            with open(concat_list_path, "w") as f:
                for icf in indexed_chunks:
                    f.write(f"file '{os.path.abspath(icf)}'\n")

            cmd = [
                ffmpeg_bin,
                "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", concat_list_path,
                "-c", "copy",
                video_path,
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            if res.returncode == 0 and os.path.exists(video_path) and os.path.getsize(video_path) > 0:
                logger.info("[Stitch] Successfully concatenated %d video question chunks into %s (%d bytes)", len(chunk_files), video_path, os.path.getsize(video_path))
                return video_path
            else:
                err_msg = res.stderr.decode(errors="ignore") if res.stderr else ""
                logger.warning("[Stitch] FFmpeg copy concat returned %s (%s), trying re-encode concat", res.returncode, err_msg[:300])
                re_cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-f", "concat",
                    "-safe", "0",
                    "-i", concat_list_path,
                    "-c:v", "libvpx",
                    "-deadline", "realtime",
                    "-cpu-used", "8",
                    "-crf", "32",
                    "-b:v", "1M",
                    "-c:a", "libopus",
                    video_path,
                ]
                re_res = subprocess.run(re_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
                if re_res.returncode == 0 and os.path.exists(video_path) and os.path.getsize(video_path) > 0:
                    logger.info("[Stitch] Re-encode concat succeeded for %s", video_path)
                    return video_path
                else:
                    re_err = re_res.stderr.decode(errors="ignore") if re_res.stderr else ""
                    logger.warning("[Stitch] FFmpeg re-encode concat returned %s (%s)", re_res.returncode, re_err[:300])
        except Exception as v_err:
            logger.warning("[Stitch] Video concat error: %s, falling back to PyAV audio stitch", v_err)
        finally:
            if os.path.exists(concat_list_path):
                try:
                    os.remove(concat_list_path)
                except Exception:
                    pass
            for tif in temp_indexed_files:
                if os.path.exists(tif):
                    try:
                        os.remove(tif)
                    except Exception:
                        pass
        if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
            return video_path

    # 2. Audio-only stitching (PyAV mono libopus)
    if not av:
        logger.warning("PyAV (av) not available for WebM stitching")
        return ""

    try:
        out_container = av.open(video_path, mode="w", format="webm")
        out_stream = out_container.add_stream("libopus", rate=48000)
        out_stream.layout = "mono"

        sample_offset = 0
        for cf in chunk_files:
            try:
                with av.open(cf) as in_container:
                    in_audio = next((s for s in in_container.streams if s.type == "audio"), None)
                    if not in_audio:
                        continue
                    resampler = av.AudioResampler(format="fltp", layout="mono", rate=48000)
                    for packet in in_container.demux(in_audio):
                        for frame in packet.decode():
                            for rframe in resampler.resample(frame):
                                rframe.pts = sample_offset
                                rframe.time_base = Fraction(1, 48000)
                                for out_pkt in out_stream.encode(rframe):
                                    out_container.mux(out_pkt)
                                sample_offset += rframe.samples
            except Exception as cf_err:
                logger.warning("Could not decode chunk %s during stitch: %s", cf, cf_err)

        # Flush encoder
        for out_pkt in out_stream.encode(None):
            out_container.mux(out_pkt)
        out_container.close()

        logger.info("[Stitch] Successfully assembled %d question chunks for assessment %s: %s (%d bytes, %.1fs)", len(chunk_files), assessment_id, video_path, os.path.getsize(video_path), sample_offset / 48000 if sample_offset else 0)
        return video_path
    except Exception as asm_err:
        logger.error("Question chunk assembly failed for assessment %s: %s", assessment_id, asm_err)
        return ""


def resolve_storage_plan(
    consent: Optional[Dict[str, Any]],
    media_type: Optional[str],
    formatted_transcript: Dict[str, Any],
    formatted_audio_telemetry: Dict[str, Any],
    formatted_video_telemetry: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Centralized resolver that determines candidate consent flags and corresponding
    data payloads to persist in the database, preserving all existing schemas.
    """
    consent_dict = consent if isinstance(consent, dict) else {}
    save_recording = bool(consent_dict.get("save_recording", True))
    save_transcript = bool(consent_dict.get("save_transcript", True))
    video_analytics = bool(consent_dict.get("video_analytics", True))
    if (media_type or "").upper() == "AUDIO":
        video_analytics = False

    transcript_to_persist = formatted_transcript if save_transcript else {
        "full_text": "",
        "word_count": formatted_transcript.get("word_count", 0),
        "segments": [],
        "saved": False,
    }
    audio_telemetry_to_persist = formatted_audio_telemetry if save_recording else {}
    video_telemetry_to_persist = formatted_video_telemetry if video_analytics else {}

    return {
        "save_recording": save_recording,
        "save_transcript": save_transcript,
        "video_analytics": video_analytics,
        "transcript_to_persist": transcript_to_persist,
        "audio_telemetry_to_persist": audio_telemetry_to_persist,
        "video_telemetry_to_persist": video_telemetry_to_persist,
    }


async def _background_evaluation_pipeline(
    assessment_id: int,
    in_memory_transcript_text: str,
    in_memory_audio_telemetry: Dict[str, Any],
    in_memory_video_telemetry: Dict[str, Any],
    unconsented_media_to_delete: Optional[str] = None,
    openai_api_key: Optional[str] = None,
):
    """
    Executes asynchronous LLM evaluation in FastAPI BackgroundTasks without blocking HTTP response.
    Uses its own isolated worker SessionLocal() database session to prevent SQLAlchemy ClosedSessionError
    that occurs when request-scoped database sessions are closed upon HTTP response delivery.
    """
    try:
        await assessment_orchestrator.run_full_evaluation(
            assessment_id=assessment_id,
            in_memory_transcript_text=in_memory_transcript_text,
            in_memory_audio_telemetry=in_memory_audio_telemetry,
            in_memory_video_telemetry=in_memory_video_telemetry,
            openai_api_key=openai_api_key,
        )
        with SessionLocal() as worker_db:
            crud.update_assessment_status(worker_db, assessment_id, "COMPLETED")
    except Exception as err:
        logger.exception("Background LLM evaluation failed for assessment %s: %s", assessment_id, err)
        try:
            with SessionLocal() as worker_db:
                crud.update_assessment_status(worker_db, assessment_id, "FAILED")
        except Exception:
            pass
        stream_manager.publish_progress(
            assessment_id,
            status="FAILED",
            step="Processing Failed",
            progress=0,
            error=str(err),
        )
    finally:
        if unconsented_media_to_delete and os.path.exists(unconsented_media_to_delete):
            try:
                os.remove(unconsented_media_to_delete)
                logger.info("Successfully purged unconsented media file: %s", unconsented_media_to_delete)
            except Exception as cleanup_err:
                logger.warning("Could not delete unconsented media file %s: %s", unconsented_media_to_delete, cleanup_err)

async def _process_multi_question_audio_batch(
    db: Session,
    assessment_id: int,
    resolved_cand_id: int,
    audio_kwargs: Dict[str, Any],
    consent: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]]:
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment or (assessment.assessment_type or "").upper() not in ("TECHNICAL", "HIRING_MANAGER", "RECRUITER", "SYSTEM_DESIGN"):
        return None
    """
    Checks if this assessment has per-question audio files on disk (Technical Assessment).
    If present, processes each question's audio.webm with OpenAI Whisper API + Audio DSP
    and consolidates Q&A blocks for LLM evaluation.
    """
    existing_data = crud.get_assessment_data_by_assessment_id(db, assessment_id)
    all_questions = list(existing_data.questions or []) if (existing_data and existing_data.questions) else []
    base_dir = os.path.join(STORAGE_BASE_DIR, str(resolved_cand_id), str(assessment_id))
    
    has_multi_questions = False
    for q in all_questions:
        if isinstance(q, dict) and (q.get("id") or q.get("question_id")):
            qid = str(q.get("id") or q.get("question_id"))
            q_file_v = os.path.join(base_dir, "questions", qid, "video.webm")
            q_file_a = os.path.join(base_dir, "questions", qid, "audio.webm")
            if os.path.exists(q_file_v) or os.path.exists(q_file_a):
                has_multi_questions = True
                break

    if not has_multi_questions:
        return None

    logger.info("[FinalSubmit] Multi-question technical assessment detected for %s. Running Audio Engine per question...", assessment_id)

    # Bound concurrency to max 5 simultaneous audio jobs to prevent CPU/provider saturation
    sem = asyncio.Semaphore(int(os.getenv("AIPREP_MAX_CONCURRENT_AUDIO_JOBS", "5")))

    async def _analyze_single_question(q: Dict[str, Any]) -> None:
        if not isinstance(q, dict):
            return
        qid = q.get("id") or q.get("question_id")
        q_video_file = os.path.join(base_dir, "questions", str(qid), "video.webm")
        q_audio_file = os.path.join(base_dir, "questions", str(qid), "audio.webm")
        q_media_file = q_video_file if os.path.exists(q_video_file) else (q_audio_file if os.path.exists(q_audio_file) else None)

        if q_media_file and os.path.exists(q_media_file):
            # Extract audio from video if question was recorded in VIDEO mode
            target_q_audio = q_media_file
            is_video = str(getattr(assessment, "media_type", None) or "VIDEO").upper() == "VIDEO" or "video" in q_media_file
            if is_video and q_media_file.endswith((".webm", ".mp4", ".mkv")):
                q_wav = os.path.join(base_dir, "questions", str(qid), "audio.wav")
                try:
                    await asyncio.to_thread(
                        VideoProcessorEngine.extract_audio,
                        video_path=q_media_file,
                        output_audio_path=q_wav,
                    )
                    target_q_audio = q_wav
                except Exception as ext_err:
                    logger.warning("Per-question audio extraction failed (%s), using %s directly", ext_err, q_media_file)
                    target_q_audio = q_media_file
            try:
                async with sem:
                    q_audio_res = await asyncio.to_thread(
                        AudioMetricsEngine.process_audio_file,
                        target_q_audio,
                        **audio_kwargs,
                    )
                spk = q_audio_res.get("spoken_content") or {}
                tele = q_audio_res.get("audio_telemetry") or {}

                raw_transcript = spk.get("full_text") or spk.get("transcript_text") or ""
                q["transcript"] = raw_transcript
                q["word_count"] = spk.get("word_count") or len(raw_transcript.split())
                q["audio_telemetry"] = tele
                q["processing_status"] = "COMPLETED"
            except Exception as proc_err:
                logger.warning("Audio analysis failed for question %s: %s", qid, proc_err)
                q["transcript"] = ""
                q["word_count"] = 0
                q["audio_telemetry"] = {"speaking_duration_seconds": 0.0, "wpm": 0, "filler_count": 0, "silence_ratio": 1.0}
                q["processing_status"] = "FAILED"
                q["error"] = str(proc_err)
        else:
            # Candidate skipped this question
            q["transcript"] = ""
            q["word_count"] = 0
            q["audio_telemetry"] = {"speaking_duration_seconds": 0.0, "wpm": 0, "filler_count": 0, "silence_ratio": 1.0}
            q["processing_status"] = "COMPLETED"

    # Analyze all questions concurrently in parallel
    await asyncio.gather(*[_analyze_single_question(q) for q in all_questions if isinstance(q, dict)])
    
    # Consolidate structured Q&A blocks for LLM Context
    qa_blocks = []
    for idx, q in enumerate(all_questions, start=1):
        q_txt = q.get("question_text", f"Question {idx}")
        if q.get("processing_status") == "FAILED":
            ans_txt = "[Audio processing failed for this question]"
        else:
            ans_txt = q.get("transcript") or "[No response or skipped by candidate]"
        qa_blocks.append(f"[Question {idx}: {q_txt}]\nYour Answer: {ans_txt}")

    combined_text = "\n\n".join(qa_blocks)
    total_words = sum(q.get("word_count", 0) for q in all_questions if isinstance(q, dict))
    telemetries = [q.get("audio_telemetry", {}) for q in all_questions if isinstance(q, dict) and q.get("audio_telemetry")]
    total_speaking_duration = round(sum((t.get("speaking_duration_seconds") or 0.0) for t in telemetries), 1)
    active_tele = [t for t in telemetries if (t.get("speaking_duration_seconds") or 0) > 0]
    avg_wpm = int(sum(t.get("wpm", 0) for t in active_tele) / len(active_tele)) if active_tele else 0
    total_fillers = sum(t.get("filler_count", 0) for t in telemetries)
    avg_silence = round(sum(t.get("silence_ratio", 0.0) for t in active_tele) / len(active_tele), 2) if active_tele else 0.0

    spoken_content = {"full_text": combined_text, "word_count": total_words, "segments": []}
    raw_audio_telemetry = {
        "speaking_duration_seconds": total_speaking_duration,
        "wpm": avg_wpm,
        "filler_count": total_fillers,
        "silence_ratio": avg_silence,
        "total_audio_duration_seconds": total_speaking_duration,
    }

    # Redact question data BEFORE saving to DB if candidate opted out of consents
    save_transcript = bool(consent.get("save_transcript", True)) if consent else True
    save_recording = bool(consent.get("save_recording", True)) if consent else True

    persisted_questions = copy.deepcopy(all_questions)
    for q in persisted_questions:
        if isinstance(q, dict):
            if not save_transcript:
                q["transcript"] = ""
            if not save_recording:
                q["audio_telemetry"] = {}

    # Persist updated question metrics to DB
    crud.save_assessment_data(
        db=db,
        assessment_id=assessment_id,
        questions=persisted_questions,
        transcript=existing_data.transcript or {},
        audio_telemetry=existing_data.audio_telemetry or {},
        video_telemetry=existing_data.video_telemetry or {},
    )

    return spoken_content, raw_audio_telemetry, all_questions

async def candidate_submit_assessment_logic(
    db: Session,
    current_user: AuthUserORM,
    candidate_id: Union[int, str],
    assessment_id: Union[int, str],
    payload: Optional[CandidateSubmitAssessmentRequest] = None,
    status: Optional[str] = None,
    background_tasks: Optional[BackgroundTasks] = None,
    request: Optional[Request] = None,
    stream: bool = False,
) -> Union[CandidateSubmitAssessmentResponse, Dict[str, Any], StreamingResponse]:
    """
    Candidate Submit Assessment:
    - If status == 'cancelled' (e.g. Exit button clicked): updates assessment status to CANCELLED in DB
      and immediately returns {"Status": "CANCELLED"}, skipping all other assessment logic.
    - If stream=True or Accept: text/event-stream: streams real-time progress events directly over the PUT connection.
    - Otherwise:
      1. Validates candidate permissions and assessment existence.
      2. Stitches uploaded media chunks into assembled.webm.
      3. Runs Audio Engine (Whisper STT + acoustic metrics).
      4. Evaluates the gatekeeper flag (insufficient_content) strictly based on transcript word count
         and interview duration (ignores silence percentage; handles full-silence/mute as insufficient).
      5. Saves assessment data into DB.
      6. If flag is ON: updates status to COMPLETED, sets completed_at, skips LLM evaluation.
         If flag is OFF: updates status to EVALUATING, queues background LLM evaluation.
      7. Returns complete assessment metadata, telemetry, and report status.
    """
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    assessment_id_int = int(assessment.id) 

    resolved_cand_id = _resolve_candidate_id(
        db, current_user, requested_id=int(candidate_id) if str(candidate_id).isdigit() else None
    )
    if assessment.candidate_id != resolved_cand_id:
        raise HTTPException(status_code=403, detail="Candidates can only submit their own assessments")

    # Support both multipart/form-data (direct audio/video file upload + assessment_data JSON) and application/json
    uploaded_audio_path: Optional[str] = None
    uploaded_video_path: Optional[str] = None
    if payload is None and request is not None:
        ct = (request.headers.get("content-type") or "").lower()
        if "multipart/form-data" in ct:
            form = await request.form()
            audio_upload = form.get("audio")
            video_upload = form.get("video") or form.get("media")
            raw_data = form.get("assessment_data")
            if raw_data:
                try:
                    data_dict = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
                    payload = CandidateSubmitAssessmentRequest(**data_dict)
                except Exception as exc:
                    logger.warning("Could not parse assessment_data JSON in multipart submission: %s", exc)
                    payload = CandidateSubmitAssessmentRequest()
            else:
                payload = CandidateSubmitAssessmentRequest()

            # Handle direct video upload file (INTRO / JD_INTRO video mode)
            if video_upload and hasattr(video_upload, "filename") and video_upload.filename:
                assessment_dir = os.path.join(STORAGE_BASE_DIR, str(resolved_cand_id), str(assessment.id))
                os.makedirs(assessment_dir, exist_ok=True)
                saved_video = os.path.join(assessment_dir, "assembled.webm")
                with open(saved_video, "wb") as f_out:
                    if hasattr(video_upload, "file"):
                        shutil.copyfileobj(video_upload.file, f_out)
                    elif hasattr(video_upload, "read"):
                        content = await video_upload.read() if asyncio.iscoroutinefunction(video_upload.read) else video_upload.read()
                        f_out.write(content)
                if os.path.exists(saved_video) and os.path.getsize(saved_video) > 0:
                    remux_video = os.path.join(assessment_dir, "assembled_indexed.webm")
                    try:
                        ffmpeg_bin = getattr(settings, "FFMPEG_PATH", "ffmpeg")
                        subprocess.run(
                            [ffmpeg_bin, "-y", "-i", saved_video, "-c", "copy", remux_video],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            timeout=30,
                        )
                        if os.path.exists(remux_video) and os.path.getsize(remux_video) > 0:
                            os.replace(remux_video, saved_video)
                    except Exception as rx_err:
                        logger.warning("Fast remux for seek indexing failed: %s", rx_err)
                    uploaded_video_path = saved_video
                    logger.info("Successfully received direct multipart video upload: %s (%d bytes)", saved_video, os.path.getsize(saved_video))

            # Handle direct audio upload file (AUDIO mode)
            if audio_upload and hasattr(audio_upload, "filename") and audio_upload.filename:
                assessment_dir = os.path.join(STORAGE_BASE_DIR, str(resolved_cand_id), str(assessment.id))
                os.makedirs(assessment_dir, exist_ok=True)
                ext = os.path.splitext(audio_upload.filename)[1] or ".webm"
                saved_audio = os.path.join(assessment_dir, f"audio{ext}")
                with open(saved_audio, "wb") as f_out:
                    if hasattr(audio_upload, "file"):
                        shutil.copyfileobj(audio_upload.file, f_out)
                    elif hasattr(audio_upload, "read"):
                        content = await audio_upload.read() if asyncio.iscoroutinefunction(audio_upload.read) else audio_upload.read()
                        f_out.write(content)
                if os.path.exists(saved_audio) and os.path.getsize(saved_audio) > 0:
                    uploaded_audio_path = saved_audio
                    logger.info("Successfully received direct multipart audio upload: %s (%d bytes)", saved_audio, os.path.getsize(saved_audio))
        else:
            try:
                body = await request.json()
                payload = CandidateSubmitAssessmentRequest(**body) if body else CandidateSubmitAssessmentRequest()
            except Exception:
                payload = CandidateSubmitAssessmentRequest()

    payload = payload or CandidateSubmitAssessmentRequest()

    # If candidate clicked Exit button, change status to CANCELLED and return immediately
    status_override = (
        status or (payload.status if payload else None) or ""
    ).strip().upper()

    is_streaming_submission = bool(
        stream or (request is not None and "text/event-stream" in request.headers.get("accept", ""))
    )

    if status_override == "CANCELLED":
        crud.update_assessment_status(db, assessment.id, "CANCELLED")
        stream_manager.publish_progress(
            assessment.id,
            status="CANCELLED",
            step="Assessment Cancelled",
            progress=0,
        )
        if is_streaming_submission:
            async def sse_cancel_generator():
                yield f'data: {json.dumps({"status": "CANCELLED", "progress": 0})}\n\n'
            return StreamingResponse(
                sse_cancel_generator(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
            )
        return {
            "Status": "CANCELLED",
            "status": "CANCELLED",
            "assessment_id": assessment.id,
            "assessment_status": "CANCELLED",
            "message": "Assessment cancelled successfully",
            "data": {
                "id": assessment.id,
                "status": "CANCELLED",
                "Status": "CANCELLED",
                "assessment_status": "CANCELLED",
            },
        }

    # Lifecycle State Guard: Disallow resubmitting assessments that are already closed or evaluating
    current_status = (
        assessment.status.value
        if hasattr(assessment.status, "value")
        else str(assessment.status or "")
    ).upper()
    if current_status in ("COMPLETED", "CANCELLED", "EVALUATING"):
        raise HTTPException(
            status_code=409,
            detail=f"Assessment is already {current_status}. Cannot resubmit or retake an assessment that is closed or currently evaluating.",
        )

    payload = payload or CandidateSubmitAssessmentRequest()

    # Sentry contextual tagging
    try:
        sentry_sdk.set_tag("endpoint", "candidate_submit_assessment")
        sentry_sdk.set_tag("candidate_id", str(resolved_cand_id))
        sentry_sdk.set_tag("assessment_id", str(assessment.id))
    except Exception:
        pass

    total_chunks = payload.total_chunks_uploaded
    if not total_chunks:
        existing_data = crud.get_assessment_data_by_assessment_id(db, assessment.id)
        if existing_data and existing_data.video_telemetry:
            total_chunks = existing_data.video_telemetry.get("total_expected_chunks")

    # Resolve candidate LLM API key and provider
    candidate_key: Optional[str] = None
    candidate_provider: Optional[str] = None
    try:
        candidate_llm_cfg = crud.get_candidate_llm_config(db, resolved_cand_id)
        if candidate_llm_cfg and candidate_llm_cfg.get("is_configured"):
            candidate_key = candidate_llm_cfg.get("api_key")
            candidate_provider = candidate_llm_cfg.get("provider")
    except Exception as key_err:
        logger.warning("Could not retrieve candidate LLM config: %s", key_err)

    if not candidate_key and request:
        candidate_key = request.headers.get("x-openai-key")
    if not candidate_key and hasattr(payload, "openai_api_key"):
        candidate_key = getattr(payload, "openai_api_key", None)

    audio_kwargs: Dict[str, Any] = {}
    if candidate_key:
        from fapi.ai_prep.clients.llm_client import OPENROUTER_FREE_STT_MODEL

        norm_prov = (candidate_provider or "").strip().lower()
        is_openrouter_key = norm_prov in ("openrouter", "openrouter (free)") or str(candidate_key).strip().startswith("sk-or-")
        if is_openrouter_key:
            audio_kwargs["provider_name"] = "openrouter"
            audio_kwargs["openrouter_api_key"] = candidate_key
            audio_kwargs["model_size"] = OPENROUTER_FREE_STT_MODEL
        else:
            audio_kwargs["provider_name"] = "openai"
            audio_kwargs["openai_api_key"] = candidate_key
    elif os.getenv("AI_PREP_AUDIO_PROVIDER"):
        audio_kwargs["provider_name"] = os.getenv("AI_PREP_AUDIO_PROVIDER")

    # ── Live Streaming Submission Branch (Single PUT Connection) ───────────────────
    if is_streaming_submission:
        assessment_id_int = int(assessment.id)
        assessment_consent = dict(assessment.consent or {})
        assessment_media_type = str(assessment.media_type or "VIDEO")
        crud.update_assessment_status(db, assessment_id_int, "EVALUATING")
        db.commit()

        async def sse_submission_generator():
            sub_queue, _ = stream_manager.subscribe(assessment_id_int)

            # Instant initial frame at second 0
            initial_event = {
                "status": "PROCESSING",
                "progress": 5,
            }
            yield f"data: {json.dumps(initial_event)}\n\n"

            async def run_pipeline():
                try:
                    nonlocal assessment_media_type
                    existing_data = None
                    if payload.transcript:
                        direct_text = payload.transcript if isinstance(payload.transcript, str) else str(payload.transcript.get("full_text") or "")
                        spoken_content = {"full_text": direct_text, "word_count": len(direct_text.split()), "segments": []}
                        raw_audio_telemetry = {
                            "speaking_duration_seconds": 60.0,
                            "wpm": 120,
                            "filler_count": 0,
                            "silence_ratio": 0.1,
                            "total_audio_duration_seconds": 60.0,
                        }
                        target_media = "direct_transcript.webm"
                    else:
                        resolved_consent = dict(assessment_consent)
                        submitted_consent = getattr(payload, "consent", None)
                        if isinstance(submitted_consent, dict):
                            resolved_consent.update({
                                key: value for key, value in submitted_consent.items()
                                if key not in ("evaluation_source", "local_evaluation_model")
                            })
                        with SessionLocal() as worker_db:
                            multi_q_res = await _process_multi_question_audio_batch(
                                db=worker_db,
                                assessment_id=assessment_id_int,
                                resolved_cand_id=resolved_cand_id,
                                audio_kwargs=audio_kwargs,
                                consent=resolved_consent,
                            )
                            existing_data = crud.get_assessment_data_by_assessment_id(worker_db, assessment_id_int)
                        multi_q_questions: Optional[List[Dict[str, Any]]] = None
                        if multi_q_res:
                            spoken_content, raw_audio_telemetry, multi_q_questions = multi_q_res
                            target_media = await asyncio.to_thread(
                                _stitch_question_chunks,
                                candidate_id=resolved_cand_id,
                                assessment_id=assessment_id_int,
                                all_questions=multi_q_questions or [],
                            )
                            if target_media and os.path.exists(target_media):
                                if str(getattr(payload, "media_type", None) or assessment_media_type or "").upper() != "VIDEO":
                                    assessment_media_type = "AUDIO"
                                else:
                                    assessment_media_type = "VIDEO"
                        elif (
                            existing_data
                            and existing_data.transcript
                            and isinstance(existing_data.transcript, dict)
                            and existing_data.transcript.get("full_text")
                            and existing_data.questions
                        ):
                            logger.info("Reusing existing transcribed data on retry for assessment %s", assessment_id_int)
                            spoken_content = existing_data.transcript
                            raw_audio_telemetry = existing_data.audio_telemetry or {}
                            multi_q_questions = existing_data.questions
                            assembled_cand = os.path.join(STORAGE_BASE_DIR, str(resolved_cand_id), str(assessment_id_int), "assembled.webm")
                            target_media = assembled_cand if os.path.exists(assembled_cand) else "assembled.webm"
                        else:
                            # 1. Resolve media source: check for direct multipart upload first
                            if uploaded_video_path and os.path.exists(uploaded_video_path):
                                logger.info("Using directly uploaded video file for assessment %s: %s", assessment_id_int, uploaded_video_path)
                                target_media = uploaded_video_path
                                assessment_dir = os.path.dirname(target_media)
                                target_audio = os.path.join(assessment_dir, "audio.wav")
                                try:
                                    await asyncio.to_thread(
                                        VideoProcessorEngine.extract_audio,
                                        video_path=target_media,
                                        output_audio_path=target_audio,
                                    )
                                except Exception as ext_err:
                                    logger.warning("Audio extraction failed (%s), using target_media directly", ext_err)
                                    target_audio = target_media
                            elif uploaded_audio_path and os.path.exists(uploaded_audio_path):
                                logger.info("Using directly uploaded audio file for assessment %s: %s", assessment_id_int, uploaded_audio_path)
                                target_media = uploaded_audio_path
                                target_audio = uploaded_audio_path 
                            else:
                                stream_manager.publish_progress(
                                    assessment_id_int,
                                    status="PROCESSING",
                                    progress=15,
                                )
                                target_media = await asyncio.to_thread(
                                    _stitch_assessment_chunks,
                                    candidate_id=resolved_cand_id,
                                    assessment_id=assessment_id_int,
                                    total_chunks_uploaded=total_chunks,
                                )

                                 # EXTRACT AUDIO IF VIDEO
                                is_video_assessment = (assessment_media_type or "").upper() == "VIDEO"
                                if is_video_assessment and target_media.endswith((".webm", ".mp4", ".mkv")):
                                    assessment_dir = os.path.dirname(target_media)
                                    target_audio = os.path.join(assessment_dir, "audio.wav")
                                    try:
                                        await asyncio.to_thread(
                                            VideoProcessorEngine.extract_audio,
                                            video_path=target_media,
                                            output_audio_path=target_audio,
                                        )
                                    except Exception as ext_err:
                                        logger.warning("Audio extraction failed (%s), using target_media directly", ext_err)
                                        target_audio = target_media
                                else:
                                    target_audio = target_media
                            # 2. Async OpenAI Whisper Transcription
                            stream_manager.publish_progress(
                                assessment_id_int,
                                status="PROCESSING",
                                progress=25,
                            )
                            stt_provider_name = audio_kwargs.get("provider_name") or ("openai" if candidate_key else "whisper")
                            provider = get_transcription_provider(stt_provider_name)
                            try:
                                whisper_result = await asyncio.to_thread(
                                    provider.transcribe,
                                    audio_path=target_audio,
                                    **audio_kwargs,
                                )
                                transcript_text = whisper_result.get("transcript_text", "")
                                word_timestamps = whisper_result.get("word_timestamps", [])
                                total_duration = whisper_result.get("duration", 0.0)
                            except Exception as stt_err:
                                logger.error("STT Transcription failed for assessment %s: %s", assessment_id_int, stt_err)
                                transcript_text = ""
                                word_timestamps = []
                                total_duration = payload.client_duration_seconds or 0.0


                            # 3. Audio Engine
                            stream_manager.publish_progress(
                                assessment_id_int,
                                status="PROCESSING",
                                progress=35,
                            )
                            try:
                                audio_result = await asyncio.to_thread(
                                    AudioMetricsEngine.compute_telemetry_only,
                                    audio_path=target_audio,
                                    transcript_text=transcript_text,
                                    word_timestamps=word_timestamps,
                                    stt_provider_name=provider.provider_name,
                                    total_duration=total_duration,
                                )
                                spoken_content = audio_result.get("spoken_content") or {}
                                raw_audio_telemetry = audio_result.get("audio_telemetry") or {}
                            except Exception as audio_err:
                                logger.warning("Audio Engine execution error for assessment %s: %s", assessment_id_int, audio_err)
                                spoken_content = {"transcript_text": "", "full_text": "", "segments": []}
                                raw_audio_telemetry = {
                                    "speaking_duration_seconds": 0.0,
                                    "wpm": 0,
                                    "filler_count": 0,
                                    "silence_ratio": 1.0,
                                    "total_audio_duration_seconds": payload.client_duration_seconds or 0.0,
                                }

                    # 4. Format Transcript
                    full_text = (spoken_content.get("full_text") or spoken_content.get("transcript_text") or "").strip()
                    if not full_text and payload and payload.transcript_text and payload.transcript_text.strip():
                        full_text = payload.transcript_text.strip()
                        logger.info("Using client-provided transcript fallback for assessment %s (length=%d)", assessment_id_int, len(full_text))
                    words = [w for w in full_text.split() if w]
                    word_count = spoken_content.get("word_count")
                    if word_count is None or (not spoken_content.get("full_text") and not spoken_content.get("transcript_text")):
                        word_count = len(words)

                    raw_segments = spoken_content.get("segments") or []
                    segments = []
                    if raw_segments:
                        for seg in raw_segments:
                            if isinstance(seg, dict):
                                segments.append({
                                    "start": float(seg.get("start", 0.0) or 0.0),
                                    "end": float(seg.get("end", 0.0) or 0.0),
                                    "text": str(seg.get("text", "")).strip(),
                                    })
                    elif full_text:
                        segments = [{
                            "start": 0.0,
                            "end": float(payload.client_duration_seconds or 0.0),
                            "text": full_text,
                        }]

                    server_audio_duration = float(raw_audio_telemetry.get("total_audio_duration_seconds", 0.0) or 0.0)
                    client_duration = float(payload.client_duration_seconds or 0.0)
                    duration_s = max(server_audio_duration, client_duration)
                    insufficient_content = evaluate_gatekeeper_flag(
                        word_count=word_count,
                        duration_seconds=duration_s,
                    )

                    formatted_transcript = {
                        "full_text": full_text,
                        "word_count": word_count,
                        "segments": segments,
                    }
                    speaking_duration_sec = float(raw_audio_telemetry.get("speaking_duration_seconds") or raw_audio_telemetry.get("speaking_duration_sec") or 0.0)
                    if speaking_duration_sec <= 0.0 and duration_s > 0.0:
                        speaking_duration_sec = duration_s

                    silence_ratio = float(raw_audio_telemetry.get("silence_ratio") or 0.0)
                    silence_pct = float(raw_audio_telemetry["silence_percentage"]) if "silence_percentage" in raw_audio_telemetry else round(silence_ratio * 100, 1)
                    total_audio_duration_s = float(payload.client_duration_seconds or raw_audio_telemetry.get("total_audio_duration_seconds") or duration_s or 0.0)

                    wpm_val = int(raw_audio_telemetry.get("wpm") or raw_audio_telemetry.get("words_per_minute") or 0)
                    if wpm_val <= 0 and word_count > 0 and speaking_duration_sec > 0.0:
                        wpm_val = int(round((word_count / speaking_duration_sec) * 60.0))

                    filler_count_val = int(raw_audio_telemetry.get("filler_count") or raw_audio_telemetry.get("filler_word_count") or 0)
                    if filler_count_val <= 0 and full_text:
                        import re
                        fillers = ["um", "uh", "like", "you know", "actually", "basically", "sort of", "kind of", "i mean"]
                        detected_fillers = 0
                        for f in fillers:
                            matches = re.findall(r"\b" + re.escape(f) + r"\b", full_text.lower())
                            if matches:
                                if f in ["like", "actually", "basically"]:
                                    if len(matches) > 2:
                                        detected_fillers += len(matches) - 2
                                else:
                                    detected_fillers += len(matches)
                        filler_count_val = detected_fillers

                    formatted_audio_telemetry = {
                        "speaking_duration_sec": round(speaking_duration_sec, 1),
                        "speaking_duration_seconds": round(speaking_duration_sec, 1),
                        "total_audio_duration_seconds": round(total_audio_duration_s, 1),
                        "duration_seconds": round(duration_s, 1),
                        "words_per_minute": wpm_val,
                        "filler_word_count": filler_count_val,
                        "silence_percentage": silence_pct,
                        "silence_ratio": float(raw_audio_telemetry.get("silence_ratio") or 0.0),
                        "avg_volume_db": float(raw_audio_telemetry.get("avg_volume_db") or -20.0),
                        "mean_pitch_hz": float(raw_audio_telemetry.get("mean_pitch_hz") or 150.0),
                        "background_noise_level": str(raw_audio_telemetry.get("background_noise_level") or "LOW"),
                        "clipping_detected": bool(raw_audio_telemetry.get("clipping_detected") or False),
                    }
                    formatted_video_telemetry = dict(payload.video_telemetry or {})
                    formatted_video_telemetry["duration_seconds"] = round(duration_s, 1)
                    if str(assessment_media_type or "").upper() == "VIDEO":
                        formatted_video_telemetry["is_video_mode"] = True

                    # 5. Save assessment data to DB with worker SessionLocal
                    plan = resolve_storage_plan(
                        consent=assessment_consent,
                        media_type=assessment_media_type,
                        formatted_transcript=formatted_transcript,
                        formatted_audio_telemetry=formatted_audio_telemetry,
                        formatted_video_telemetry=formatted_video_telemetry,
                    )
                    with SessionLocal() as worker_db:
                        existing_data = crud.get_assessment_data_by_assessment_id(worker_db, assessment_id_int)
                        existing_questions = (multi_q_questions if (multi_q_res and multi_q_questions) else (existing_data.questions if (existing_data and existing_data.questions) else []))
                        
                        # Prune questions to only those the candidate actually attempted/completed
                        if payload and payload.attempted_question_ids:
                            attempted_id_set = {
                                int(qid) if str(qid).isdigit() else qid
                                for qid in payload.attempted_question_ids
                            }
                            attempted_id_set.update({str(qid) for qid in payload.attempted_question_ids})
                            persisted_questions = [
                                q for q in existing_questions
                                if q.get("id") in attempted_id_set or q.get("question_id") in attempted_id_set
                            ] or existing_questions
                        else:
                            persisted_questions = existing_questions

                        if (not plan["save_transcript"] or not plan["save_recording"]) and persisted_questions:
                            persisted_questions = copy.deepcopy(persisted_questions)
                            for q in persisted_questions:
                                if isinstance(q, dict):
                                    if not plan["save_transcript"]:
                                        q["transcript"] = ""
                                    if not plan["save_recording"]:
                                        q["audio_telemetry"] = {}

                        crud.save_assessment_data(
                            db=worker_db,
                            assessment_id=assessment_id_int,
                            questions=persisted_questions,
                            transcript=plan["transcript_to_persist"],
                            audio_telemetry=plan["audio_telemetry_to_persist"],
                            video_telemetry=plan["video_telemetry_to_persist"],
                        )

                        if plan["save_recording"] and os.path.exists(target_media):
                            _track_background_task(
                                asyncio.create_task(
                                    _process_youtube_upload_and_cleanup(
                                        assessment_id=assessment_id_int,
                                        media_path=target_media,
                                        media_type=assessment_media_type,
                                        candidate_id=resolved_cand_id,
                                    )
                                )
                            )
                        # Purge temporary per-question media chunks from disk only if assembled media was successfully generated
                        q_storage_dir = os.path.join(STORAGE_BASE_DIR, str(resolved_cand_id), str(assessment_id_int), "questions")
                        if os.path.exists(q_storage_dir) and target_media and os.path.exists(target_media) and os.path.getsize(target_media) > 0:
                            shutil.rmtree(q_storage_dir, ignore_errors=True)

                        if insufficient_content:
                            crud.update_assessment_status(worker_db, assessment_id_int, "COMPLETED")
                            ass_rec = crud.get_assessment_by_id_or_uuid(worker_db, assessment_id_int)
                            if ass_rec:
                                ass_rec.completed_at = datetime.utcnow()
                            worker_db.commit()

                    # Database session closed — connection returned to pool before long-running evaluation
                    if insufficient_content:
                        stream_manager.publish_progress(
                            assessment_id_int,
                            status="COMPLETED",
                            progress=100,
                        )
                    else:
                        stream_manager.publish_progress(
                            assessment_id_int,
                            status="EVALUATING",
                            progress=50,
                        )
                        await assessment_orchestrator.run_full_evaluation(
                            assessment_id=assessment_id_int,
                            in_memory_transcript_text=full_text,
                            in_memory_audio_telemetry=plan["audio_telemetry_to_persist"],
                            in_memory_video_telemetry=plan["video_telemetry_to_persist"] if plan["video_analytics"] else {},
                            openai_api_key=candidate_key,
                        )
                except Exception as exc:
                    logger.exception("Streaming submission pipeline failed for assessment %s: %s", assessment_id_int, exc)
                    try:
                        with SessionLocal() as worker_db:
                            crud.update_assessment_status(worker_db, assessment_id_int, "FAILED")
                    except Exception:
                        pass
                    stream_manager.publish_progress(
                        assessment_id_int,
                        status="FAILED",
                        progress=0,
                        error="Assessment evaluation could not be completed.",
                    )

            pipeline_task = _track_background_task(asyncio.create_task(run_pipeline()))

            try:
                while True:
                    if request and await request.is_disconnected():
                        logger.info("Client disconnected from streaming submission %s", assessment_id_int)
                        break

                    try:
                        event = await asyncio.wait_for(sub_queue.get(), timeout=5.0)
                        yield f"data: {json.dumps(event)}\n\n"
                        if event.get("status") in ("COMPLETED", "FAILED", "CANCELLED"):
                            break
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                stream_manager.unsubscribe(assessment_id_int, sub_queue)

        return StreamingResponse(
            sse_submission_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    if payload.transcript:
        direct_text = payload.transcript if isinstance(payload.transcript, str) else str(payload.transcript.get("full_text") or "")
        spoken_content = {"full_text": direct_text, "word_count": len(direct_text.split()), "segments": []}
        raw_audio_telemetry = {
            "speaking_duration_seconds": 60.0,
            "wpm": 120,
            "filler_count": 0,
            "silence_ratio": 0.1,
            "total_audio_duration_seconds": 60.0,
        }
        target_media = "direct_transcript.webm"

    else:
        submitted_consent = getattr(payload, "consent", None)
        resolved_consent = dict(assessment.consent or {})
        if isinstance(submitted_consent, dict):
            resolved_consent.update({
                key: value for key, value in submitted_consent.items()
                if key not in ("evaluation_source", "local_evaluation_model")
            })
            assessment.consent = resolved_consent
        multi_q_res = await _process_multi_question_audio_batch(
            db=db,
            assessment_id=assessment.id,
            resolved_cand_id=resolved_cand_id,
            audio_kwargs=audio_kwargs,
            consent=resolved_consent,
        )
        multi_q_questions: Optional[List[Dict[str, Any]]] = None
        if multi_q_res:
            spoken_content, raw_audio_telemetry, multi_q_questions = multi_q_res
            target_media = _stitch_question_chunks(
                candidate_id=resolved_cand_id,
                assessment_id=assessment.id,
                all_questions=multi_q_questions or [],
            )
            if target_media and os.path.exists(target_media):
                if str(getattr(payload, "media_type", None) or getattr(assessment, "media_type", None) or "").upper() != "VIDEO":
                    assessment.media_type = "AUDIO"
                else:
                    assessment.media_type = "VIDEO"
        else:
            # 1. Resolve media source: check for direct multipart audio upload first
            if uploaded_audio_path and os.path.exists(uploaded_audio_path):
                logger.info("Using directly uploaded audio file for assessment %s: %s", assessment.id, uploaded_audio_path)
                target_media = uploaded_audio_path
                target_audio = uploaded_audio_path
            else:
                target_media = _stitch_assessment_chunks(
                    candidate_id=resolved_cand_id,
                    assessment_id=assessment.id,
                    total_chunks_uploaded=total_chunks,
                )

                # EXTRACT AUDIO IF VIDEO
                is_video_assessment = str(getattr(assessment, "media_type", None) or "VIDEO").upper() == "VIDEO"
                if is_video_assessment and target_media.endswith((".webm", ".mp4", ".mkv")):
                    assessment_dir = os.path.dirname(target_media)
                    target_audio = os.path.join(assessment_dir, "audio.wav")
                    try:
                        await asyncio.to_thread(
                            VideoProcessorEngine.extract_audio,
                            video_path=target_media,
                            output_audio_path=target_audio,
                        )
                    except Exception as ext_err:
                        logger.warning("Audio extraction failed (%s), using target_media directly", ext_err)
                        target_audio = target_media
                else:
                    target_audio = target_media

            # 2. Async OpenAI Whisper Transcription
            stream_manager.publish_progress(
                assessment_id_int,
                status="PROCESSING",
                progress=25,
            )
            stt_provider_name = audio_kwargs.get("provider_name") or ("openai" if candidate_key else "whisper")
            provider = get_transcription_provider(stt_provider_name)
            try:
                whisper_result = await asyncio.to_thread(
                    provider.transcribe,
                    audio_path=target_audio,
                    **audio_kwargs,
                )
                transcript_text = whisper_result.get("transcript_text", "")
                word_timestamps = whisper_result.get("word_timestamps", [])
                total_duration = whisper_result.get("duration", 0.0)
            except Exception as stt_err:
                logger.error("STT Transcription failed for assessment %s: %s", assessment.id, stt_err)
                transcript_text = ""
                word_timestamps = []
                total_duration = payload.client_duration_seconds or 0.0

            # 3. Run Audio Engine (WHISPER_AUDIO)
            stream_manager.publish_progress(
                assessment_id_int,
                status="PROCESSING",
                progress=35,
            )
            try:
                audio_result = await asyncio.to_thread(
                    AudioMetricsEngine.compute_telemetry_only,
                    audio_path=target_audio,
                    transcript_text=transcript_text,
                    word_timestamps=word_timestamps,
                    stt_provider_name=provider.provider_name,
                    total_duration=total_duration,
                )
                spoken_content = audio_result.get("spoken_content") or {}
                raw_audio_telemetry = audio_result.get("audio_telemetry") or {}
            except Exception as audio_err:
                logger.warning("Audio Engine execution error for assessment %s: %s", assessment.id, audio_err)
                spoken_content = {"transcript_text": "", "full_text": "", "segments": []}
                raw_audio_telemetry = {
                    "speaking_duration_seconds": 0.0,
                    "wpm": 0,
                    "filler_count": 0,
                    "silence_ratio": 1.0,
                    "total_audio_duration_seconds": payload.client_duration_seconds or 0.0,
                }

    # 4. Format Transcript
    full_text = (spoken_content.get("full_text") or spoken_content.get("transcript_text") or "").strip()
    if not full_text and payload and payload.transcript_text and payload.transcript_text.strip():
        full_text = payload.transcript_text.strip()
        logger.info("Using client-provided transcript fallback for assessment %s (length=%d)", assessment.id, len(full_text))
    words = [w for w in full_text.split() if w]
    word_count = spoken_content.get("word_count")
    if word_count is None or (not spoken_content.get("full_text") and not spoken_content.get("transcript_text")):
        word_count = len(words)

    raw_segments = spoken_content.get("segments") or []
    segments = []
    if raw_segments:
        for seg in raw_segments:
            if isinstance(seg, dict):
                segments.append({
                    "start": float(seg.get("start", 0.0) or 0.0),
                    "end": float(seg.get("end", 0.0) or 0.0),
                    "text": str(seg.get("text", "")).strip(),
                })
    elif full_text:
        duration_val = float(payload.client_duration_seconds or raw_audio_telemetry.get("total_audio_duration_seconds") or 0.0)
        segments = [{"start": 0.0, "end": round(duration_val, 1), "text": full_text}]

    formatted_transcript = {
        "full_text": full_text,
        "word_count": word_count,
        "segments": segments,
    }

    # 5. Format Audio Telemetry
    speaking_duration_sec = float(
        raw_audio_telemetry.get("speaking_duration_seconds")
        or raw_audio_telemetry.get("speaking_duration_sec")
        or 0.0
    )
    wpm = int(
        raw_audio_telemetry.get("wpm")
        or raw_audio_telemetry.get("words_per_minute")
        or 0
    )
    filler_count = int(
        raw_audio_telemetry.get("filler_count")
        or raw_audio_telemetry.get("filler_word_count")
        or 0
    )
    filler_breakdown = raw_audio_telemetry.get("filler_breakdown")
    filler_words = list(filler_breakdown.keys()) if isinstance(filler_breakdown, dict) else list(raw_audio_telemetry.get("filler_words", []))

    if filler_count <= 0 and full_text:
        import re
        filler_patterns = {
            "um": r"\bum+\b",
            "uh": r"\buh+\b",
            "er": r"\ber+\b",
            "ah": r"\bah+\b",
            "like": r"\blike\b",
            "you know": r"\byou know\b",
            "actually": r"\bactually\b",
            "basically": r"\bbasically\b",
            "sort of": r"\bsort of\b",
            "kind of": r"\bkind of\b",
            "i mean": r"\bi mean\b",
            "right": r"\bright\b",
        }
        detected_fillers = 0
        detected_breakdown = {}
        for f, pattern in filler_patterns.items():
            matches = re.findall(pattern, full_text.lower())
            if matches:
                count = len(matches)
                if f in ["like", "actually", "basically", "right"]:
                    if count > 1:
                        excess = count - 1
                        detected_fillers += excess
                        detected_breakdown[f] = excess
                else:
                    detected_fillers += count
                    detected_breakdown[f] = count
        if detected_fillers > 0:
            filler_count = detected_fillers
            if not filler_words:
                filler_words = list(detected_breakdown.keys())
            if not filler_breakdown:
                filler_breakdown = detected_breakdown

    silence_ratio = float(raw_audio_telemetry.get("silence_ratio") or 0.0)
    silence_pct = (
        float(raw_audio_telemetry["silence_percentage"])
        if "silence_percentage" in raw_audio_telemetry
        else round(silence_ratio * 100, 1)
    )

    total_audio_duration = float(
        payload.client_duration_seconds
        or raw_audio_telemetry.get("total_audio_duration_seconds")
        or 0.0
    )

    # 6. Evaluate Gatekeeper Flag
    server_audio_duration = float(raw_audio_telemetry.get("total_audio_duration_seconds", 0.0) or 0.0)
    client_duration = float(payload.client_duration_seconds or 0.0)
    interview_duration = max(server_audio_duration, client_duration)

    formatted_audio_telemetry = {
        "speaking_duration_sec": round(speaking_duration_sec, 1),
        "total_audio_duration_seconds": round(total_audio_duration, 1),
        "duration_seconds": round(interview_duration, 1),
        "words_per_minute": wpm,
        "filler_word_count": filler_count,
        "filler_rate_per_min": float(raw_audio_telemetry.get("filler_rate_per_min") or 0.0),
        "pause_count": int(raw_audio_telemetry.get("pause_count") or 0),
        "silence_percentage": silence_pct,
        "silence_ratio": float(raw_audio_telemetry.get("silence_ratio") or 0.0),
        "avg_volume_db": float(raw_audio_telemetry.get("avg_volume_db") or -20.0),
        "mean_pitch_hz": float(raw_audio_telemetry.get("mean_pitch_hz") or 150.0),
        "background_noise_level": str(raw_audio_telemetry.get("background_noise_level") or "LOW"),
        "clipping_detected": bool(raw_audio_telemetry.get("clipping_detected") or False),
    }
    if filler_words:
        formatted_audio_telemetry["filler_words"] = filler_words
    if "clarity" in raw_audio_telemetry:
        formatted_audio_telemetry["clarity"] = raw_audio_telemetry["clarity"]

    # 5. Format Video Telemetry
    formatted_video_telemetry = dict(payload.video_telemetry or {})
    formatted_video_telemetry["duration_seconds"] = round(interview_duration, 1)
    if (str(getattr(assessment, "media_type", None) or "VIDEO")).upper() == "VIDEO":
        formatted_video_telemetry["is_video_mode"] = True

    insufficient_content = evaluate_gatekeeper_flag(
        word_count=word_count,
        duration_seconds=interview_duration,
    )

    # 7. Resolve Candidate Consents & Persist Assessment Data in DB
    plan = resolve_storage_plan(
        consent=assessment.consent,
        media_type=assessment.media_type,
        formatted_transcript=formatted_transcript,
        formatted_audio_telemetry=formatted_audio_telemetry,
        formatted_video_telemetry=formatted_video_telemetry,
    )
    save_recording = plan["save_recording"]
    save_transcript = plan["save_transcript"]
    video_analytics = plan["video_analytics"]

    existing_data = crud.get_assessment_data_by_assessment_id(db, assessment.id)
    existing_questions = (multi_q_questions if (multi_q_res and multi_q_questions) else (existing_data.questions if (existing_data and existing_data.questions) else []))

    # Redact question transcripts and telemetry from DB if candidate opted out of consents
    persisted_questions = existing_questions
    if (not save_transcript or not save_recording) and existing_questions:
        persisted_questions = copy.deepcopy(existing_questions)
        for q in persisted_questions:
            if isinstance(q, dict):
                if not save_transcript:
                    q["transcript"] = ""
                if not save_recording:
                    q["audio_telemetry"] = {}


    crud.save_assessment_data(
        db=db,
        assessment_id=assessment.id,
        questions=persisted_questions,
        transcript=plan["transcript_to_persist"],
        audio_telemetry=plan["audio_telemetry_to_persist"],
        video_telemetry=plan["video_telemetry_to_persist"],
    )

    # 8. Handle Media Storage & YouTube Upload (Decoupled from Gatekeeper)
    unconsented_media_to_delete: Optional[str] = None
    if save_recording:
        if background_tasks and os.path.exists(target_media):
            background_tasks.add_task(
                _process_youtube_upload_and_cleanup,
                assessment_id=assessment.id,
                media_path=target_media,
                media_type=assessment.media_type or "VIDEO",
                candidate_id=resolved_cand_id,
            )
    else:
        # Candidate opted out of recording: clear youtube_url and schedule media for safe post-eval cleanup
        assessment.youtube_url = None
        unconsented_media_to_delete = target_media
    
    # Clean up per-question temporary files from server disk (both consented and unconsented)
    q_storage_dir = os.path.join(STORAGE_BASE_DIR, str(resolved_cand_id), str(assessment.id), "questions")
    if os.path.exists(q_storage_dir):
        shutil.rmtree(q_storage_dir, ignore_errors=True)

    try:
        # 9. Handle Case 1 vs Case 2
        if insufficient_content:
            # Case A: Flag is ON
            crud.update_assessment_status(db, assessment.id, "COMPLETED")
            assessment.completed_at = datetime.utcnow()
            db.commit()
            db.refresh(assessment)
            # LLM evaluation engine is completely skipped!
            assessment_eval_dict = build_assessment_eval_dict(insufficient_content=True)
            stream_manager.publish_progress(
                assessment.id,
                status="COMPLETED",
                step="Report Generated",
                progress=100,
            )
        else:
            # Case B: Flag is OFF
            # Mark assessment as EVALUATING
            crud.update_assessment_status(db, assessment.id, "EVALUATING")
            db.commit()
            stream_manager.publish_progress(
                assessment.id,
                status="EVALUATING",
                step="Evaluation Queued",
                progress=25,
            )

            if background_tasks is not None:
                # Offload evaluation to FastAPI BackgroundTasks to respond immediately (< 300ms)
                # and prevent Cloud Run 503 proxy timeouts.
                background_tasks.add_task(
                    _background_evaluation_pipeline,
                    assessment_id=assessment.id,
                    in_memory_transcript_text=full_text,
                    in_memory_audio_telemetry=formatted_audio_telemetry,
                    in_memory_video_telemetry=formatted_video_telemetry if video_analytics else {},
                    unconsented_media_to_delete=unconsented_media_to_delete,
                    openai_api_key=candidate_key,
                )
                # Transfer cleanup responsibility to the background task
                unconsented_media_to_delete = None
                assessment_eval_dict = build_assessment_eval_dict(insufficient_content=False)
            else:
                # Synchronous fallback (e.g. direct programmatic invocations without background_tasks)
                try:
                    eval_result = await assessment_orchestrator.run_full_evaluation(
                        db=db,
                        assessment_id=assessment.id,
                        in_memory_transcript_text=full_text,
                        in_memory_audio_telemetry=formatted_audio_telemetry,
                        in_memory_video_telemetry=formatted_video_telemetry if video_analytics else {},
                        openai_api_key=candidate_key,
                    )
                    llm_report = eval_result.get("report") or {}
                    crud.update_assessment_status(db, assessment.id, "COMPLETED")
                    assessment.completed_at = datetime.utcnow()
                    db.commit()
                    db.refresh(assessment)
                except Exception as eval_err:
                    logger.exception("LLM Evaluation failed for assessment %s: %s", assessment.id, eval_err)
                    try:
                        db.rollback()
                        crud.update_assessment_status(db, assessment.id, "FAILED")
                        db.commit()
                    except Exception as rollback_err:
                        logger.error("Failed to mark assessment %s as FAILED: %s", assessment.id, rollback_err)
                    raise HTTPException(
                        status_code=502,
                        detail="Evaluation service temporarily unavailable",
                    ) from eval_err

                assessment_eval_dict = build_assessment_eval_dict(
                    transcript_eval=llm_report.get("transcript_evaluation"),
                    audio_eval=llm_report.get("audio_evaluation"),
                    video_eval=llm_report.get("video_evaluation"),
                    insufficient_content=False,
                )
    finally:
        # Failure-safe cleanup: purge unconsented media once evaluation workflow concludes
        if unconsented_media_to_delete and os.path.exists(unconsented_media_to_delete):
            try:
                os.remove(unconsented_media_to_delete)
                logger.info("Successfully purged unconsented media file: %s", unconsented_media_to_delete)
            except Exception as cleanup_err:
                logger.warning("Could not delete unconsented media file %s: %s", unconsented_media_to_delete, cleanup_err)

    assessment_eval_obj = AssessmentEvalData(**assessment_eval_dict)

    # Check if a recorded media file exists in storage for direct playback
    has_recording = False
    recording_url = None
    if assessment.candidate_id and assessment.id:
        adir = os.path.join(STORAGE_BASE_DIR, str(assessment.candidate_id), str(assessment.id))
        if os.path.exists(adir):
            for fname in os.listdir(adir):
                fpath = os.path.join(adir, fname)
                if os.path.isfile(fpath) and os.path.getsize(fpath) > 0 and any(fname.endswith(ext) for ext in (".webm", ".mp4", ".wav", ".mp3", ".ogg")):
                    has_recording = True
                    media_type_path = "audio" if "AUDIO" in str(assessment.media_type or "").upper() else "video"
                    recording_url = f"/api/aiprep/assessments/{assessment.id}/{media_type_path}"
                    break

    return CandidateAssessmentUnifiedResponse(
        id=assessment.id,
        assessment_uuid=str(assessment.assessment_uuid) if assessment.assessment_uuid else None,
        candidate_id=assessment.candidate_id,
        assessment_type=assessment.assessment_type,
        media_type=assessment.media_type,
        status=assessment.status,
        started_at=assessment.started_at,
        completed_at=assessment.completed_at,
        youtube_url=assessment.youtube_url,
        consent=assessment.consent,
        job_description=assessment.job_description,
        has_recording=has_recording,
        recording_url=recording_url,
        data=CandidateAssessmentUnifiedData(
            transcript=plan["transcript_to_persist"],
            audio_telemetry=plan["audio_telemetry_to_persist"],
            video_telemetry=plan["video_telemetry_to_persist"],
            assessment_eval=assessment_eval_obj,
        ),
    )




async def _run_evaluation_background(assessment_id: int, candidate_id: int) -> None:
    """Background task to run full LLM evaluation pipeline and persist report."""
    try:
        with SessionLocal() as db:
            assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
            if not assessment:
                logger.error("[LLMOrchestrator Worker] Assessment %s not found", str(assessment_id))
                return

            internal_id = assessment.id
            if assessment.status == "COMPLETED":
                logger.info("[LLMOrchestrator Worker] Assessment %s already COMPLETED. Skipping duplicate evaluation.", str(assessment_id))
                return

            data_rec = crud.get_assessment_data_by_assessment_id(db, internal_id)
            transcript_data = (data_rec.transcript if data_rec else {}) or {}
            transcript_text = ""
            if isinstance(transcript_data, dict):
                transcript_text = (
                    transcript_data.get("full_text")
                    or transcript_data.get("transcript_text")
                    or transcript_data.get("text")
                    or transcript_data.get("transcript")
                    or ""
                )
                if not transcript_text and "segments" in transcript_data:
                    segments = transcript_data.get("segments") or []
                    if isinstance(segments, list):
                        seg_texts = [
                            str(seg.get("text") or "") if isinstance(seg, dict) else str(seg or "")
                            for seg in segments
                        ]
                        transcript_text = " ".join(t.strip() for t in seg_texts if t.strip())
            elif isinstance(transcript_data, str):
                transcript_text = transcript_data

            audio_telemetry = (data_rec.audio_telemetry if data_rec else {}) or {}
            video_telemetry = (data_rec.video_telemetry if data_rec else {}) or {}
            media_type_str = (
                assessment.media_type.value
                if hasattr(assessment.media_type, "value")
                else str(assessment.media_type or "VIDEO")
            ).upper()
            if "is_video_mode" not in video_telemetry:
                video_telemetry["is_video_mode"] = (media_type_str == "VIDEO")
            raw_questions = (data_rec.questions if data_rec else []) or []
            resume_json = crud.get_candidate_resume_json(db, candidate_id)

            from fapi.ai_prep.clients.llm_client import enforce_llm_config

            llm_config = enforce_llm_config(crud.get_candidate_llm_config(db, candidate_id))
            llm_config = crud.get_candidate_llm_config(db, candidate_id)
            consent = assessment.consent or {}
            if consent.get("evaluation_source") == "browser_ollama_unverified":
                llm_config = {"is_configured": True, "provider": "OllamaBrowser",
                              "model": consent.get("local_evaluation_model")}
            elif llm_config and llm_config.get("provider") == "OllamaBrowser":
                raise ValueError("Assessment was not created as a local development assessment.")
            if not llm_config or not isinstance(llm_config, dict) or not llm_config.get("is_configured"):
                logger.error(
                    "[LLMOrchestrator Worker] Candidate %d has no valid LLM API key configured.",
                    candidate_id,
                )
                crud.update_assessment_status(db, internal_id, "FAILED")
                return

            assessment_type_str = (
                assessment.assessment_type.value
                if hasattr(assessment.assessment_type, "value")
                else str(assessment.assessment_type)
            )

            # Enrich questions with ground_truth from the question bank for ALL assessment types.
            # Previously this was limited to HIRING_MANAGER only, which stripped ground truth
            # context from RECRUITER, TECHNICAL, and INTRO evaluations, causing empty LLM prompts.
            questions = assessment_orchestrator.enrich_questions_with_ground_truth(db, raw_questions)

            eval_result = await llm_orchestrator.run_evaluation(
                candidate_id=candidate_id,
                assessment_type=assessment_type_str,
                transcript_text=transcript_text,
                audio_telemetry=audio_telemetry,
                video_telemetry=video_telemetry,
                resume_json=resume_json,
                questions=questions,
                job_description=assessment.job_description,
                llm_config=llm_config,
            )

            crud.save_assessment_report(db, internal_id, eval_result)
            crud.update_assessment_status(db, internal_id, "COMPLETED")
            logger.info(
                "[LLMOrchestrator Worker] Assessment %d successfully evaluated and report saved.",
                internal_id,
            )
    except Exception as exc:
        logger.exception(
            "[LLMOrchestrator Worker] Assessment %s evaluation failed: %s",
            str(assessment_id),
            exc,
        )
        try:
            with SessionLocal() as err_db:
                crud.update_assessment_status(err_db, assessment_id, "FAILED")
        except Exception as status_err:
            logger.warning(
                "[LLMOrchestrator Worker] Failed to update assessment %s status to FAILED: %s",
                str(assessment_id),
                status_err,
            )




def candidate_update_media_url_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    payload: UpdateMediaURLRequest,
) -> UpdateMediaURLResponse:
    """Updates YouTube/video playback URL on assessment in DB via crud."""
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")

    _resolve_candidate_id(db, current_user, assessment.candidate_id)
    crud.update_assessment_media_url(db, assessment.id, payload.youtube_url)
    return UpdateMediaURLResponse(id=assessment.id, assessment_uuid=assessment.assessment_uuid, youtube_url=payload.youtube_url)




# ---------------------------------------------------------------------------
# 2. Employee & Admin Business Logic Functions
# ---------------------------------------------------------------------------

def employee_check_candidate_llm_keys_logic(db: Session, candidate_id: int) -> LLMKeyStatusResponse:
    """Employee inspects LLM key validity for any candidate dynamically from DB."""
    result = _check_candidate_llm_db(db, candidate_id)
    return LLMKeyStatusResponse(**result)


def employee_check_candidate_resume_logic(db: Session, candidate_id: int) -> ResumeStatusResponse:
    """Employee inspects resume setup for any candidate dynamically from DB."""
    result = _check_candidate_resume_db(db, candidate_id)
    return ResumeStatusResponse(**result)


def employee_check_candidate_pre_check_logic(db: Session, candidate_id: int) -> PreAssessmentCheckResponse:
    """Employee checks combined eligibility dynamically from DB."""
    cand = db.query(CandidateORM).execution_options(include_guests=True).filter(CandidateORM.id == candidate_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail=f"Candidate with ID {candidate_id} not found.")
    llm_check = _check_candidate_llm_db(db, candidate_id)
    resume_check = _check_candidate_resume_db(db, candidate_id)
    has_active_llm = bool(llm_check.get("is_configured"))
    has_resume = bool(resume_check.get("has_resume") or resume_check.get("has_parsed_json"))
    eligible = bool(has_active_llm and has_resume)
    return PreAssessmentCheckResponse(
        eligible=eligible,
        allowed_to_proceed=eligible,
        candidate_id=candidate_id,
        llm_check=LLMKeyStatusResponse(**llm_check),
        resume_check=ResumeStatusResponse(**resume_check),
        message="Candidate is eligible to start assessment" if eligible else "Prerequisites missing: setup required",
        action_required=None if eligible else ("both" if not has_active_llm and not has_resume else ("my-llm-setup" if not has_active_llm else "my-resume")),
    )


@cache_result(ttl=60, prefix="aiprep")
def employee_list_assessments_table_logic(
    db: Session,
    candidate_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    user_type: Optional[str] = "candidate",
    limit: int = 50,
    offset: int = 0,
) -> AssessmentListResponse:
    """Employee/Admin Grid: lists all candidate assessments from DB with filtering."""
    query = (
        db.query(AiPrepAssessmentORM)
        .join(CandidateORM, CandidateORM.id == AiPrepAssessmentORM.candidate_id)
        .execution_options(include_guests=True)
    )
    normalized_user_type = (user_type or "candidate").strip().lower()
    if normalized_user_type == "guest":
        query = query.filter(CandidateORM.is_guest == True)
    elif normalized_user_type == "candidate":
        query = query.filter(CandidateORM.is_guest == False)
    if candidate_id:
        query = query.filter(AiPrepAssessmentORM.candidate_id == candidate_id)
    if status_filter:
        query = query.filter(AiPrepAssessmentORM.status == status_filter)

    total = query.count()
    items = query.order_by(desc(AiPrepAssessmentORM.created_at)).offset(offset).limit(limit).all()

    candidate_ids = {a.candidate_id for a in items if a.candidate_id is not None}
    cand_map = {}
    if candidate_ids:
        candidates = (
            db.query(CandidateORM)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id.in_(candidate_ids))
            .all()
        )
        cand_map = {c.id: c for c in candidates}

    result_items = []
    for a in items:
        cand = cand_map.get(a.candidate_id)
        candidate_name = cand.full_name if (cand and cand.full_name) else None
        candidate_email = cand.email if (cand and cand.email) else None
        is_guest = bool(cand.is_guest) if cand else None
        score = a.report_record.overall_score if a.report_record else None

        result_items.append(
            AssessmentListItem(
                id=a.id,
                assessment_uuid=a.assessment_uuid,
                candidate_id=a.candidate_id,
                candidate_name=candidate_name,
                candidate_email=candidate_email,
                is_guest=is_guest,
                score=score,
                assessment_type=a.assessment_type,
                media_type=a.media_type,
                status=a.status,
                job_description=a.job_description,
                youtube_url=a.youtube_url,
                started_at=a.started_at,
                completed_at=a.completed_at,
                created_at=a.created_at,
            )
        )

    return AssessmentListResponse(
        items=result_items,
        total=total,
    )


def employee_list_candidate_assessments_logic(db: Session, candidate_id: int) -> AssessmentListResponse:
    """Employee view of assessment history for any specific candidate ID."""
    cand = db.query(CandidateORM).execution_options(include_guests=True).filter(CandidateORM.id == candidate_id).first() if candidate_id else None
    candidate_name = cand.full_name if (cand and cand.full_name) else None
    candidate_email = cand.email if (cand and cand.email) else None

    query = db.query(AiPrepAssessmentORM).filter(AiPrepAssessmentORM.candidate_id == candidate_id)
    total = query.count()
    items = query.order_by(desc(AiPrepAssessmentORM.created_at)).all()

    return AssessmentListResponse(
        items=[
            AssessmentListItem(
                id=a.id,
                assessment_uuid=a.assessment_uuid,
                candidate_id=a.candidate_id,
                candidate_name=candidate_name,
                candidate_email=candidate_email,
                score=a.report_record.overall_score if a.report_record else None,
                assessment_type=a.assessment_type,
                media_type=a.media_type,
                status=a.status,
                job_description=a.job_description,
                youtube_url=a.youtube_url,
                consent=a.consent,
                started_at=a.started_at,
                completed_at=a.completed_at,
                created_at=a.created_at,
            )
            for a in items
        ],
        total=total,
    )



# ---------------------------------------------------------------------------
# 3. Media Pipeline, Chunks & Streaming Logic
# ---------------------------------------------------------------------------

async def upload_candidate_assessment_chunk_logic(
    db: Session,
    current_user: AuthUserORM,
    candidate_id: Union[int, str],
    assessment_id: Union[int, str],
    chunk_index: int,
    file_content: Union[UploadFile, bytes],
    assessment_uuid: Optional[str] = None,
    is_final: bool = False,
    question_id: Optional[int] = None,
) -> MediaChunkUploadResponse:
    """
    Handles chunk upload for an ongoing candidate assessment.
    Validates chunk size limits, streams chunk bytes directly to candidate/assessment chunk directory,
    and returns exact response specification.
    """
    if file_content is None:
        raise HTTPException(status_code=400, detail="Missing media chunk upload file")

    if chunk_index < 0:
        raise HTTPException(status_code=400, detail="chunk_index must be >= 0")

    # 1. Resolve Assessment
    assessment = None
    if assessment_id is not None:
        assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment and assessment_uuid:
        assessment = crud.get_assessment_by_uuid(db, assessment_uuid)

    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")

    # If both assessment_uuid and assessment were found, ensure UUIDs match if provided
    if assessment_uuid and assessment.assessment_uuid and assessment.assessment_uuid.lower() != str(assessment_uuid).strip().lower():
        raise HTTPException(status_code=400, detail="assessment_uuid does not match the assessment record")

    # Lifecycle State Guard: Disallow uploading to closed or evaluating assessments
    if assessment.status in ("COMPLETED", "CANCELLED", "FAILED", "EVALUATING"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Assessment is already {assessment.status}. Cannot upload further media chunks.",
        )

    # Auto-advance from CREATED to IN_PROGRESS on chunk arrival
    if assessment.status == "CREATED":
        crud.update_assessment_status(db, assessment.id, "IN_PROGRESS")
        assessment.status = "IN_PROGRESS"

    # 2. Resolve & Authorize Candidate
    target_cand_id: Optional[int] = None
    try:
        target_cand_id = int(candidate_id)
    except (ValueError, TypeError):
        target_cand_id = assessment.candidate_id

    resolved_candidate_id = _resolve_candidate_id(db, current_user, target_cand_id)
    if assessment.candidate_id and resolved_candidate_id != assessment.candidate_id:
        uname = (getattr(current_user, "uname", "") or "").lower()
        role = getattr(current_user, "role", None) or ("admin" if uname == "admin" else "candidate")
        is_employee = bool(getattr(current_user, "is_employee", False) or role in ("admin", "staff", "employee") or uname == "admin")
        if not is_employee:
            raise HTTPException(status_code=403, detail="Candidates can only upload chunks to their own assessments")

    # 3. Setup chunk storage directory and file path
    base_dir = os.path.join(STORAGE_BASE_DIR, str(assessment.candidate_id or resolved_candidate_id), str(assessment.id))
    if question_id is not None:
        # Validate question_id belongs to this assessment
        existing_data = crud.get_assessment_data_by_assessment_id(db, assessment.id)
        raw_questions = existing_data.questions if existing_data and existing_data.questions else []
        valid_qids = set()
        for q in raw_questions:
            if isinstance(q, dict):
                raw_qid = q.get("id") if q.get("id") is not None else q.get("question_id")
                if raw_qid is not None:
                    try:
                        valid_qids.add(int(raw_qid))
                    except (ValueError, TypeError):
                        pass
                    valid_qids.add(str(raw_qid))

        if valid_qids:
            try:
                parsed_qid = int(question_id)
            except (ValueError, TypeError):
                parsed_qid = question_id

            if parsed_qid not in valid_qids and str(question_id) not in valid_qids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Question ID {question_id} does not belong to assessment {assessment.id}",
                )

        # Save directly into dedicated question directory for Technical Assessments
        chunk_dir = os.path.join(base_dir, "questions", str(question_id))
        is_video = "VIDEO" in str(getattr(assessment, "media_type", None) or "").upper()
        chunk_filename = "video.webm" if is_video else "audio.webm"
        chunk_path = os.path.join(chunk_dir, chunk_filename)
        last_index_file = os.path.join(chunk_dir, ".last_chunk_index")

        # Retry guard: return 200 without appending if this chunk was already written
        if os.path.exists(last_index_file):
            try:
                with open(last_index_file, "r") as idx_f:
                    last_idx = int(idx_f.read().strip())
                if chunk_index <= last_idx:
                    logger.info("Ignoring duplicate chunk %s for question %s", chunk_index, question_id)
                    return MediaChunkUploadResponse(
                        status="success",
                        data=MediaChunkUploadData(
                            assessment_uuid=str(assessment.assessment_uuid or assessment_uuid or ""),
                            chunk_index=chunk_index,
                            bytes_received=0,
                            saved=True,
                        ),
                    )
            except Exception:
                pass
        file_mode = "ab" if chunk_index > 0 and os.path.exists(chunk_path) else "wb"
    else:
        chunk_dir = os.path.join(base_dir, "chunks")
        chunk_path = os.path.join(chunk_dir, f"chunk_{chunk_index}.webm")
        file_mode = "wb"

    max_chunk_size_bytes = int(getattr(settings, "MAX_CHUNK_SIZE_MB", 50)) * 1024 * 1024
    total_written = 0

    try:
        os.makedirs(chunk_dir, exist_ok=True)
        with open(chunk_path, file_mode) as f:
            if isinstance(file_content, bytes):
                total_written = len(file_content)
                if total_written > max_chunk_size_bytes:
                    f.close()
                    if os.path.exists(chunk_path):
                        os.remove(chunk_path)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Media chunk ({total_written / (1024*1024):.1f}MB) exceeds maximum allowed size ({settings.MAX_CHUNK_SIZE_MB}MB)",
                    )
                f.write(file_content)
            else:
                while True:
                    chunk = await file_content.read(1024 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_chunk_size_bytes:
                        f.close()
                        if os.path.exists(chunk_path):
                            os.remove(chunk_path)
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"Media chunk ({total_written / (1024*1024):.1f}MB) exceeds maximum allowed size ({settings.MAX_CHUNK_SIZE_MB}MB)",
                        )
                    await asyncio.to_thread(f.write, chunk)
    except HTTPException:
        raise
    except (PermissionError, OSError) as err:
        logging.error("Could not write media chunk to disk: %s", err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to write media chunk to server storage",
        )

    if question_id is not None:
        try:
            with open(os.path.join(chunk_dir, ".last_chunk_index"), "w") as idx_f:
                idx_f.write(str(chunk_index))
        except Exception:
            pass

    # Record final chunk accounting into assessment_data if is_final=True
    if is_final:
        try:
            data_rec = crud.get_assessment_data_by_assessment_id(db, assessment.id)
            if data_rec:
                video_tel = dict(data_rec.video_telemetry or {})
                video_tel["total_expected_chunks"] = chunk_index + 1
                video_tel["final_chunk_index"] = chunk_index
                crud.save_assessment_data(
                    db=db,
                    assessment_id=assessment.id,
                    questions=data_rec.questions or [],
                    transcript=data_rec.transcript or {},
                    audio_telemetry=data_rec.audio_telemetry or {},
                    video_telemetry=video_tel,
                )
        except Exception as sync_err:
            logger.warning(
                "Could not persist is_final metadata for assessment %s: %s",
                assessment.id,
                sync_err,
            )

    return MediaChunkUploadResponse(
        status="success",
        data=MediaChunkUploadData(
            assessment_uuid=str(assessment.assessment_uuid or assessment_uuid or ""),
            chunk_index=chunk_index,
            bytes_received=total_written,
            saved=True,
        ),
    )


async def upload_media_chunk_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    chunk_number: int,
    total_chunks: Optional[int],
    file_content: Union[UploadFile, bytes],
) -> ChunkUploadResponse:
    """Uploads sequential WebM media chunk to server storage directory using streaming with strict size limits."""
    if file_content is None:
        raise HTTPException(status_code=400, detail="Missing media chunk upload file")

    if chunk_number < 1:
        raise HTTPException(status_code=400, detail="chunk_number must be >= 1")
    if total_chunks is not None and total_chunks < 1:
        raise HTTPException(status_code=400, detail="total_chunks must be >= 1")

    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    candidate_id = _resolve_candidate_id(db, current_user, assessment.candidate_id)
    chunk_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment.id), "chunks")
    chunk_path = os.path.join(chunk_dir, f"chunk_{chunk_number:04d}.webm")

    max_chunk_size_bytes = int(getattr(settings, "MAX_CHUNK_SIZE_MB", 50)) * 1024 * 1024
    total_written = 0

    try:
        os.makedirs(chunk_dir, exist_ok=True)
        with open(chunk_path, "wb") as f:
            if isinstance(file_content, bytes):
                total_written = len(file_content)
                if total_written > max_chunk_size_bytes:
                    f.close()
                    if os.path.exists(chunk_path):
                        os.remove(chunk_path)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Media chunk ({total_written / (1024*1024):.1f}MB) exceeds maximum allowed size ({settings.MAX_CHUNK_SIZE_MB}MB)",
                    )
                f.write(file_content)
            else:
                while True:
                    chunk = await file_content.read(1024 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_chunk_size_bytes:
                        f.close()
                        if os.path.exists(chunk_path):
                            os.remove(chunk_path)
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"Media chunk ({total_written / (1024*1024):.1f}MB) exceeds maximum allowed size ({settings.MAX_CHUNK_SIZE_MB}MB)",
                        )
                    await asyncio.to_thread(f.write, chunk)
    except HTTPException:
        raise
    except (PermissionError, OSError) as err:
        logging.error("Could not write media chunk to disk: %s", err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to write media chunk to server storage",
        )

    uploaded = []
    if os.path.exists(chunk_dir):
        try:
            for fname in os.listdir(chunk_dir):
                if fname.startswith("chunk_") and fname.endswith(".webm"):
                    try:
                        num = int(fname.replace("chunk_", "").replace(".webm", ""))
                        uploaded.append(num)
                    except ValueError:
                        pass
        except (PermissionError, OSError):
            pass

    uploaded.sort()
    is_ready = bool(total_chunks and len(uploaded) >= total_chunks)

    return ChunkUploadResponse(
        chunk_number=chunk_number,
        status="uploaded",
        storage_path=chunk_path,
        bytes_written=total_written,
        total_uploaded=len(uploaded),
        total_chunks=total_chunks,
        is_ready_for_assembly=is_ready,
        message=f"Chunk {chunk_number} uploaded successfully",
    )


def get_chunk_upload_status_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    total_chunks: Optional[int] = None,
) -> ChunkStatusResponse:
    """Dynamically reads disk storage to check uploaded vs missing chunk numbers."""
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    candidate_id = _resolve_candidate_id(db, current_user, assessment.candidate_id)

    chunk_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment.id), "chunks")
    uploaded = []
    if os.path.exists(chunk_dir):
        try:
            for fname in os.listdir(chunk_dir):
                if fname.startswith("chunk_") and fname.endswith(".webm"):
                    try:
                        num = int(fname.replace("chunk_", "").replace(".webm", ""))
                        uploaded.append(num)
                    except ValueError:
                        pass
        except (PermissionError, OSError):
            pass

    uploaded = sorted(list(set(uploaded)))
    start_index = 0 if (0 in uploaded or (uploaded and min(uploaded) == 0)) else 1
    missing = [i for i in range(start_index, start_index + total_chunks) if i not in uploaded] if total_chunks else []
    is_complete = bool(total_chunks and len(missing) == 0 and len(uploaded) >= total_chunks)

    return ChunkStatusResponse(
        assessment_id=assessment.id,
        total_chunks=total_chunks or len(uploaded),
        total_chunks_expected=total_chunks,
        uploaded_chunks=uploaded,
        uploaded_chunks_count=len(uploaded),
        uploaded_chunk_numbers=uploaded,
        missing_chunks=missing,
        missing_chunk_numbers=missing,
        is_complete=is_complete,
        is_ready_for_assembly=is_complete,
    )



async def _process_youtube_upload_and_cleanup(
    assessment_id: int,
    media_path: str,
    media_type: str,
    candidate_id: Optional[int],
) -> Optional[str]:
    """
    Background helper to package media, upload to YouTube as Unlisted, persist URL to DB,
    and safely purge local scratch storage once persistence is confirmed.
    """
    youtube_url = None
    youtube_upload_file = media_path

    # 1. Conversion for YouTube if audio
    if media_type.upper() in {"AUDIO", "AUDIO_ONLY"}:
        try:
            from fapi.ai_prep.core.video_processor_engine import VideoProcessorEngine
            youtube_upload_file = await asyncio.to_thread(
                VideoProcessorEngine.convert_audio_for_youtube,
                media_path,
            )
        except Exception as conv_err:
            logger.info("Audio-to-video conversion skipped/failed for assessment %s: %s. Retaining local assembled audio playback.", assessment_id, conv_err)
            # YouTube requires a video track; if conversion is unavailable (e.g. ffmpeg missing),
            # skip YouTube upload so the valid assembled.webm is preserved on disk for native serverUrl streaming.
            return None

    # 2. Upload to YouTube (only when real live credentials are configured)
    try:
        from fapi.ai_prep.clients.youtube_client import youtube_client
        upload_res = await asyncio.to_thread(
            youtube_client.upload_unlisted_media,
            assessment_id=assessment_id,
            file_path=youtube_upload_file,
            media_type=media_type,
        )
        youtube_url = upload_res.get("youtube_url") if isinstance(upload_res, dict) else None
        if youtube_url:
            logger.info("Assessment %s successfully uploaded to YouTube: %s", assessment_id, youtube_url)
    except Exception as yt_err:
        logger.warning("YouTube live upload note for assessment %s: %s", assessment_id, yt_err)
        youtube_url = None

    # Filter out any mock/placeholder URLs so they are never saved or treated as valid
    is_real_youtube = bool(
        youtube_url 
        and "aiprep_rec_" not in youtube_url 
        and "UF8uR6Z6KLc" not in youtube_url
    )

    # 3. Persist youtube_url to DB only if real YouTube upload succeeded
    youtube_persisted = False
    if is_real_youtube:
        try:
            with SessionLocal() as db:
                crud.update_assessment_media_url(db, assessment_id, youtube_url)
                youtube_persisted = True
                logger.info("Updated youtube_url in DB for assessment %s: %s", assessment_id, youtube_url)
        except Exception as db_url_err:
            logger.error("DB update youtube_url error for assessment %s: %s", assessment_id, db_url_err)

    # 4. Storage Cleanup: Clean raw chunks once YouTube upload is confirmed, and schedule delayed purge of assembled media after grace period
    try:
        from fapi.ai_prep.config import settings
        should_cleanup = getattr(settings, "CLEANUP_STORAGE_AFTER_UPLOAD", True)
        if is_real_youtube and youtube_persisted and should_cleanup and candidate_id:
            assessment_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment_id))
            if os.path.exists(assessment_dir):
                # 1. Immediate: Clean up raw chunks and question fragments to free disk space immediately
                for sub_dir in ["chunks", "questions"]:
                    sub_path = os.path.join(assessment_dir, sub_dir)
                    if os.path.exists(sub_path):
                        try:
                            shutil.rmtree(sub_path, ignore_errors=True)
                            logger.info("Purged raw %s storage for assessment %s after confirmed YouTube ingestion", sub_dir, assessment_id)
                        except Exception as c_err:
                            logger.warning("Error cleaning %s for %s: %s", sub_dir, assessment_id, c_err)

                # 2. 15-Minute Grace Period: Retain assembled media for local candidate playback while YouTube encodes, then safely purge
                async def _delayed_purge_assembled_media(target_dir: str, a_id: int):
                    try:
                        await asyncio.sleep(15 * 60)  # 15 minute grace period
                        for media_name in ["assembled.webm", "assembled_indexed.webm", "audio.wav", "audio.webm"]:
                            mf = os.path.join(target_dir, media_name)
                            if os.path.exists(mf):
                                try:
                                    os.remove(mf)
                                    logger.info("Grace period elapsed (15m): Purged local playback file %s for assessment %s", media_name, a_id)
                                except Exception as rm_err:
                                    logger.warning("Error purging %s after grace period: %s", mf, rm_err)
                    except asyncio.CancelledError:
                        pass
                    except Exception as purge_err:
                        logger.warning("Delayed media purge error for assessment %s: %s", a_id, purge_err)

                _track_background_task(asyncio.create_task(_delayed_purge_assembled_media(assessment_dir, assessment_id)))
        else:
            logger.info("Retaining local storage for assessment %s (local stitched media available for playback)", assessment_id)
    except Exception as clean_err:
        logger.warning("Storage cleanup handling note for assessment %s: %s", assessment_id, clean_err)

    return youtube_url if is_real_youtube else None


async def process_media_and_upload_pipeline(
    assessment_id: int,
    media_path: str,
    media_type: str = "VIDEO",
    candidate_id: Optional[int] = None,
):
    """
    Unified Background Pipeline:
    1. Runs Audio Engine on media_path (works with both audio and video containers).
    2. Saves real transcript + audio/video telemetry to database and updates status to EVALUATING.
    3. If media_type == "AUDIO", converts audio to video format for YouTube ingestion.
    4. Uploads to YouTube as Unlisted using youtube_client.
    5. Persists youtube_url into ai_prep_assessment table.
    6. Storage Cleanup: Once youtube_url is verified and persisted in DB, cleans up local storage.
    7. Triggers LLM evaluation orchestrator.
    If any critical failure occurs, transitions assessment status to 'FAILED'.
    """
    logger.info("Starting media processing & YouTube upload pipeline for assessment %s (type: %s)...", assessment_id, media_type)
    try:
        # 1. Run Audio Engine (STT + Acoustic DSP)
        from fapi.ai_prep.core.audio_engine import AudioMetricsEngine
        try:
            result = await asyncio.to_thread(AudioMetricsEngine.process_audio_file, media_path)
            spoken_content = result.get("spoken_content")
            audio_telemetry = result.get("audio_telemetry")
            if not spoken_content or not audio_telemetry:
                raise ValueError("Audio Engine returned incomplete transcription or telemetry")
        except Exception as err:
            logger.error("Audio Engine execution failed for assessment %s: %s", assessment_id, err, exc_info=True)
            with SessionLocal() as err_db:
                crud.update_assessment_status(err_db, assessment_id, "FAILED")
            return

        # 2. Save Telemetry into DB & Transition Status to EVALUATING
        with SessionLocal() as db:
            assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
            if assessment:
                existing_data = crud.get_assessment_data_by_assessment_id(db, assessment.id)
                existing_questions = existing_data.questions if existing_data and existing_data.questions else []
                crud.save_assessment_data(
                    db=db,
                    assessment_id=assessment.id,
                    questions=existing_questions,
                    transcript=spoken_content,
                    audio_telemetry=audio_telemetry,
                    video_telemetry={"is_video_mode": media_type.upper() == "VIDEO"},
                )
                crud.update_assessment_status(db, assessment.id, "EVALUATING")
                if not candidate_id:
                    candidate_id = assessment.candidate_id
            else:
                logger.error("Assessment %s not found during media processing pipeline", assessment_id)
                return

        # 3. Concurrent Execution: Trigger LLM Evaluation & YouTube Ingestion in Parallel
        eval_coro = assessment_orchestrator.run_full_evaluation(db=None, assessment_id=assessment_id)
        yt_coro = _process_youtube_upload_and_cleanup(
            assessment_id=assessment_id,
            media_path=media_path,
            media_type=media_type,
            candidate_id=candidate_id,
        )

        eval_result, yt_url = await asyncio.gather(eval_coro, yt_coro, return_exceptions=True)

        if isinstance(eval_result, Exception):
            logger.error("LLM evaluation encountered exception for assessment %s: %s", assessment_id, eval_result)
            with SessionLocal() as err_db:
                crud.update_assessment_status(err_db, assessment_id, "FAILED")
            stream_manager.publish_progress(
                assessment_id,
                status="FAILED",
                step="Processing Failed",
                progress=0,
                error="Assessment evaluation encountered an error. Please retry.",
            )
        if isinstance(yt_url, Exception):
            logger.warning("YouTube upload task encountered exception for assessment %s: %s", assessment_id, yt_url)

    except Exception as pipeline_err:
        logger.error(
            "Background media processing & evaluation pipeline failed for assessment %s: %s",
            assessment_id,
            pipeline_err,
            exc_info=True,
        )
        try:
            with SessionLocal() as fallback_db:
                crud.update_assessment_status(fallback_db, assessment_id, "FAILED")
                logger.info("Assessment %s status updated to FAILED", assessment_id)
        except Exception as status_err:
            logger.error("Failed to update assessment %s status to FAILED: %s", assessment_id, status_err)


async def process_audio_and_save_data(
    assessment_id: int,
    audio_path: str,
):
    """
    Background worker for backward compatibility: Runs Audio Engine, persists telemetry,
    converts for YouTube ingestion, and triggers LLM evaluation.
    """
    return await process_media_and_upload_pipeline(
        assessment_id=assessment_id,
        media_path=audio_path,
        media_type="AUDIO",
        candidate_id=None,
    )




async def upload_raw_media_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    media_type: str,
    file: UploadFile,
    background_tasks: Optional[BackgroundTasks] = None,
) -> LocalMediaUploadResponse:
    """Uploads single binary media file directly to disk storage using streaming with size limits."""
    normalized_media = (media_type or "").upper().strip()
    if normalized_media not in {"AUDIO", "VIDEO", "AUDIO_ONLY"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid media_type '{media_type}'. Allowed values: AUDIO, VIDEO, AUDIO_ONLY",
        )

    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    candidate_id = _resolve_candidate_id(db, current_user, assessment.candidate_id)

    assessment_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment.id))
    safe_filename = os.path.basename(file.filename or "media.webm")
    dest_path = os.path.join(assessment_dir, f"raw_{safe_filename}")

    max_media_bytes = int(getattr(settings, "MAX_MEDIA_UPLOAD_MB", 500)) * 1024 * 1024
    total_written = 0

    try:
        os.makedirs(assessment_dir, exist_ok=True)
        with open(dest_path, "wb") as buffer:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_media_bytes:
                    buffer.close()
                    if os.path.exists(dest_path):
                        os.remove(dest_path)
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Media file ({total_written / (1024*1024):.1f}MB) exceeds maximum allowed size ({settings.MAX_MEDIA_UPLOAD_MB}MB)",
                    )
                await asyncio.to_thread(buffer.write, chunk)
    except HTTPException:
        raise
    except (PermissionError, OSError) as err:
        logging.error("Could not write raw media file to disk: %s", err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to write media file to server storage",
        )

    if background_tasks:
        background_tasks.add_task(
            process_media_and_upload_pipeline,
            assessment.id,
            dest_path,
            normalized_media,
            candidate_id,
        )

    return LocalMediaUploadResponse(
        success=True,
        assessment_id=assessment.id,
        file_path=dest_path,
        media_type=normalized_media,
        message="Media uploaded and processing pipeline queued successfully",
    )


AUDIO_MIME_TO_EXTENSION: Dict[str, str] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/m4a": "m4a",
    "audio/aac": "aac",
    "audio/flac": "flac",
}


async def upload_assessment_audio_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    file: UploadFile,
    mime_type: Optional[str] = None,
    background_tasks: Optional[BackgroundTasks] = None,
) -> AudioUploadResponse:
    """Uploads direct audio recording binary to server storage with extension detection and size limits."""
    from fapi.ai_prep.schemas import AudioUploadResponse
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    candidate_id = _resolve_candidate_id(db, current_user, assessment.candidate_id)

    assessment_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment.id))
    os.makedirs(assessment_dir, exist_ok=True)

    ext = None
    if mime_type and mime_type.lower() in AUDIO_MIME_TO_EXTENSION:
        ext = AUDIO_MIME_TO_EXTENSION[mime_type.lower()]
    elif file.filename and "." in file.filename:
        file_ext = file.filename.rsplit(".", 1)[-1].lower()
        if file_ext in {"wav", "webm", "mp3", "ogg", "m4a", "aac", "flac"}:
            ext = file_ext
    if not ext:
        ext = "webm" if (mime_type and "webm" in mime_type) else "wav"

    dest_path = os.path.join(assessment_dir, f"audio.{ext}")
    max_audio_bytes = int(getattr(settings, "MAX_AUDIO_UPLOAD_MB", 100)) * 1024 * 1024
    total_written = 0

    try:
        with open(dest_path, "wb") as buffer:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_audio_bytes:
                    buffer.close()
                    if os.path.exists(dest_path):
                        os.remove(dest_path)
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"Audio file ({total_written / (1024*1024):.1f}MB) exceeds maximum allowed size ({settings.MAX_AUDIO_UPLOAD_MB}MB)",
                    )
                await asyncio.to_thread(buffer.write, chunk)
    except HTTPException:
        raise
    except (PermissionError, OSError) as err:
        logging.error("Could not write audio recording file to disk: %s", err)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to write audio file to server storage",
        )

    if background_tasks:
        background_tasks.add_task(
            process_media_and_upload_pipeline,
            assessment.id,
            dest_path,
            "AUDIO",
            candidate_id,
        )

    return AudioUploadResponse(
        success=True,
        assessment_id=assessment.id,
        message="Audio recording uploaded and processing pipeline queued successfully",
        size_bytes=total_written,
        mime_type=mime_type or f"audio/{ext}",
        file_path=dest_path,
    )


def _auto_assemble_chunks_if_present(assessment_dir: str, total_expected: Optional[int] = None) -> Optional[str]:
    """Auto-assembles sequential WebM chunks from chunks/ into assembled.webm atomically if top-level media is absent."""
    chunk_dir = os.path.join(assessment_dir, "chunks")
    assembled_path = os.path.join(assessment_dir, "assembled.webm")
    if os.path.exists(assembled_path) and os.path.getsize(assembled_path) > 0:
        return assembled_path

    if not os.path.exists(chunk_dir):
        return None
    try:
        raw_files = [
            f for f in os.listdir(chunk_dir)
            if f.startswith("chunk_") and f.endswith(".webm")
        ]
        if raw_files:
            indexed_chunks = []
            for rf in raw_files:
                match = re.search(r"chunk_(\d+)\.webm", rf)
                if match:
                    indexed_chunks.append((int(match.group(1)), os.path.join(chunk_dir, rf)))

            if not indexed_chunks:
                return None

            indexed_chunks.sort(key=lambda x: x[0])
            indices = [x[0] for x in indexed_chunks]
            chunk_files = [x[1] for x in indexed_chunks]

            # Validate contiguous sequence without gaps
            min_idx = indices[0]
            expected_indices = list(range(min_idx, min_idx + len(indices)))
            if indices != expected_indices:
                logger.warning("Auto-assemble skipped: chunk sequence contains gaps (%s)", indices)
                return None

            if total_expected and len(chunk_files) < total_expected:
                logger.info("Auto-assemble deferred: received %d chunks but expected %d", len(chunk_files), total_expected)
                return None

            os.makedirs(assessment_dir, exist_ok=True)
            temp_assembled = os.path.join(assessment_dir, f"assembled_{uuid.uuid4().hex}.tmp")
            try:
                with open(temp_assembled, "wb") as outfile:
                    for cf in chunk_files:
                        with open(cf, "rb") as infile:
                            shutil.copyfileobj(infile, outfile, length=1024 * 1024)
                if os.path.exists(temp_assembled) and os.path.getsize(temp_assembled) > 0:
                    os.replace(temp_assembled, assembled_path)
                    remux_video = os.path.join(assessment_dir, "assembled_indexed.webm")
                    try:
                        ffmpeg_bin = getattr(settings, "FFMPEG_PATH", "ffmpeg")
                        subprocess.run(
                            [ffmpeg_bin, "-y", "-i", assembled_path, "-c", "copy", remux_video],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            timeout=30,
                        )
                        if os.path.exists(remux_video) and os.path.getsize(remux_video) > 0:
                            os.replace(remux_video, assembled_path)
                    except Exception:
                        pass
                    logger.info("Atomically auto-assembled %d chunks into %s", len(chunk_files), assembled_path)
                    return assembled_path
            finally:
                if os.path.exists(temp_assembled):
                    try:
                        os.remove(temp_assembled)
                    except OSError:
                        pass
    except Exception as auto_err:
        logger.warning("Auto-assembling chunks failed: %s", auto_err)
    return None


def get_assessment_media_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    range_header: Optional[str] = None,
) -> FileResponse:
    """
    Unified Media Endpoint (GET /api/aiprep/assessments/{assessment_id}/media):
    Retrieves and streams stored media (audio or video) binary from server storage with range seeking support.
    Automatically serves assembled audio for audio assessments, and assembled video for video assessments.
    """
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    candidate_id = _resolve_candidate_id(db, current_user, assessment.candidate_id)

    assessment_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment.id))
    
    # Fallback search if directory not in candidate_id path
    if not os.path.exists(assessment_dir) and os.path.exists(STORAGE_BASE_DIR):
        for entry in os.listdir(STORAGE_BASE_DIR):
            cand_path = os.path.join(STORAGE_BASE_DIR, entry)
            if os.path.isdir(cand_path):
                potential_dir = os.path.join(cand_path, str(assessment.id))
                if os.path.exists(potential_dir):
                    assessment_dir = potential_dir
                    break

    media_type = (getattr(assessment, "media_type", None) or "VIDEO").upper()
    is_audio = media_type in ["AUDIO", "AUDIO_ONLY"]

    if is_audio:
        candidate_files = [
            os.path.join(assessment_dir, "assembled.webm"),
            os.path.join(assessment_dir, "audio.wav"),
            os.path.join(assessment_dir, "audio.webm"),
            os.path.join(assessment_dir, "recording.webm"),
            os.path.join(assessment_dir, "audio.mp3"),
            os.path.join(assessment_dir, "audio.ogg"),
        ]
        target_file = None
        for cf in candidate_files:
            if os.path.exists(cf) and os.path.getsize(cf) > 0:
                target_file = cf
                break

        if not target_file and os.path.exists(assessment_dir):
            for fname in os.listdir(assessment_dir):
                fpath = os.path.join(assessment_dir, fname)
                if os.path.isfile(fpath) and os.path.getsize(fpath) > 0 and any(fname.endswith(s) for s in (".wav", ".webm", ".mp3", ".ogg")):
                    target_file = fpath
                    break

        if not target_file and os.path.exists(assessment_dir):
            target_file = _auto_assemble_chunks_if_present(assessment_dir)

        if not target_file or not os.path.exists(target_file):
            if getattr(assessment, "youtube_url", None):
                return RedirectResponse(url=assessment.youtube_url)
            raise HTTPException(status_code=404, detail="Assessment audio recording not found in server storage")

        mime_type = "audio/wav" if target_file.endswith(".wav") else ("audio/mpeg" if target_file.endswith(".mp3") else "audio/webm")
    else:
        # Video Assessment: Serve assembled video media
        candidate_files = [
            os.path.join(assessment_dir, "assembled.webm"),
            os.path.join(assessment_dir, "video.mp4"),
            os.path.join(assessment_dir, "recording.webm"),
        ]
        target_file = None
        for cf in candidate_files:
            if os.path.exists(cf) and os.path.getsize(cf) > 0:
                target_file = cf
                break

        if not target_file and os.path.exists(assessment_dir):
            for fname in os.listdir(assessment_dir):
                fpath = os.path.join(assessment_dir, fname)
                if os.path.isfile(fpath) and os.path.getsize(fpath) > 0 and (fname.endswith(".webm") or fname.endswith(".mp4") or fname.endswith(".mkv")):
                    target_file = fpath
                    break

        if not target_file and os.path.exists(assessment_dir):
            target_file = _auto_assemble_chunks_if_present(assessment_dir)

        # Multi-question questions/ fallback if assembled.webm is not present
        if not target_file and os.path.exists(assessment_dir):
            questions_dir = os.path.join(assessment_dir, "questions")
            if os.path.exists(questions_dir):
                try:
                    actual_cand_id = os.path.basename(os.path.dirname(assessment_dir))
                    stitched = _stitch_question_chunks(candidate_id=actual_cand_id, assessment_id=assessment.id)
                    if stitched and os.path.exists(stitched) and os.path.getsize(stitched) > 0:
                        target_file = stitched
                except Exception as st_err:
                    logger.warning("On-demand question stitching failed in get_assessment_media_logic for %s: %s", assessment.id, st_err)

                if not target_file:
                    for qid in sorted(os.listdir(questions_dir)):
                        qv = os.path.join(questions_dir, qid, "video.webm")
                        if os.path.exists(qv) and os.path.getsize(qv) > 0:
                            target_file = qv
                            break

        if not target_file or not os.path.exists(target_file):
            if getattr(assessment, "youtube_url", None):
                return RedirectResponse(url=assessment.youtube_url)
            raise HTTPException(status_code=404, detail="Assessment video recording not found in server storage")

        mime_type = "video/mp4" if target_file.endswith(".mp4") else "video/webm"

    return FileResponse(
        path=target_file,
        media_type=mime_type,
        filename=os.path.basename(target_file),
        content_disposition_type="inline",
        headers={"Accept-Ranges": "bytes"},
    )


# Backward-compatibility alias
get_assessment_audio_logic = get_assessment_media_logic


def get_assessment_video_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
    range_header: Optional[str] = None,
) -> FileResponse:
    """Retrieves and streams stored video recording from server storage with range seeking support."""
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    candidate_id = _resolve_candidate_id(db, current_user, assessment.candidate_id)

    assessment_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment.id))
    
    # Fallback search if directory not in candidate_id path (matching audio logic)
    if not os.path.exists(assessment_dir) and os.path.exists(STORAGE_BASE_DIR):
        for entry in os.listdir(STORAGE_BASE_DIR):
            cand_path = os.path.join(STORAGE_BASE_DIR, entry)
            if os.path.isdir(cand_path):
                potential_dir = os.path.join(cand_path, str(assessment.id))
                if os.path.exists(potential_dir):
                    assessment_dir = potential_dir
                    break

    candidate_files = [
        os.path.join(assessment_dir, "assembled.webm"),
        os.path.join(assessment_dir, "video.mp4"),
        os.path.join(assessment_dir, "recording.webm"),
    ]
    target_file = None
    for cf in candidate_files:
        if os.path.exists(cf) and os.path.getsize(cf) > 0:
            target_file = cf
            break

    if not target_file and os.path.exists(assessment_dir):
        for fname in os.listdir(assessment_dir):
            fpath = os.path.join(assessment_dir, fname)
            if os.path.isfile(fpath) and os.path.getsize(fpath) > 0 and (fname.endswith(".webm") or fname.endswith(".mp4") or fname.endswith(".mkv")):
                target_file = fpath
                break

    if not target_file and os.path.exists(assessment_dir):
        target_file = _auto_assemble_chunks_if_present(assessment_dir)

    # Multi-question questions/ fallback if assembled.webm is not present
    if not target_file and os.path.exists(assessment_dir):
        questions_dir = os.path.join(assessment_dir, "questions")
        if os.path.exists(questions_dir):
            try:
                actual_cand_id = os.path.basename(os.path.dirname(assessment_dir))
                stitched = _stitch_question_chunks(candidate_id=actual_cand_id, assessment_id=assessment.id)
                if stitched and os.path.exists(stitched) and os.path.getsize(stitched) > 0:
                    target_file = stitched
            except Exception as st_err:
                logger.warning("On-demand question stitching failed in get_assessment_video_logic for %s: %s", assessment.id, st_err)

            if not target_file:
                for qid in sorted(os.listdir(questions_dir)):
                    qv = os.path.join(questions_dir, qid, "video.webm")
                    if os.path.exists(qv) and os.path.getsize(qv) > 0:
                        target_file = qv
                        break

    if not target_file or not os.path.exists(target_file):
        if getattr(assessment, "youtube_url", None):
            raise HTTPException(
                status_code=404,
                detail=f"Local video recording purged following YouTube ingestion. Media stream available at: {assessment.youtube_url}",
            )
        raise HTTPException(status_code=404, detail="Assessment video recording not found in server storage")

    mime_type = "video/webm" if target_file.endswith(".webm") else "video/mp4"

    return FileResponse(
        path=target_file,
        media_type=mime_type,
        filename=os.path.basename(target_file),
        content_disposition_type="inline",
    )


def get_media_storage_info_logic() -> StorageInfoResponse:
    """Returns real storage directory disk usage and assessment folder count across nested candidate partitions."""
    total, used, free = shutil.disk_usage(STORAGE_BASE_DIR if os.path.exists(STORAGE_BASE_DIR) else ".")
    assessment_count = 0
    if os.path.exists(STORAGE_BASE_DIR):
        try:
            for cand_dir in os.listdir(STORAGE_BASE_DIR):
                cand_path = os.path.join(STORAGE_BASE_DIR, cand_dir)
                if os.path.isdir(cand_path):
                    try:
                        valid_assessments = [
                            item for item in os.listdir(cand_path)
                            if os.path.isdir(os.path.join(cand_path, item))
                        ]
                        assessment_count += len(valid_assessments)
                    except (PermissionError, OSError):
                        pass
        except (PermissionError, OSError) as err:
            logger.warning("Error calculating storage assessment count: %s", err)
    return StorageInfoResponse(
        storage_dir=os.path.abspath(STORAGE_BASE_DIR),
        total_bytes=total,
        used_bytes=used,
        free_bytes=free,
        assessment_count=assessment_count,
    )


def get_assessment_processing_status_logic(
    db: Session,
    current_user: AuthUserORM,
    assessment_id: Union[int, str],
) -> ProcessingStatusResponse:
    """Returns assessment pipeline processing progress snapshot dynamically from DB."""
    assessment = crud.get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")
    _resolve_candidate_id(db, current_user, assessment.candidate_id)
    status_str = assessment.status if assessment.status else "IN_PROGRESS"

    progress_map = {"IN_PROGRESS": 25.0, "EVALUATING": 70.0, "COMPLETED": 100.0, "FAILED": 0.0}
    active_step = (
        "Evaluation Completed" if status_str == "COMPLETED"
        else ("Processing Failed" if status_str == "FAILED"
        else ("Evaluating Responses with LLM" if status_str == "EVALUATING"
        else "Processing Ingested Media"))
    )
    return ProcessingStatusResponse(
        assessment_id=assessment.id,
        status=status_str,
        progress_percentage=int(progress_map.get(status_str, 50.0)),
        active_step=active_step,
        step=active_step,
        progress_pct=progress_map.get(status_str, 50.0),
        youtube_url=assessment.youtube_url,
        message=f"Assessment is {status_str}",
    )


def _fetch_assessment_status_snapshot(assessment_id: int) -> Optional[Tuple[str, Optional[str]]]:
    """Helper to query assessment status in an isolated short-lived DB session without holding connection pool."""
    try:
        with SessionLocal() as poll_db:
            rec = crud.get_assessment_by_id_or_uuid(poll_db, assessment_id)
            if rec:
                raw_status = rec.status
                status_str = (raw_status.value if hasattr(raw_status, "value") else str(raw_status or "IN_PROGRESS")).upper()
                return status_str, getattr(rec, "youtube_url", None)
    except Exception as exc:
        logger.debug("SSE status poll error for assessment %s: %s", assessment_id, exc)
    return None


def stream_assessment_processing_sse_logic(
    db: Optional[Session] = None,
    current_user: Optional[AuthUserORM] = None,
    assessment_id: Optional[Union[int, str]] = None,
    request: Optional[Request] = None,
    candidate_id: Optional[Union[int, str]] = None,
) -> StreamingResponse:
    """[DEPRECATED for candidate submission - use PUT /candidates/{id}/assessments/{id}?stream=true].
    Retained for legacy progress listener routes and test compatibility."""
    if assessment_id is None:
        raise HTTPException(status_code=400, detail="Missing assessment_id")
    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    def _validate_assessment(s: Session) -> Tuple[int, str]:
        record = crud.get_assessment_by_id_or_uuid(s, assessment_id)
        if not record:
            raise HTTPException(status_code=404, detail="Assessment not found")
        resolved_cand_id = _resolve_candidate_id(s, current_user, requested_id=candidate_id)
        if hasattr(record, "candidate_id") and record.candidate_id != resolved_cand_id:
            raise HTTPException(status_code=403, detail="You do not have permission to access this assessment.")
        raw_status = getattr(record, "status", "IN_PROGRESS")
        status_str = (raw_status.value if hasattr(raw_status, "value") else str(raw_status or "IN_PROGRESS")).upper()
        if not isinstance(status_str, str) or "<" in status_str:
            status_str = "IN_PROGRESS"
        internal_id = getattr(record, "id", None) or assessment_id
        try:
            internal_id = int(internal_id)
        except Exception:
            internal_id = assessment_id
        return internal_id, status_str

    # One-off validation in a short-lived session (released immediately)
    if db is not None:
        internal_id, initial_db_status = _validate_assessment(db)
        try:
            db.close()
        except Exception:
            pass
    else:
        with SessionLocal() as init_db:
            internal_id, initial_db_status = _validate_assessment(init_db)

    ping_interval = float(getattr(settings, "SSE_PING_INTERVAL_SECONDS", 2))

    async def event_generator():
        TERMINAL_STATUSES = {"COMPLETED", "FAILED", "CANCELLED"}
        max_polls = int(getattr(settings, "SSE_MAX_POLLS", 60))
        polls = 0
        queue, initial_snapshot = stream_manager.subscribe(internal_id)

        try:
            while polls < max_polls:
                if request and await request.is_disconnected():
                    logger.info("SSE client disconnected for assessment %s", internal_id)
                    break

                polls += 1
                event = None

                # 1. Deliver in-memory push event if queued or available in stream_manager snapshot
                if not queue.empty():
                    event = queue.get_nowait()
                elif initial_snapshot and polls == 1:
                    event = initial_snapshot
                    initial_snapshot = None
                else:
                    # 2. Check snapshot via _fetch_assessment_status_snapshot (for tests and DB sync)
                    snapshot = await asyncio.to_thread(_fetch_assessment_status_snapshot, internal_id)
                    if not snapshot:
                        break
                    if isinstance(snapshot, tuple):
                        curr_status, yt_url = snapshot[0], snapshot[1] if len(snapshot) > 1 else None
                    else:
                        curr_status, yt_url = snapshot, None
                    curr_status = str(getattr(curr_status, "value", curr_status) or "IN_PROGRESS").upper()
                    if not isinstance(curr_status, str) or "<" in curr_status:
                        curr_status = "IN_PROGRESS"

                    progress_map = {
                        "IN_PROGRESS": 35,
                        "EVALUATING": 75,
                        "COMPLETED": 100,
                        "FAILED": 0,
                        "CANCELLED": 0,
                    }
                    pct = progress_map.get(curr_status, 50)
                    active_step = (
                        "Report Generated" if curr_status == "COMPLETED"
                        else ("Processing Failed" if curr_status == "FAILED"
                        else ("Assessment Cancelled" if curr_status == "CANCELLED"
                        else ("LLM Evaluation in Progress" if curr_status == "EVALUATING"
                        else "Media Processing & YouTube Ingestion")))
                    )
                    event = {
                        "assessment_id": internal_id,
                        "status": curr_status,
                        "progress": pct,
                    }
                    if yt_url:
                        event["youtube_url"] = yt_url

                if event:
                    yield f"data: {json.dumps(event)}\n\n"
                    if event.get("status") in TERMINAL_STATUSES:
                        break

                # 3. Wait on queue for reactive push events; timeout smoothly after ping_interval
                try:
                    pushed_event = await asyncio.wait_for(queue.get(), timeout=min(ping_interval, 2.0))
                    yield f"data: {json.dumps(pushed_event)}\n\n"
                    if pushed_event.get("status") in TERMINAL_STATUSES:
                        break
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    logger.info("SSE stream cancelled for assessment %s", internal_id)
                    break
        finally:
            stream_manager.unsubscribe(internal_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# 4. Question Bank & Catalog Logic
# ---------------------------------------------------------------------------

@cache_result(ttl=3600, prefix="aiprep")
def list_available_assessment_types_logic() -> AssessmentTypeListResponse:
    """Fetches all active assessment types from the hardcoded catalog."""
    catalog = get_default_assessment_types()
    return AssessmentTypeListResponse(
        items=[AssessmentTypeResponse(**t) for t in catalog],
        total=len(catalog),
    )


def create_new_assessment_type_logic(type_in: AssessmentTypeCreate) -> AssessmentTypeResponse:
    """Admin endpoint to create a new assessment type in catalog."""
    catalog = get_default_assessment_types()
    new_item = type_in.dict()
    new_item["id"] = len(catalog) + 1
    return AssessmentTypeResponse(**new_item)


def list_questions_from_bank_logic(
    db: Session,
    category: Optional[str] = None,
    subject: Optional[str] = None,
    concept: Optional[str] = None,
    difficulty_level: Optional[str] = None,
    scope: Optional[str] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> QuestionListResponse:
    """Fetches questions dynamically from ai_prep_questions DB table with full taxonomy filtering."""
    query = db.query(AiPrepQuestionORM)
    if category:
        query = query.filter(AiPrepQuestionORM.category == category)
    if subject:
        query = query.filter(AiPrepQuestionORM.subject == subject)
    if concept:
        query = query.filter(AiPrepQuestionORM.concept == concept)
    if difficulty_level:
        query = query.filter(AiPrepQuestionORM.difficulty_level == difficulty_level)
    if scope:
        query = query.filter(AiPrepQuestionORM.scope == scope)
    if is_active is not None:
        query = query.filter(AiPrepQuestionORM.is_active == is_active)
    if search:
        s = f"%{search.strip()}%"
        query = query.filter(
            or_(
                AiPrepQuestionORM.question_text.ilike(s),
                AiPrepQuestionORM.concept.ilike(s),
            )
        )

    total = query.count()
    items = query.order_by(desc(AiPrepQuestionORM.id)).offset(offset).limit(limit).all()

    return QuestionListResponse(
        items=[QuestionResponse.from_orm(q) for q in items],
        total=total,
    )


def add_question_to_bank_logic(db: Session, payload: QuestionCreateRequest) -> QuestionResponse:
    """Adds a new question to the ai_prep_question_bank table in DB."""
    cat = payload.category.value if hasattr(payload.category, "value") else str(payload.category)

    subject = payload.subject.value if hasattr(payload.subject, "value") else payload.subject
    concept = payload.concept.value if hasattr(payload.concept, "value") else payload.concept
    scope = payload.scope.value if hasattr(payload.scope, "value") else payload.scope
    diff = payload.difficulty_level.value if hasattr(payload.difficulty_level, "value") else str(payload.difficulty_level)

    new_q = AiPrepQuestionORM(
        category=cat,
        subject=subject,
        concept=concept,
        scope=scope,
        difficulty_level=diff,
        time_limit_seconds=payload.time_limit_seconds or 120,
        question_text=payload.question_text,
        ground_truth=payload.ground_truth,
        is_active=payload.is_active,
    )
    db.add(new_q)
    db.commit()
    db.refresh(new_q)
    return QuestionResponse.from_orm(new_q)


def update_question_in_bank_logic(
    db: Session,
    question_id: int,
    payload: QuestionUpdateRequest,
) -> QuestionResponse:
    """Updates fields on an existing question dynamically in DB."""
    q_row = db.query(AiPrepQuestionORM).filter(AiPrepQuestionORM.id == question_id).first()
    if not q_row:
        raise HTTPException(status_code=404, detail="Question not found")

    for k, v in payload.dict(exclude_unset=True).items():
        if hasattr(q_row, k):
            setattr(q_row, k, v.value if hasattr(v, "value") else v)

    # Do not clear subject/concept/scope based on category: the Question Bank UI
    # supports these fields for non-technical categories as well.

    q_row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(q_row)
    return QuestionResponse.from_orm(q_row)


def get_question_from_bank_logic(db: Session, question_id: int) -> QuestionResponse:
    """Fetches a specific question by ID from ai_prep_question_bank."""
    q_row = db.query(AiPrepQuestionORM).filter(AiPrepQuestionORM.id == question_id).first()
    if not q_row:
        raise HTTPException(status_code=404, detail="Question not found")
    return QuestionResponse.from_orm(q_row)


def delete_question_from_bank_logic(db: Session, question_id: int) -> Dict[str, Any]:
    """Deactivates/deletes a question from ai_prep_question_bank."""
    q_row = db.query(AiPrepQuestionORM).filter(AiPrepQuestionORM.id == question_id).first()
    if not q_row:
        raise HTTPException(status_code=404, detail="Question not found")
    q_row.is_active = False
    q_row.updated_at = datetime.utcnow()
    db.commit()
    return {"message": "Question deactivated successfully", "id": question_id}

def get_assessment_playback_logic(db: Session, assessment_id: int):
    """Streams the recorded audio/video media file for an assessment."""
    assessment = db.query(AiPrepAssessmentORM).filter(AiPrepAssessmentORM.id == assessment_id).first()
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")

    if assessment.youtube_url and assessment.youtube_url.strip():
        return RedirectResponse(url=assessment.youtube_url)

    candidate_id = assessment.candidate_id
    assessment_dir = os.path.join(STORAGE_BASE_DIR, str(candidate_id), str(assessment_id))
    
    # Fallback search if directory not in candidate_id path
    if not os.path.exists(assessment_dir) and os.path.exists(STORAGE_BASE_DIR):
        for entry in os.listdir(STORAGE_BASE_DIR):
            cand_path = os.path.join(STORAGE_BASE_DIR, entry)
            if os.path.isdir(cand_path):
                potential_dir = os.path.join(cand_path, str(assessment_id))
                if os.path.exists(potential_dir):
                    assessment_dir = potential_dir
                    break

    is_audio = getattr(assessment, "media_type", "VIDEO") == "AUDIO"
    media_mime = "audio/webm" if is_audio else "video/webm"
    range_headers = {"Accept-Ranges": "bytes"}

    # 1. Assembled media
    assembled = os.path.join(assessment_dir, "assembled.webm")
    if os.path.exists(assembled) and os.path.getsize(assembled) > 0:
        return FileResponse(assembled, media_type=media_mime, headers=range_headers)

    # 2. Extracted audio wav
    audio_wav = os.path.join(assessment_dir, "audio.wav")
    if os.path.exists(audio_wav) and os.path.getsize(audio_wav) > 0:
        return FileResponse(audio_wav, media_type="audio/wav", headers=range_headers)

    # 3. Recorded chunks
    chunk_dir = os.path.join(assessment_dir, "chunks")
    if os.path.exists(chunk_dir):
        chunks = sorted([f for f in os.listdir(chunk_dir) if f.startswith("chunk_") and f.endswith(".webm")])
        if len(chunks) == 1:
            chunk_file = os.path.join(chunk_dir, chunks[0])
            if os.path.exists(chunk_file) and os.path.getsize(chunk_file) > 0:
                return FileResponse(chunk_file, media_type=media_mime, headers=range_headers)
        elif len(chunks) > 1:
            # Concatenate chunks into assembled.webm if not already done
            if not os.path.exists(assembled) or os.path.getsize(assembled) == 0:
                try:
                    with open(assembled, "wb") as out_f:
                        for c in chunks:
                            c_path = os.path.join(chunk_dir, c)
                            with open(c_path, "rb") as in_f:
                                out_f.write(in_f.read())
                except Exception as e:
                    logger.warning(f"Failed to concatenate chunks for assessment {assessment_id}: {e}")
            if os.path.exists(assembled) and os.path.getsize(assembled) > 0:
                return FileResponse(assembled, media_type=media_mime, headers=range_headers)
            # Fallback to first chunk
            chunk_file = os.path.join(chunk_dir, chunks[0])
            if os.path.exists(chunk_file) and os.path.getsize(chunk_file) > 0:
                return FileResponse(chunk_file, media_type=media_mime, headers=range_headers)

    # 4. Raw media
    if os.path.exists(assessment_dir):
        raw_files = [f for f in os.listdir(assessment_dir) if f.startswith("raw_") or f.endswith(".webm") or f.endswith(".mp3")]
        if raw_files:
            raw_path = os.path.join(assessment_dir, raw_files[0])
            if os.path.exists(raw_path) and os.path.getsize(raw_path) > 0:
                return FileResponse(raw_path, media_type=media_mime, headers=range_headers)

    raise HTTPException(status_code=404, detail="No recorded media available for this assessment")


async def run_audio_engine_benchmark(
    audio_path: str,
    provider_name: Optional[str] = None,
    model_size: str = "base"
) -> Dict[str, Any]:
    """Runs AudioMetricsEngine inside an async thread pool to avoid blocking the FastAPI event loop."""
    return await asyncio.to_thread(
        AudioMetricsEngine.process_audio_file,
        audio_path=audio_path,
        model_size=model_size,
        provider_name=provider_name
    )

async def process_audio_engine_logic(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = None,
    audio_path: Optional[str] = None,
    provider: Optional[str] = None,
    model_size: str = "base",
    async_mode: bool = False,
) -> Dict[str, Any]:
    """
    Business logic for AudioMetricsEngine benchmarking and execution.
    Handles temporary file streaming, storage boundary validation, and background processing.
    """
    target_path = None
    temp_dir = None
    task_queued = False
    MAX_FILE_SIZE = 100 * 1024 * 1024  # 100 MB limit

    try:
        # 1. Handle direct file upload
        if file:
            temp_dir = tempfile.mkdtemp(prefix="aiprep_perf_")
            safe_filename = "uploaded_audio.webm"
            temp_file_path = os.path.join(temp_dir, safe_filename)
            file_size = 0
            with open(temp_file_path, "wb") as buffer:
                while chunk := file.file.read(1024 * 1024):  # 1MB chunks
                    file_size += len(chunk)
                    if file_size > MAX_FILE_SIZE:
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        raise HTTPException(status_code=413, detail="Uploaded file exceeds maximum limit of 100MB.")
                    buffer.write(chunk)

            if file_size == 0:
                raise HTTPException(status_code=400, detail="Uploaded audio file cannot be empty.")
            target_path = temp_file_path

        # 2. Handle server-side audio_path and prevent storage-boundary escapes
        elif audio_path:
            base_dir = Path(STORAGE_BASE_DIR).resolve()
            try:
                resolved_path = Path(audio_path).resolve()
            except (OSError, RuntimeError) as exc:
                logger.warning("Failed to resolve audio_path — invalid format or path characters")
                raise HTTPException(status_code=400, detail="Invalid audio_path format.") from exc

            if not (resolved_path == base_dir or resolved_path.is_relative_to(base_dir)):
                raise HTTPException(
                    status_code=400,
                    detail="Invalid audio_path. Path must reside within the application storage directory."
                )

            if not resolved_path.is_file():
                raise HTTPException(status_code=400, detail="Valid audio file is required.")
        
            if resolved_path.stat().st_size == 0:
                raise HTTPException(status_code=400, detail="Audio file cannot be empty.")
            target_path = str(resolved_path)

        # Validate file existence
        if not target_path or not Path(target_path).is_file():
            raise HTTPException(status_code=400, detail="Valid audio file or storage audio_path is required.")

        if async_mode:
            async def _benchmark_with_cleanup(path: str, prov: Optional[str], sz: str, dir_to_clean: Optional[str]):
                try:
                    await run_audio_engine_benchmark(
                        audio_path=path,
                        provider_name=prov,
                        model_size=sz,
                    )
                finally:
                    if dir_to_clean and os.path.exists(dir_to_clean):
                        shutil.rmtree(dir_to_clean, ignore_errors=True)

            background_tasks.add_task(
                _benchmark_with_cleanup,
                path=target_path,
                prov=provider,
                sz=model_size,
                dir_to_clean=temp_dir,
            )
            task_queued = True

            return {
                "status": "ACCEPTED",
                "message": "Audio processing queued in background",
                "provider": provider or os.getenv("TRANSCRIPTION_PROVIDER", "whisper")
            }
        else:
            result = await run_audio_engine_benchmark(
                audio_path=target_path,
                provider_name=provider,
                model_size=model_size
            )
            return {
                "status": "SUCCESS",
                "data": result
        }       
    except HTTPException:
        raise
    except InvalidProviderConfigError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Audio engine benchmark failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="An error occurred while processing the audio benchmark.")
    finally:
        if (not async_mode or not task_queued) and temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)