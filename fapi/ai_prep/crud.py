"""Database CRUD operations for AI Prep Tool.
Fully validated and interoperable with aiprep-backend branch.
"""
import uuid
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy.orm import Session
from sqlalchemy import desc

from fapi.ai_prep.models import (
    AiPrepAssessmentORM,
    AiPrepAssessmentDataORM,
    AiPrepAssessmentReportORM,
    AiPrepQuestionORM,
)
from fapi.db.models import (
    CandidateORM,
    CandidateMarketingORM,
    CandidateLlmApiKeyORM,
    GuestResumeORM,
    GuestLlmApiKeyORM,
    AuthUserORM,
)
from fapi.utils.coderpad_openai_key import _plaintext_api_key

logger = logging.getLogger(__name__)

def list_assessment_types() -> List[Dict[str, Any]]:
    """Returns the hardcoded assessment types catalog."""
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
            "time_estimate_mins": 30,
            "is_active": True,
        },
    ]


def get_default_questions() -> List[Dict[str, Any]]:
    """Standard introductory fallback questions."""
    return [
        {
            "category": "INTRO",
            "subject": None,
            "concept": None,
            "scope": None,
            "difficulty_level": "MEDIUM",
            "time_limit_seconds": 120,
            "question_text": "Tell me about yourself, your background, and your experience building production AI and software systems.",
        },
        {
            "category": "JD_INTRO",
            "subject": None,
            "concept": None,
            "scope": None,
            "difficulty_level": "MEDIUM",
            "time_limit_seconds": 120,
            "question_text": "How does your technical experience match the key requirements and tech stack of this job description?",
        },
        {
            "category": "RECRUITER",
            "subject": None,
            "concept": None,
            "scope": None,
            "difficulty_level": "MEDIUM",
            "time_limit_seconds": 120,
            "question_text": "Walk me through your recent career transitions and what motivates you to pursue this next role.",
        },
        {
            "category": "HIRING_MANAGER",
            "subject": None,
            "concept": None,
            "scope": None,
            "difficulty_level": "HARD",
            "time_limit_seconds": 150,
            "question_text": "Describe a high-stakes project you led where you encountered significant blockers. How did you resolve them?",
        },
        {
            "category": "SYSTEM_DESIGN",
            "subject": None,
            "concept": None,
            "scope": None,
            "difficulty_level": "HARD",
            "time_limit_seconds": 180,
            "question_text": "Design a high-throughput, low-latency RAG pipeline that handles multi-tenant enterprise documents with semantic caching and guardrails.",
        },
        {
            "category": "TECHNICAL",
            "subject": "AI Engineering",
            "concept": "Generative AI & LLMs",
            "scope": "SPECIFIC",
            "difficulty_level": "HARD",
            "time_limit_seconds": 150,
            "question_text": "Explain the difference between ReAct patterns and Plan-and-Solve agent frameworks. When would you choose one over the other?",
        },
    ]


def get_assessment_type_by_code(code: str) -> Optional[Dict[str, Any]]:
    for t in list_assessment_types():
        if t["code"].upper() == code.upper():
            return t
    return None


# ---------------------------------------------------------------------------
# Assessments CRUD
# ---------------------------------------------------------------------------

def create_assessment(
    db: Session,
    candidate_id: int,
    assessment_type: str,
    media_type: str,
    job_description: Optional[str] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
    consent: Optional[Dict[str, Any]] = None,
) -> AiPrepAssessmentORM:
    """Creates a new assessment record with status IN_PROGRESS."""
    assessment_uuid = str(uuid.uuid4())
    resolved_consent = dict(consent) if isinstance(consent, dict) else consent
    if media_type and media_type.upper() == "AUDIO" and isinstance(resolved_consent, dict):
        resolved_consent["video_analytics"] = False

    db_obj = AiPrepAssessmentORM(
        assessment_uuid=assessment_uuid,
        candidate_id=candidate_id,
        assessment_type=assessment_type,
        media_type=media_type,
        status="IN_PROGRESS",
        job_description=job_description,
        ip_address=ip_address,
        user_agent=user_agent,
        consent=resolved_consent,
        started_at=datetime.utcnow(),
    )
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    return db_obj


def get_assessment_by_id(db: Session, assessment_id: int) -> Optional[AiPrepAssessmentORM]:
    return db.query(AiPrepAssessmentORM).filter(AiPrepAssessmentORM.id == assessment_id).first()


def get_assessment_by_uuid(db: Session, assessment_uuid: str) -> Optional[AiPrepAssessmentORM]:
    """Looks up assessment directly by its assessment_uuid column."""
    if not assessment_uuid:
        return None
    cleaned_uuid = str(assessment_uuid).strip()
    try:
        uuid.UUID(cleaned_uuid)
    except (ValueError, AttributeError):
        return None
    return db.query(AiPrepAssessmentORM).filter(
        AiPrepAssessmentORM.assessment_uuid == cleaned_uuid
    ).first()


def get_assessment_by_id_or_uuid(db: Session, identifier: Union[int, str]) -> Optional[AiPrepAssessmentORM]:
    """Resolves an assessment entity by either integer primary key or UUID string."""
    if identifier is None:
        return None
    ident_str = str(identifier).strip()
    if ident_str.isdigit():
        return get_assessment_by_id(db, int(ident_str))
    return get_assessment_by_uuid(db, ident_str)


DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def list_assessments(
    db: Session,
    candidate_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: Optional[int] = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Tuple[List[AiPrepAssessmentORM], int]:
    # Defensive fallback for limit & offset to ensure valid SQL generation
    if limit is None or limit < 1 or limit > MAX_PAGE_SIZE:
        limit = DEFAULT_PAGE_SIZE
    if offset is None or offset < 0:
        offset = 0

    query = db.query(AiPrepAssessmentORM)
    if candidate_id is not None:
        query = query.filter(AiPrepAssessmentORM.candidate_id == candidate_id)
    if status:
        query = query.filter(AiPrepAssessmentORM.status == status)

    total = query.order_by(None).count()
    items = (
        query
        .order_by(desc(AiPrepAssessmentORM.created_at), desc(AiPrepAssessmentORM.id))
        .limit(limit)
        .offset(offset)
        .all()
    )
    return items, total


def list_candidate_assessments(
    db: Session,
    candidate_id: int,
    limit: Optional[int] = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Tuple[List[AiPrepAssessmentORM], int]:
    """Retrieves all assessments attempted/completed by a specific candidate from DB."""
    return list_assessments(db, candidate_id=candidate_id, limit=limit, offset=offset)



def list_assessments_for_employee(
    db: Session,
    candidate_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[List[AiPrepAssessmentORM], int]:
    if candidate_id is not None:
        return list_assessments(db, candidate_id=candidate_id, status=status, limit=limit, offset=offset)
    if limit is None or limit < 1 or limit > MAX_PAGE_SIZE:
        limit = DEFAULT_PAGE_SIZE
    if offset is None or offset < 0:
        offset = 0
    query = db.query(AiPrepAssessmentORM).filter(AiPrepAssessmentORM.candidate_id > 0)
    if status:
        query = query.filter(AiPrepAssessmentORM.status == status)
    total = query.order_by(None).count()
    items = (
        query
        .order_by(desc(AiPrepAssessmentORM.created_at), desc(AiPrepAssessmentORM.id))
        .limit(limit)
        .offset(offset)
        .all()
    )
    return items, total


def save_assessment_data(
    db: Session,
    assessment_id: Union[int, str],
    questions: List[Dict[str, Any]],
    transcript: Dict[str, Any],
    audio_telemetry: Dict[str, Any],
    video_telemetry: Dict[str, Any],
) -> AiPrepAssessmentDataORM:
    if not isinstance(assessment_id, int) or not str(assessment_id).isdigit():
        assessment = get_assessment_by_id_or_uuid(db, assessment_id)
        if not assessment:
            raise ValueError(f"Assessment {assessment_id} not found.")
        numeric_id = assessment.id
    else:
        numeric_id = int(assessment_id)

    existing = db.query(AiPrepAssessmentDataORM).filter(AiPrepAssessmentDataORM.assessment_id == numeric_id).first()
    if existing:
        from sqlalchemy.orm.attributes import flag_modified
        existing.questions = [dict(q) for q in questions if isinstance(q,dict)] if questions else []
        existing.transcript = dict(transcript) if transcript else {}
        existing.audio_telemetry = dict(audio_telemetry) if audio_telemetry else {}
        existing.video_telemetry = dict(video_telemetry) if video_telemetry else {}
        existing.updated_at = datetime.utcnow()
        flag_modified(existing, "questions")
        flag_modified(existing, "transcript")
        flag_modified(existing, "audio_telemetry")
        flag_modified(existing, "video_telemetry")
        db_obj = existing
    else:
        db_obj = AiPrepAssessmentDataORM(
            assessment_id=numeric_id,
            questions=questions,
            transcript=transcript,
            audio_telemetry=audio_telemetry,
            video_telemetry=video_telemetry,
        )
        db.add(db_obj)

    db.commit()
    db.refresh(db_obj)
    return db_obj


def create_or_update_assessment_data(
    db: Session,
    assessment_id: Union[int, str],
    questions: List[Dict[str, Any]],
    transcript: Dict[str, Any],
    audio_telemetry: Dict[str, Any],
    video_telemetry: Dict[str, Any],
) -> AiPrepAssessmentDataORM:
    return save_assessment_data(db, assessment_id, questions, transcript, audio_telemetry, video_telemetry)


def get_assessment_data_by_assessment_id(db: Session, assessment_id: Union[int, str]) -> Optional[AiPrepAssessmentDataORM]:
    numeric_id = assessment_id
    if not isinstance(assessment_id, int) or not str(assessment_id).isdigit():
        assessment = get_assessment_by_id_or_uuid(db, assessment_id)
        if assessment:
            numeric_id = assessment.id
        else:
            return None
    else:
        numeric_id = int(assessment_id)
    return db.query(AiPrepAssessmentDataORM).filter(AiPrepAssessmentDataORM.assessment_id == numeric_id).first()


def update_assessment_media_url(db: Session, assessment_id: Union[int, str], youtube_url: str) -> Optional[AiPrepAssessmentORM]:
    assessment = get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        return None
    assessment.youtube_url = youtube_url
    assessment.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(assessment)
    return assessment


def update_assessment_youtube_url(db: Session, assessment_id: Union[int, str], youtube_url: str) -> Optional[AiPrepAssessmentORM]:
    return update_assessment_media_url(db, assessment_id, youtube_url)


def update_assessment_status(db: Session, assessment_id: Union[int, str], status: str) -> Optional[AiPrepAssessmentORM]:
    assessment = get_assessment_by_id_or_uuid(db, assessment_id)
    if not assessment:
        return None
    assessment.status = status
    if status in ("COMPLETED", "FAILED", "CANCELLED"):
        assessment.completed_at = datetime.utcnow()
    assessment.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(assessment)
    try:
        from fapi.core.cache import invalidate_cache
        invalidate_cache("aiprep")
    except Exception:
        pass
    return assessment


def save_assessment_report(
    db: Session,
    assessment_id: Union[int, str],
    parsed_report: Dict[str, Any],
) -> AiPrepAssessmentReportORM:
    if not isinstance(assessment_id, int) or not str(assessment_id).isdigit():
        assessment = get_assessment_by_id_or_uuid(db, assessment_id)
        if not assessment:
            raise ValueError(f"Assessment {assessment_id} not found.")
        numeric_id = assessment.id
    else:
        numeric_id = int(assessment_id)

    existing = db.query(AiPrepAssessmentReportORM).filter(AiPrepAssessmentReportORM.assessment_id == numeric_id).first()
    
    audio_eval = parsed_report.get("audio_evaluation")
    video_eval = parsed_report.get("video_evaluation")
    transcript_eval = parsed_report.get("transcript_evaluation")
    overall_score = parsed_report.get("overall_score")

    if overall_score is None and isinstance(transcript_eval, dict):
        # Extract from nested evaluation objects if present (scores_breakdown_json, intro_evaluation, or top-level)
        inner_eval = (
            transcript_eval.get("scores_breakdown_json")
            or transcript_eval.get("recruiter_evaluation")
            or transcript_eval.get("intro_evaluation")
            or transcript_eval
        )
        if isinstance(inner_eval, dict):
            overall_score = inner_eval.get("overall_score") or inner_eval.get("score")
            if overall_score is None and isinstance(inner_eval.get("overall_assessment"), dict):
                oa = inner_eval["overall_assessment"]
                overall_score = oa.get("overall_score") or oa.get("score")

    if overall_score is not None and isinstance(transcript_eval, dict):
        transcript_eval["overall_score"] = overall_score


    if existing:
        existing.audio_evaluation = audio_eval
        existing.video_evaluation = video_eval
        existing.transcript_evaluation = transcript_eval
        existing.overall_score = overall_score
        existing.report_data = parsed_report
        existing.updated_at = datetime.utcnow()
        db_obj = existing
    else:
        db_obj = AiPrepAssessmentReportORM(
            assessment_id=numeric_id,
            audio_evaluation=audio_eval,
            video_evaluation=video_eval,
            transcript_evaluation=transcript_eval,
            overall_score=overall_score,
            report_data=parsed_report,
        )
        db.add(db_obj)

    db.commit()
    db.refresh(db_obj)
    try:
        from fapi.core.cache import invalidate_cache
        invalidate_cache("aiprep")
    except Exception:
        pass
    return db_obj


def create_or_update_assessment_report(db: Session, assessment_id: Union[int, str], parsed_report: Dict[str, Any]) -> AiPrepAssessmentReportORM:
    return save_assessment_report(db, assessment_id, parsed_report)


def get_assessment_report_by_assessment_id(db: Session, assessment_id: Union[int, str]) -> Optional[AiPrepAssessmentReportORM]:
    numeric_id = assessment_id
    if not isinstance(assessment_id, int) or not str(assessment_id).isdigit():
        assessment = get_assessment_by_id_or_uuid(db, assessment_id)
        if assessment:
            numeric_id = assessment.id
        else:
            return None
    else:
        numeric_id = int(assessment_id)
    return db.query(AiPrepAssessmentReportORM).filter(AiPrepAssessmentReportORM.assessment_id == numeric_id).first()

def get_candidate_completed_reports(
    db: Session,
    candidate_id: int,
    assessment_type: Optional[str] = None,
    limit: int = 5,
) -> List[AiPrepAssessmentReportORM]:
    """
    Fetches completed assessment reports for a candidate.
    Used by orchestrator to read past readiness performance.
    """
    query = (
        db.query(AiPrepAssessmentReportORM)
        .join(
            AiPrepAssessmentORM,
            AiPrepAssessmentReportORM.assessment_id == AiPrepAssessmentORM.id,
        )
        .filter(AiPrepAssessmentORM.candidate_id == candidate_id)
        .filter(AiPrepAssessmentORM.status == "COMPLETED")
    )
    if assessment_type:
        query = query.filter(
            AiPrepAssessmentORM.assessment_type == assessment_type.upper()
        )
    return query.order_by(desc(AiPrepAssessmentORM.id)).limit(limit).all()


def get_candidate_previously_asked_question_ids(
    db: Session,
    candidate_id: int,
    assessment_type: str,
) -> List[int]:
    """
    Fetches all question IDs previously asked or attempted by a candidate for completed assessments
    of a specific round type, checking evaluated reports and persisted question data.
    """
    seen_ids: Set[Union[int, str]] = set()

    # 1. Inspect evaluated reports (most direct record of questions actually evaluated/answered)
    report_records = (
        db.query(AiPrepAssessmentReportORM.transcript_evaluation)
        .join(
            AiPrepAssessmentORM,
            AiPrepAssessmentReportORM.assessment_id == AiPrepAssessmentORM.id,
        )
        .filter(
            AiPrepAssessmentORM.candidate_id == candidate_id,
            AiPrepAssessmentORM.assessment_type == assessment_type.upper(),
            AiPrepAssessmentORM.status == "COMPLETED",
            AiPrepAssessmentReportORM.transcript_evaluation.isnot(None),
        )
        .all()
    )

    for (eval_dict,) in report_records:
        if isinstance(eval_dict, dict):
            q_evals = (
                eval_dict.get("question_evaluations")
                or (eval_dict.get("technical_evaluation") or {}).get("question_evaluations")
                or (eval_dict.get("recruiter_evaluation") or {}).get("question_evaluations")
                or []
            )
            if isinstance(q_evals, list):
                for qe in q_evals:
                    if isinstance(qe, dict):
                        qid = qe.get("question_id") or qe.get("id")
                        if qid is not None:
                            seen_ids.add(int(qid) if str(qid).isdigit() else qid)

    # 2. Inspect persisted assessment data questions (pruned to attempted questions)
    data_records = (
        db.query(AiPrepAssessmentDataORM.questions)
        .join(
            AiPrepAssessmentORM,
            AiPrepAssessmentDataORM.assessment_id == AiPrepAssessmentORM.id,
        )
        .filter(
            AiPrepAssessmentORM.candidate_id == candidate_id,
            AiPrepAssessmentORM.assessment_type == assessment_type.upper(),
            AiPrepAssessmentORM.status == "COMPLETED",
            AiPrepAssessmentDataORM.questions.isnot(None),
        )
        .all()
    )

    for (q_list,) in data_records:
        if isinstance(q_list, list):
            for q in q_list:
                if isinstance(q, dict):
                    qid = q.get("question_id") or q.get("id")
                    if qid is not None:
                        seen_ids.add(int(qid) if str(qid).isdigit() else qid)

    return list(seen_ids)


def get_candidate_technical_question_history(
    db: Session,
    candidate_id: int,
) -> Tuple[Set[int], Set[int], Dict[str, str]]:
    """
    Inspects candidate's past completed TECHNICAL assessment reports in a SINGLE query.
    Returns (mastered_ids, weak_ids, concept_ladder):
    - mastered_ids: scored EXCELLENT (exclude from next test)
    - weak_ids: scored AVERAGE or POOR (prioritize for retry)
    - concept_ladder: target difficulty tier per concept (EASY, MEDIUM, HARD)
    """
    mastered_ids: Set[int] = set()
    weak_ids: Set[int] = set()
    concept_ladder: Dict[str, str] = {}

    reports = get_candidate_completed_reports(
        db, candidate_id=candidate_id, assessment_type="TECHNICAL", limit=5
    )
    if not reports:
        return mastered_ids, weak_ids, concept_ladder

    concept_history: Dict[str, Tuple[str, str]] = {}
    seen_qids: Set[int] = set()

    for r in reports:
        eval_dict = r.transcript_evaluation or {}
        tech_eval = eval_dict.get("technical_evaluation") or {}
        q_evals = tech_eval.get("question_evaluations") or []

        for qe in q_evals:
            qid = qe.get("question_id")
            score_band = str(qe.get("rating") or qe.get("score_band") or qe.get("mastery_level") or "").upper().strip()
            diff = str(qe.get("difficulty_level", "MEDIUM")).upper().strip()
            concept = qe.get("concept")

            if qid:
                try:
                    numeric_qid = int(qid)
                    if numeric_qid not in seen_qids:
                        seen_qids.add(numeric_qid)
                        if score_band in ("EXCELLENT", "MASTERED"):
                            mastered_ids.add(numeric_qid)
                        elif score_band in ("AVERAGE", "POOR", "DEVELOPING", "NEEDS_REVISION"):
                            weak_ids.add(numeric_qid)
                except (ValueError, TypeError):
                    pass

            if concept and concept not in concept_history and score_band:
                concept_history[concept] = (diff, score_band)

    # Compute concept ladder
    for concept, (last_diff, last_score) in concept_history.items():
        if last_score in ("EXCELLENT", "GOOD", "MASTERED", "PROFICIENT"):
            ladder_target = "MEDIUM" if last_diff == "EASY" else "HARD"
            concept_ladder[concept] = ladder_target
        elif last_score in ("POOR", "NEEDS_REVISION"):
            ladder_target = "MEDIUM" if last_diff == "HARD" else "EASY"
            concept_ladder[concept] = ladder_target
        elif last_score in ("AVERAGE", "DEVELOPING"):
            concept_ladder[concept] = last_diff

    return mastered_ids, weak_ids, concept_ladder


def get_candidate_technical_profile(
    db: Session, candidate_id: int
) -> Tuple[Set[int], Set[int], Dict[str, str]]:
    """Primary function for candidate technical history & concept ladder in a single query."""
    return get_candidate_technical_question_history(db, candidate_id)


def get_candidate_concept_ladder(
    db: Session, candidate_id: int
) -> Dict[str, str]:
    """Compatibility wrapper that extracts concept ladder."""
    _, _, ladder = get_candidate_technical_question_history(db, candidate_id)
    return ladder

# ---------------------------------------------------------------------------
# Questions Bank CRUD
# ---------------------------------------------------------------------------

def seed_default_questions(db: Session) -> List[AiPrepQuestionORM]:
    created = []
    for item in get_default_questions():
        existing = db.query(AiPrepQuestionORM).filter(
            AiPrepQuestionORM.category == item["category"],
            AiPrepQuestionORM.question_text == item["question_text"]
        ).first()
        if not existing:
            q = AiPrepQuestionORM(
                category=item["category"],
                subject=item.get("subject"),
                concept=item.get("concept"),
                scope=item.get("scope"),
                difficulty_level=item["difficulty_level"],
                time_limit_seconds=item.get("time_limit_seconds", 120),
                question_text=item["question_text"],
                is_active=True,
            )
            db.add(q)
            created.append(q)
        else:
            existing.subject = item.get("subject")
            existing.concept = item.get("concept")
            existing.scope = item.get("scope")
            existing.difficulty_level = item["difficulty_level"]
            existing.time_limit_seconds = item.get("time_limit_seconds", 120)
            created.append(existing)
    if created:
        try:
            db.commit()
            for obj in created:
                db.refresh(obj)
        except Exception as e:
            db.rollback()
            logger.warning(f"Error seeding default questions: {e}")
    return db.query(AiPrepQuestionORM).filter(AiPrepQuestionORM.is_active == True).all()


def list_questions(
    db: Session,
    category: Optional[str] = None,
    subject: Optional[str] = None,
    concept: Optional[str] = None,
    difficulty_level: Optional[str] = None,
    is_active: Optional[bool] = None,
    limit: Optional[int] = 50,
    offset: int = 0,
) -> Tuple[List[AiPrepQuestionORM], int]:
    query = db.query(AiPrepQuestionORM)
    if category:
        query = query.filter(AiPrepQuestionORM.category == category)
    if subject:
        query = query.filter(AiPrepQuestionORM.subject == subject)
    if concept:
        query = query.filter(AiPrepQuestionORM.concept == concept)
    if difficulty_level:
        query = query.filter(AiPrepQuestionORM.difficulty_level == difficulty_level)
    if is_active is not None:
        query = query.filter(AiPrepQuestionORM.is_active == is_active)

    total = query.count()
    query = query.order_by(desc(AiPrepQuestionORM.id)).offset(offset)
    if limit is not None:
        query = query.limit(limit)
    items = query.all()
    return items, total


def get_question_by_id(db: Session, question_id: int) -> Optional[AiPrepQuestionORM]:
    return db.query(AiPrepQuestionORM).filter(AiPrepQuestionORM.id == question_id).first()


def create_question(db: Session, question_in: Dict[str, Any]) -> AiPrepQuestionORM:
    data = dict(question_in)
    cat = data.get("category")
    if cat and str(cat).upper() != "TECHNICAL":
        data["subject"] = None
        data["concept"] = None
        data["scope"] = None
    db_obj = AiPrepQuestionORM(**data)
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)
    return db_obj


def update_question(db: Session, question_id: int, question_in: Dict[str, Any]) -> Optional[AiPrepQuestionORM]:
    q = db.query(AiPrepQuestionORM).filter(AiPrepQuestionORM.id == question_id).first()
    if not q:
        return None
    data = dict(question_in)
    for field, val in data.items():
        if hasattr(q, field):
            setattr(q, field, val.value if hasattr(val, "value") else val)
    target_cat = q.category
    if target_cat and str(target_cat).upper() != "TECHNICAL":
        q.subject = None
        q.concept = None
        q.scope = None
    q.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(q)
    return q


# ---------------------------------------------------------------------------
# Pre-assessment Candidate Checks (LLM Keys & Resume)
# ---------------------------------------------------------------------------

def check_candidate_llm_key(db: Session, candidate_id: int) -> Dict[str, Any]:
    """Checks whether the candidate or guest has a configured, active LLM key."""
    if candidate_id < 0:
        key_row = (
            db.query(GuestLlmApiKeyORM)
            .filter(GuestLlmApiKeyORM.authuser_id == -int(candidate_id))
            .order_by(desc(GuestLlmApiKeyORM.is_default), desc(GuestLlmApiKeyORM.id))
            .first()
        )
    else:
        key_row = (
            db.query(CandidateLlmApiKeyORM)
            .filter(CandidateLlmApiKeyORM.candidate_id == candidate_id)
            .order_by(desc(CandidateLlmApiKeyORM.is_default), desc(CandidateLlmApiKeyORM.id))
            .first()
        )

    if not key_row or not key_row.api_key:
        return {
            "status": "failure",
            "is_configured": False,
            "provider": None,
            "model": None,
            "voice_enabled": False,
            "message": "No active LLM API key found in 'My LLM Setup'. Please configure an OpenAI or Gemini API key first.",
            "available_models": [],
        }

    return {
        "status": "valid",
        "is_configured": True,
        "provider": key_row.provider_name or "openai",
        "model": key_row.model_name or "gpt-4o",
        "voice_enabled": bool(key_row.voice_enabled),
        "message": "Active LLM API Key is configured and valid in 'My LLM Setup'.",
        "available_models": [key_row.model_name or "gpt-4o"],
    }


def get_candidate_llm_config(db: Session, candidate_id: int) -> Dict[str, Any]:
    cfg = check_candidate_llm_key(db, candidate_id)
    if cfg.get("is_configured"):
        if candidate_id < 0:
            key_row = (
                db.query(GuestLlmApiKeyORM)
                .filter(GuestLlmApiKeyORM.authuser_id == -int(candidate_id))
                .order_by(desc(GuestLlmApiKeyORM.is_default), desc(GuestLlmApiKeyORM.id))
                .first()
            )
        else:
            key_row = (
                db.query(CandidateLlmApiKeyORM)
                .filter(CandidateLlmApiKeyORM.candidate_id == candidate_id)
                .order_by(desc(CandidateLlmApiKeyORM.is_default), desc(CandidateLlmApiKeyORM.id))
                .first()
            )
        if key_row and key_row.api_key:
            cfg["api_key"] = _plaintext_api_key(str(key_row.api_key))
    return cfg


def check_candidate_resume(db: Session, candidate_id: int) -> Dict[str, Any]:
    """Checks whether the candidate or guest has an uploaded and parsed resume."""
    if candidate_id < 0:
        auth_id = -int(candidate_id)
        user = db.query(AuthUserORM).filter(AuthUserORM.id == auth_id).first()
        if not user:
            return {
                "status": "failure",
                "has_resume": False,
                "has_parsed_json": False,
                "candidate_name": None,
                "current_title": None,
                "skills": [],
                "message": "Authenticated user not found.",
            }
        guest_res = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == auth_id).first()
        guest_name = (user.fullname or "").strip() or user.uname
        parsed_json = None
        if guest_res and guest_res.resume_json:
            if isinstance(guest_res.resume_json, dict):
                parsed_json = guest_res.resume_json
            elif isinstance(guest_res.resume_json, str):
                try:
                    parsed_json = json.loads(guest_res.resume_json)
                except Exception:
                    parsed_json = None
        has_resume = bool(guest_res and (guest_res.resume_filename or parsed_json))
        if not has_resume and not parsed_json:
            return {
                "status": "failure",
                "has_resume": False,
                "has_parsed_json": False,
                "candidate_name": guest_name,
                "current_title": None,
                "skills": [],
                "message": "Please upload your resume in 'My Resume' before starting.",
            }
        current_title: Optional[str] = None
        if parsed_json:
            raw_title = parsed_json.get("current_title") or parsed_json.get("title") or (parsed_json.get("basics") or {}).get("label")
            current_title = str(raw_title).strip() if raw_title else None
        return {
            "status": "valid",
            "has_resume": True,
            "has_parsed_json": bool(parsed_json),
            "candidate_name": guest_name,
            "current_title": current_title,
            "skills": [],
            "message": "Resume is verified and ready in 'My Resume'.",
        }

    candidate = db.query(CandidateORM).filter(CandidateORM.id == candidate_id).first()
    if not candidate:
        return {
            "status": "failure",
            "has_resume": False,
            "has_parsed_json": False,
            "candidate_name": None,
            "current_title": None,
            "skills": [],
            "message": f"Candidate with ID {candidate_id} not found.",
        }

    mktg = (
        db.query(CandidateMarketingORM)
        .filter(CandidateMarketingORM.candidate_id == candidate_id)
        .order_by(desc(CandidateMarketingORM.id))
        .first()
    )

    candidate_name = (candidate.full_name or "").strip() or candidate.email
    has_resume = bool(mktg and mktg.resume_url)
    parsed_json = None
    if mktg and mktg.candidate_json:
        if isinstance(mktg.candidate_json, dict):
            parsed_json = mktg.candidate_json
        elif isinstance(mktg.candidate_json, str):
            try:
                parsed_json = json.loads(mktg.candidate_json)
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
            "message": "Candidate has not uploaded or synced a resume in 'My Resume'. Please complete resume setup before starting.",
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


def get_candidate_resume_json(db: Session, candidate_id: int) -> Optional[Dict[str, Any]]:
    if candidate_id < 0:
        guest_res = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == -int(candidate_id)).first()
        return guest_res.resume_json if guest_res and isinstance(guest_res.resume_json, dict) else None
    mktg = (
        db.query(CandidateMarketingORM)
        .filter(CandidateMarketingORM.candidate_id == candidate_id)
        .order_by(desc(CandidateMarketingORM.id))
        .first()
    )
    return mktg.candidate_json if mktg and isinstance(mktg.candidate_json, dict) else None


def save_candidate_resume_json(db: Session, candidate_id: int, resume_data: Dict[str, Any]) -> bool:
    if candidate_id < 0:
        auth_id = -int(candidate_id)
        guest_res = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == auth_id).first()
        if guest_res:
            guest_res.resume_json = resume_data
            guest_res.updated_at = datetime.utcnow()
            db.commit()
            return True
        return False
    mktg = (
        db.query(CandidateMarketingORM)
        .filter(CandidateMarketingORM.candidate_id == candidate_id)
        .order_by(desc(CandidateMarketingORM.id))
        .first()
    )
    if mktg:
        mktg.candidate_json = resume_data
        mktg.last_mod_datetime = datetime.utcnow()
        db.commit()
        return True
    return False
