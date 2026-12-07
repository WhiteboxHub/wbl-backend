# wbl-backend/fapi/utils/candidate_utils.py
from sqlalchemy.orm import Session, joinedload, selectinload,contains_eager
from sqlalchemy import or_, func, distinct
from fapi.db.database import SessionLocal,get_db
from fapi.core.cache import cache_result, invalidate_cache
from fapi.utils.google_calendar_utils import create_calendar_event, update_calendar_event, delete_calendar_event, create_meet_event
import random

from fapi.db.models import (
    AuthUserORM,
    Batch,
    CandidateORM,
    CandidatePlacementORM,
    CandidateMarketingORM,
    CandidateInterview,
    CandidatePreparation,
    EmployeeORM,
    PlacementFeeCollection,
    Session as SessionModel,
    JobLinkClicksORM,
    JobListingORM,
    CodeSnippetORM,
    CodeExecutionLogORM,
    CoderpadQuestionORM,
    GuestLlmApiKeyORM,
    GuestResumeORM,
    CandidateLlmApiKeyORM,
    LeadORM,
)
from fapi.utils.encryption_utils import decrypt_api_key
from fapi.db.schemas import CandidateMarketingCreate, CandidateInterviewCreate, CandidateBase, BatchOut, CandidatePlacementUpdate, CandidateMarketingUpdate, CandidateInterviewUpdate, CandidatePreparationCreate, CandidatePreparationUpdate, CandidateInterviewOut
from fapi.db.schemas import PositionStatusEnum, PositionTypeEnum, EmploymentModeEnum
from fastapi import HTTPException, APIRouter, Depends, Response
import hashlib
from fapi.utils.table_fingerprint import generate_version_for_model, get_model_fingerprint
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta, date
import re
import uuid
import logging

logger = logging.getLogger(__name__)
router = APIRouter()
      
@cache_result(ttl=300, prefix="candidates")
def get_all_candidates_paginated(
    db: Session,
    page: int = 1,
    limit: int = 0,
    search: str = None,
    search_by: str = "all",
    sort: str = "enrolled_date:desc"
) -> Dict[str, Any]:
    query = (
        db.query(CandidateORM)
        .options(joinedload(CandidateORM.batch)) 
    )

    if search:
        if search_by == "id":
            try:
                query = query.filter(CandidateORM.id == int(search))
            except ValueError:
                query = query.filter(CandidateORM.id == -1)
        elif search_by == "full_name":
            query = query.filter(CandidateORM.full_name.ilike(f"%{search}%"))
        elif search_by == "email":
            query = query.filter(CandidateORM.email.ilike(f"%{search}%"))
        elif search_by == "phone":
            query = query.filter(CandidateORM.phone.ilike(f"%{search}%"))
        else:
            query = query.filter(
                or_(
                    CandidateORM.full_name.ilike(f"%{search}%"),
                    CandidateORM.email.ilike(f"%{search}%"),
                    CandidateORM.phone.ilike(f"%{search}%"),
                )
            )

    # Apply sorting
    if sort:
        sort_fields = sort.split(",")
        for field in sort_fields:
            col, direction = field.split(":")
            if not hasattr(CandidateORM, col):
                raise HTTPException(status_code=400, detail=f"Cannot sort by field: {col}")
            column = getattr(CandidateORM, col)
            query = query.order_by(column.desc() if direction == "desc" else column.asc())

    total = query.count()

    if limit > 0:
        candidates = query.offset((page - 1) * limit).limit(limit).all()
    else:
        candidates = query.all()

    # Get active preparation and marketing statuses efficiently
    active_prep_ids = {r[0] for r in db.query(CandidatePreparation.candidate_id).filter(CandidatePreparation.status == "active").all()}
    active_marketing_ids = {r[0] for r in db.query(CandidateMarketingORM.candidate_id).filter(CandidateMarketingORM.status == "active").all()}

    data = []
    for candidate in candidates:
        item = candidate.__dict__.copy()
        item.pop('_sa_instance_state', None)

        if candidate.batch:
            item["batchname"] = candidate.batch.batchname
        else:
            item["batchname"] = None
        
        item["is_in_prep"] = "Yes" if candidate.id in active_prep_ids else "No"
        item["is_in_marketing"] = "Yes" if candidate.id in active_marketing_ids else "No"

        data.append(item)

    return {"data": data, "total": total, "page": page, "limit": limit}


@cache_result(ttl=300, prefix="candidates")
def get_candidate_by_id(db: Session, candidate_id: int) -> Dict:
    try:
        candidate = db.query(CandidateORM).filter(CandidateORM.id == candidate_id).first()
        if not candidate:
            raise HTTPException(status_code=404, detail="Candidate not found")
        data = candidate.__dict__.copy()
        data.pop('_sa_instance_state', None)
        return data
    except Exception as e:
        logger.error(f"Error fetching candidate {candidate_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")



def _get_default_batch_id(db: Session) -> Optional[int]:
    """Return the active batch ID or fall back to the most recent batch record."""
    from fapi.utils.batch_utils import get_current_batch
    current_batch = get_current_batch(db)
    if current_batch:
        return current_batch.batchid
    fallback_batch = db.query(Batch).order_by(Batch.batchid.desc()).first()
    return fallback_batch.batchid if fallback_batch else None


def _extract_note_value(notes: Optional[str], key: str) -> Optional[str]:
    """Extract real semicolon-delimited fields (e.g. Education / Experience) stored during signup."""
    if not notes:
        return None
    prefix = f"{key.lower()}:"
    for part in str(notes).split(";"):
        trimmed = part.strip()
        if trimmed.lower().startswith(prefix):
            val = trimmed.split(":", 1)[1].strip()
            if val:
                return val
    return None


def migrate_guest_assets_to_candidate(db: Session, auth_user: AuthUserORM, candidate: CandidateORM) -> None:
    """Carry over Guest LLM API keys, Guest resume JSON, and Guest AI Prep assessments to a Candidate."""
    try:
        with db.begin_nested():
            existing_keys = {
                (k.provider_name, k.api_key)
                for k in db.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.candidate_id == candidate.id).all()
            }
            guest_keys = (
                db.query(GuestLlmApiKeyORM)
                .filter(GuestLlmApiKeyORM.authuser_id == auth_user.id)
                .all()
            )
            for gk in guest_keys:
                if (gk.provider_name, gk.api_key) in existing_keys:
                    continue
                db.add(
                    CandidateLlmApiKeyORM(
                        candidate_id=candidate.id,
                        provider_name=gk.provider_name,
                        api_key=gk.api_key,
                        model_name=gk.model_name,
                        created_at=gk.created_at,
                        updated_at=gk.updated_at,
                        last_used_at=gk.last_used_at,
                        voice_enabled=gk.voice_enabled,
                        is_default=gk.is_default,
                        status=gk.status,
                        failure_reason=gk.failure_reason,
                        failure_code=gk.failure_code,
                        last_validated_at=gk.last_validated_at,
                    )
                )
    except Exception as mig_err:
        logger.warning(f"Non-fatal guest-to-candidate LLM key migration note: {mig_err}")

    try:
        with db.begin_nested():
            guest_resume = (
                db.query(GuestResumeORM)
                .filter(GuestResumeORM.authuser_id == auth_user.id, GuestResumeORM.resume_json.isnot(None))
                .first()
            )
            if guest_resume and guest_resume.resume_json:
                existing_mktg = (
                    db.query(CandidateMarketingORM)
                    .filter(CandidateMarketingORM.candidate_id == candidate.id)
                    .order_by(CandidateMarketingORM.id.desc())
                    .first()
                )
                if existing_mktg:
                    if not existing_mktg.candidate_json:
                        existing_mktg.candidate_json = guest_resume.resume_json
                else:
                    db.add(
                        CandidateMarketingORM(
                            candidate_id=candidate.id,
                            start_date=date.today(),
                            status="active",
                            email=candidate.email,
                            candidate_json=guest_resume.resume_json,
                        )
                    )
    except Exception as mig_err:
        logger.warning(f"Non-fatal guest-to-candidate resume migration note: {mig_err}")

    try:
        from fapi.ai_prep.models import AiPrepAssessmentORM
        with db.begin_nested():
            db.query(AiPrepAssessmentORM).filter(
                AiPrepAssessmentORM.candidate_id == -int(auth_user.id)
            ).update({AiPrepAssessmentORM.candidate_id: candidate.id})
    except Exception as mig_err:
        logger.warning(f"Non-fatal guest-to-candidate AI Prep migration note: {mig_err}")


def ensure_candidate_for_user(
    db: Session, auth_user: AuthUserORM, auto_complete_enrollment: bool = False
) -> Optional[CandidateORM]:
    """Ensure a CandidateORM row exists and is linked for an AuthUser promoted to candidate."""
    uname = (getattr(auth_user, "uname", None) or "").strip().lower()
    if not uname:
        return None

    notes = getattr(auth_user, "notes", None)
    visa_status = getattr(auth_user, "visa_status", None)
    if hasattr(visa_status, "value"):
        visa_status = visa_status.value
    education_val = _extract_note_value(notes, "Education")
    experience_val = _extract_note_value(notes, "Experience")

    candidate = (
        db.query(CandidateORM)
        .filter(func.lower(CandidateORM.email) == func.lower(uname))
        .first()
    )
    if not candidate:
        batch_id = _get_default_batch_id(db)
        candidate = CandidateORM(
            full_name=(getattr(auth_user, "fullname", None) or uname).strip(),
            enrolled_date=date.today(),
            email=uname,
            phone=getattr(auth_user, "phone", None),
            status="active",
            workstatus=visa_status,
            education=education_val,
            workexperience=experience_val,
            address=getattr(auth_user, "address", None),
            zip_code=getattr(auth_user, "zip", None),
            notes=notes,
            batchid=batch_id,
            agreement="Y" if auto_complete_enrollment else "N",
            enrollment_status="completed" if auto_complete_enrollment else "not completed",
        )
        db.add(candidate)
        db.flush()
    elif auto_complete_enrollment:
        if (candidate.agreement or "N") != "Y":
            candidate.agreement = "Y"
        if (getattr(candidate, "enrollment_status", None) or "").lower() != "completed":
            candidate.enrollment_status = "completed"
        if not candidate.education and education_val:
            candidate.education = education_val
        if not candidate.workexperience and experience_val:
            candidate.workexperience = experience_val

    migrate_guest_assets_to_candidate(db, auth_user, candidate)

    try:
        with db.begin_nested():
            lead = (
                db.query(LeadORM)
                .filter(func.lower(LeadORM.email) == func.lower(uname))
                .first()
            )
            if lead:
                lead.moved_to_candidate = True
                if (getattr(lead, "status", "") or "").lower().strip() == "guest":
                    lead.status = "candidate"
    except Exception as lead_err:
        logger.warning(f"Non-fatal lead sync note for {uname}: {lead_err}")

    invalidate_cache("candidates")
    invalidate_cache("metrics")
    return candidate


def create_candidate(candidate_data: dict) -> int:
    # Invalidate candidate and metrics cache
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        candidate_data.setdefault("enrolled_date", date.today())
        if "email" in candidate_data and candidate_data["email"]:
            candidate_data["email"] = candidate_data["email"].lower()

        # Set default batch if not provided
        if not candidate_data.get("batchid"):
            default_batch_id = _get_default_batch_id(db)
            if default_batch_id is not None:
                candidate_data["batchid"] = default_batch_id

        new_candidate = CandidateORM(**candidate_data)
        db.add(new_candidate)
        db.flush()

        if new_candidate.email:
            auth_user = (
                db.query(AuthUserORM)
                .filter(func.lower(AuthUserORM.uname) == func.lower(new_candidate.email))
                .first()
            )
            if auth_user:
                cur_role = getattr(auth_user, "role", None)
                if hasattr(cur_role, "value"):
                    cur_role = cur_role.value
                cur_role_str = str(cur_role).lower().strip() if cur_role else ""
                if cur_role_str in ("", "guest"):
                    auth_user.role = "candidate"
                    migrate_guest_assets_to_candidate(db, auth_user, new_candidate)
                cand_status = str(getattr(new_candidate, "status", "") or "").lower().strip()
                if cand_status in ("active", "closed"):
                    auth_user.status = "active"

        db.commit()
        db.refresh(new_candidate)


        return new_candidate.id
    except Exception as e:
        db.rollback()
        logger.error(f"Error creating candidate: {e}")  
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


        
def update_candidate(candidate_id: int, candidate_data: dict):
    # Invalidate candidate and linked caches
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        candidate = db.query(CandidateORM).filter(CandidateORM.id == candidate_id).first()
        if not candidate:
            raise HTTPException(status_code=404, detail="Candidate not found")

        for key, value in candidate_data.items():
            if key == "candidate_json":
                continue
            # If batchid is explicitly null/None, default it to current batch
            if key == "batchid" and value is None:
                from fapi.utils.batch_utils import get_current_batch
                current_batch = get_current_batch(db)
                if current_batch:
                    value = current_batch.batchid
            
            setattr(candidate, key, value)

        db.flush()

        if candidate.email:
            cand_status = str(getattr(candidate, "status", "") or "").lower().strip()
            if cand_status in ("active", "closed"):
                auth_user = (
                    db.query(AuthUserORM)
                    .filter(func.lower(AuthUserORM.uname) == func.lower(candidate.email))
                    .first()
                )
                if auth_user:
                    cur_role = getattr(auth_user, "role", None)
                    if hasattr(cur_role, "value"):
                        cur_role = cur_role.value
                    cur_role_str = str(cur_role).lower().strip() if cur_role else ""
                    if cur_role_str in ("", "guest"):
                        auth_user.role = "candidate"
                    auth_user.status = "active"

        # If candidate status is updated to closed, deactivate active prep, marketing, and placement records
        if candidate.status and str(candidate.status).lower() == "closed":
            # Deactivate active prep
            active_preps = db.query(CandidatePreparation).filter_by(candidate_id=candidate.id, status='active').all()
            for prep in active_preps:
                prep.status = "inactive"
                prep.move_to_mrkt = False
            
            # Deactivate active marketing
            active_marketings = db.query(CandidateMarketingORM).filter_by(candidate_id=candidate.id, status='active').all()
            for marketing in active_marketings:
                marketing.status = "inactive"
                marketing.move_to_placement = False

            # Deactivate active placement
            active_placements = db.query(CandidatePlacementORM).filter_by(candidate_id=candidate.id, status='Active').all()
            for placement in active_placements:
                placement.status = "Inactive"

            # Set candidate move_to_prep flag to False
            candidate.move_to_prep = False
            db.flush()


        if getattr(candidate, "move_to_prep", False):
            active_prep = db.query(CandidatePreparation).filter_by(candidate_id=candidate.id, status='active').first()
            if not active_prep:
                new_prep = CandidatePreparation(
                    candidate_id=candidate.id,
                    start_date=date.today(),
                    status="active"
                )
                db.add(new_prep)
        else:
            active_prep = db.query(CandidatePreparation).filter_by(candidate_id=candidate.id, status='active').first()
            if active_prep:
                active_prep.status = "inactive"
                db.flush()
        
        # Keep the flag in sync with the actual active preparation status
        final_active_prep = db.query(CandidatePreparation).filter_by(candidate_id=candidate.id, status='active').first()
        candidate.move_to_prep = True if final_active_prep else False

        # Update candidate_json in CandidateMarketingORM if provided
        if "candidate_json" in candidate_data and candidate_data["candidate_json"] is not None:
            marketing_record = db.query(CandidateMarketingORM).filter(
                CandidateMarketingORM.candidate_id == candidate_id,
                CandidateMarketingORM.status == "active"
            ).order_by(CandidateMarketingORM.id.desc()).first()
            if marketing_record:
                marketing_record.candidate_json = candidate_data["candidate_json"]

        db.commit()
        db.refresh(candidate)
        return candidate.id

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


def delete_candidate(candidate_id: int):
    # Invalidate candidate and linked caches
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        candidate = db.query(CandidateORM).filter(CandidateORM.id == candidate_id).first()
        if not candidate:
            raise HTTPException(status_code=404, detail="Candidate not found")
        db.delete(candidate)
        db.commit()  
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close() 



def download_candidate_resume(db: Session, record_id: int) -> Response:
    raise HTTPException(status_code=404, detail="Binary resumes are no longer supported. Please use the parsed JSON format.")


# # -----------------------------------------------Marketing----------------------------

def get_all_marketing_records(page: int, limit: int) -> dict:
    db: Session = SessionLocal()
    try:
        total = db.query(CandidateMarketingORM).count()

        records = (
            db.query(CandidateMarketingORM)
            .options(
                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.batch),

                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.preparations)
                .joinedload(CandidatePreparation.instructor1),
                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.preparations)
                .joinedload(CandidatePreparation.instructor2),
                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.preparations)
                .joinedload(CandidatePreparation.instructor3),

                joinedload(CandidateMarketingORM.marketing_manager_obj),
            )
            .order_by(CandidateMarketingORM.id.desc())
            .offset((page - 1) * limit)
            .limit(limit)
            .all()
        )

        results_serialized = [serialize_marketing(r) for r in records]

        return {"page": page, "limit": limit, "total": total, "data": results_serialized}
    finally:
        db.close()


def serialize_marketing(record: CandidateMarketingORM) -> dict:
    if not record:
        return None

    record_dict = record.__dict__.copy()
    record_dict["has_uploaded_resume"] = record.candidate_json is not None
    record_dict.pop("_sa_instance_state", None)

    candidate = record.candidate
    record_dict["candidate"] = candidate.__dict__.copy() if candidate else None
    if record_dict["candidate"]:
        record_dict["candidate"].pop("_sa_instance_state", None)
        record_dict["candidate"]["batch"] = candidate.batch.__dict__.copy() if candidate.batch else None
        if record_dict["candidate"]["batch"]:
            record_dict["candidate"]["batch"].pop("_sa_instance_state", None)
        
        # Add workstatus from candidate
        record_dict["workstatus"] = candidate.workstatus if candidate else None

        # Get instructors from ACTIVE preparation record (not last one)
        active_prep = None
        if candidate.preparations:
            # Find the active preparation record
            for prep in candidate.preparations:
                if prep.status == 'active':
                    active_prep = prep
                    break
        
        # Set instructor names from active preparation
        if active_prep:
            record_dict["instructor1_name"] = active_prep.instructor1.name if active_prep.instructor1 else None
            record_dict["instructor2_name"] = active_prep.instructor2.name if active_prep.instructor2 else None
            record_dict["instructor3_name"] = active_prep.instructor3.name if active_prep.instructor3 else None
        else:
            record_dict["instructor1_name"] = None
            record_dict["instructor2_name"] = None
            record_dict["instructor3_name"] = None
    else:
        record_dict["instructor1_name"] = record_dict["instructor2_name"] = record_dict["instructor3_name"] = None

    # Marketing manager
    if record.marketing_manager_obj:
        record_dict["marketing_manager_obj"] = record.marketing_manager_obj.__dict__.copy()
        record_dict["marketing_manager_obj"].pop("_sa_instance_state", None)
    else:
        record_dict["marketing_manager_obj"] = None

    return record_dict


@cache_result(ttl=300, prefix="candidates")
def get_marketing_by_candidate_id(candidate_id: int):
    db: Session = SessionLocal()
    try:
        records = (
            db.query(CandidateMarketingORM)
            .options(
                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.batch),

                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.preparations)
                .joinedload(CandidatePreparation.instructor1),
                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.preparations)
                .joinedload(CandidatePreparation.instructor2),
                joinedload(CandidateMarketingORM.candidate)
                .joinedload(CandidateORM.preparations)
                .joinedload(CandidatePreparation.instructor3),

                joinedload(CandidateMarketingORM.marketing_manager_obj),
            )
            .filter(CandidateMarketingORM.candidate_id == candidate_id)
            .all()
        )

        if not records:
            raise HTTPException(status_code=404, detail="No marketing records found for this candidate")

        results_serialized = [serialize_marketing(r) for r in records]
        return {"candidate_id": candidate_id, "data": results_serialized}
    finally:
        db.close()


@cache_result(ttl=300, prefix="candidates")
def get_marketing_by_id(db: Session, record_id: int) -> dict:
    record = (
        db.query(CandidateMarketingORM)
        .options(
            joinedload(CandidateMarketingORM.candidate)
            .joinedload(CandidateORM.batch),
            joinedload(CandidateMarketingORM.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor1),
            joinedload(CandidateMarketingORM.marketing_manager_obj),
        )
        .filter(CandidateMarketingORM.id == record_id)
        .first()
    )
    if not record:
        raise HTTPException(status_code=404, detail="Marketing record not found")
    return serialize_marketing(record)


def create_marketing(payload: CandidateMarketingCreate) -> dict:
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        new_entry = CandidateMarketingORM(**payload.dict())
        db.add(new_entry)
        db.commit()
        db.refresh(new_entry)
        return serialize_marketing(new_entry)
    finally:
        db.close()


def update_marketing(record_id: int, payload: CandidateMarketingUpdate) -> dict:
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        record = db.query(CandidateMarketingORM).filter(CandidateMarketingORM.id == record_id).first()
        if not record:
            raise HTTPException(status_code=404, detail="Marketing record not found")

        update_data = payload.dict(exclude_unset=True)

        # JSON column fields that should accept dict values
        json_column_fields = {"candidate_json", "run_parameters", "config_json"}

        for key, value in update_data.items():
            if hasattr(record, key):
                # Allow dict values for known JSON columns; skip dicts for scalar columns
                if isinstance(value, dict) and key not in json_column_fields:
                    continue
                setattr(record, key, value)

        if getattr(record, "move_to_placement", False):
            candidate = db.query(CandidateORM).filter(CandidateORM.id == record.candidate_id).first()
            if candidate:
                placement_exists = (
                    db.query(CandidatePlacementORM)
                    .filter_by(candidate_id=candidate.id, status="Active")
                    .first()
                )
                if not placement_exists:
                    new_placement = CandidatePlacementORM(
                        candidate_id=candidate.id,
                        placement_date=date.today(),
                        status="Active"
                    )
                    db.add(new_placement)
        else:
            active_placement = db.query(CandidatePlacementORM).filter_by(candidate_id=record.candidate_id, status="Active").first()
            if active_placement:
                active_placement.status = "Inactive"
                db.flush()

        # Keep flag in sync with actual active placement status
        final_placement = db.query(CandidatePlacementORM).filter_by(candidate_id=record.candidate_id, status="Active").first()
        record.move_to_placement = True if final_placement else False

        db.commit()
        db.refresh(record)
        return serialize_marketing(record)
    finally:
        db.close()


def delete_marketing(record_id: int) -> dict:
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        record = db.query(CandidateMarketingORM).filter(CandidateMarketingORM.id == record_id).first()
        if not record:
            raise HTTPException(status_code=404, detail="Marketing record not found")
        db.delete(record)
        db.commit()
        return {"message": "Marketing record deleted successfully"}
    finally:
        db.close()

# ----------------------------------------------------Candidate_Placement---------------------------------


@cache_result(ttl=300, prefix="candidates")
def get_placement_by_id(db: Session, placement_id: int):
    result = (
        db.query(
            CandidatePlacementORM,
            CandidateORM.full_name.label("candidate_name"),
            CandidateMarketingORM.start_date.label("marketing_start_date"),
        )
        .join(CandidateORM, CandidatePlacementORM.candidate_id == CandidateORM.id)
        .outerjoin(
            CandidateMarketingORM,
            CandidatePlacementORM.candidate_id == CandidateMarketingORM.candidate_id,
        )
        .filter(CandidatePlacementORM.id == placement_id)
        .first()
    )

    if not result:
        raise HTTPException(status_code=404, detail="Placement not found")

    placement, candidate_name, marketing_start_date = result
    data = placement.__dict__.copy()
    data.pop("_sa_instance_state", None)
    data["candidate_name"] = candidate_name
    data["marketing_start_date"] = marketing_start_date
    return data


@cache_result(ttl=300, prefix="candidates")
def get_all_placements(page: int, limit: int) -> Dict:
    db: Session = SessionLocal()
    try:
        total = db.query(CandidatePlacementORM).count()

        # Get unique placement IDs first
        placement_ids_subquery = (
            db.query(CandidatePlacementORM.id)
            .order_by(CandidatePlacementORM.id.desc())
            .offset((page - 1) * limit)
            .limit(limit)
            .subquery()
        )

        # Then fetch full data for those IDs
        results = (
            db.query(
                CandidatePlacementORM,
                CandidateORM.full_name.label("candidate_name"),
                func.coalesce(
                    CandidateMarketingORM.start_date,
                ).label("marketing_start_date")
            )
            .join(CandidateORM, CandidatePlacementORM.candidate_id == CandidateORM.id)
            .outerjoin(
                CandidateMarketingORM,
                CandidatePlacementORM.candidate_id == CandidateMarketingORM.candidate_id
            )
            .filter(CandidatePlacementORM.id.in_(placement_ids_subquery))
            .order_by(CandidatePlacementORM.id.desc())
            .all()
        )

        # Deduplicate in Python to ensure uniqueness
        seen_ids = set()
        data = []
        for placement, candidate_name, marketing_start_date in results:
            if placement.id not in seen_ids:
                seen_ids.add(placement.id)
                record = placement.__dict__.copy()
                record.pop("_sa_instance_state", None)
                record["candidate_name"] = candidate_name
                record["marketing_start_date"] = marketing_start_date
                data.append(record)

        return {"page": page, "limit": limit, "total": total, "data": data}
    finally:
        db.close()


@cache_result(ttl=300, prefix="candidates")
def get_placements_by_candidate(candidate_id: int) -> list:
    db: Session = SessionLocal()
    try:
        results = (
            db.query(
                CandidatePlacementORM,
                CandidateORM.full_name.label("candidate_name"),
                CandidateMarketingORM.start_date.label("marketing_start_date"),
            )
            .join(CandidateORM, CandidatePlacementORM.candidate_id == CandidateORM.id)
            .outerjoin(
                CandidateMarketingORM,
                CandidatePlacementORM.candidate_id == CandidateMarketingORM.candidate_id
            )
            .filter(CandidatePlacementORM.candidate_id == candidate_id)
            .all()
        )

        if not results:
            raise HTTPException(status_code=404, detail="No placements found for this candidate")

        data = []
        for placement, candidate_name, marketing_start_date in results:
            record = placement.__dict__.copy()
            record.pop("_sa_instance_state", None)
            record["candidate_name"] = candidate_name
            record["marketing_start_date"] = marketing_start_date
            data.append(record)
        return data
    finally:
        db.close()


def create_placement(payload):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        new_entry = CandidatePlacementORM(**payload.dict())
        db.add(new_entry)
        db.commit()
        db.refresh(new_entry)
        return new_entry.__dict__
    finally:
        db.close()


def update_placement(placement_id: int, payload):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        placement = db.query(CandidatePlacementORM).filter(
            CandidatePlacementORM.id == placement_id  
        ).first()
        if not placement:
            raise HTTPException(status_code=404, detail="Placement not found")

        for key, value in payload.dict(exclude_unset=True).items():
            setattr(placement, key, value)

        db.commit()
        db.refresh(placement)
        return placement
    finally:
        db.close()



def delete_placement(placement_id: int) -> Dict:
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db: Session = SessionLocal()
    try:
        placement = db.query(CandidatePlacementORM).filter(CandidatePlacementORM.id == placement_id).first()
        if not placement:
            raise HTTPException(status_code=404, detail="Placement not found")
        db.delete(placement)
        db.commit()
        return {"message": "Placement deleted successfully"}
    finally:
        db.close()

# ----------------------------------------Candidate_Interviews-------------------------------------

def create_candidate_interview(db: Session, interview: CandidateInterviewCreate):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    data = interview.dict()

    if data.get("interviewer_emails"):
        data["interviewer_emails"] = ",".join(
            [email.strip().lower() for email in data["interviewer_emails"].split(",")]
        )
    # Logic to create Job Listing if not exists
    if not data.get("position_id") and data.get("position_title") and data.get("company"):
        try:
            new_job = JobListingORM(
                title=data.get("position_title"),
                company_name=data.get("company"),
                location=data.get("position_location"),
                contact_email=data.get("interviewer_emails"),     
                contact_phone=data.get("interviewer_contact"),
                contact_linkedin=data.get("interviewer_linkedin"),
                source="interview_modal",  # Changed from "manual" to match JobListingSourceEnum
                source_uid=str(uuid.uuid4()), # Generate unique ID to satisfy unique constraint
                status=PositionStatusEnum.open,
                position_type=PositionTypeEnum.full_time,
                employment_mode=EmploymentModeEnum.hybrid
            )
            db.add(new_job)
            db.flush() # Get the ID
            data["position_id"] = new_job.id
            logger.info(f"Created new Job Listing with ID: {new_job.id}")
        except Exception as e:
            db.rollback()  # Critical: reset the broken session so the interview can still be saved
            print(f"ERROR Creating Job Listing (interview will still be saved): {e}")
            logger.error(f"Failed to create Job Listing: {str(e)}")
            # Do not block interview creation, just log error

    # Clean up fields not present in CandidateInterview model before creating
    # These fields were added to the Pydantic schema for transport but don't exist in the DB table
    data.pop("position_title", None)
    data.pop("position_location", None)

    db_obj = CandidateInterview(**data)
    db.add(db_obj)
    db.commit()
    db.refresh(db_obj)

    # --- GOOGLE CALENDAR SYNC ---
    try:
        candidate = db.query(CandidateORM).filter(CandidateORM.id == db_obj.candidate_id).first()
        candidate_name = candidate.full_name if candidate else "Candidate"
        sync_data = {
            "interview_date": db_obj.interview_date,
            "interview_time": db_obj.interview_time,
            "company": db_obj.company,
            "type_of_interview": db_obj.type_of_interview,
            "mode_of_interview": db_obj.mode_of_interview,
            "notes": db_obj.notes,
            "interviewer_emails": db_obj.interviewer_emails,
            "feedback": db_obj.feedback,
            "duration_minutes": db_obj.duration_minutes,
        }
        event_id = create_calendar_event(sync_data, candidate_name)
        if event_id:
            db_obj.gcal_event_id = event_id
            db.commit()
    except Exception as e:
        logger.error(f"Gcal Sync Error (Creation): {e}")

    return db_obj


def generate_interview_meet(db: Session, interview_id: int, background_tasks=None) -> dict:
    """Generates a Google Meet link for an existing interview by calling create_meet_event"""
    from fastapi import HTTPException
    interview = get_candidate_interview_with_instructors(db, interview_id)
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")

    candidate_name = interview.candidate.full_name if interview.candidate else "Candidate"

    attendees = []
    # Removed candidate email from the invite list as requested by the user
    # if interview.candidate and getattr(interview.candidate, "email", None):
    #     attendees.append(interview.candidate.email)
    
    preparations = interview.candidate.preparations if interview.candidate else []
    for prep in preparations:
        if prep:
            if getattr(prep, "instructor1", None) and getattr(prep.instructor1, "email", None):
                attendees.append(prep.instructor1.email)
            if getattr(prep, "instructor2", None) and getattr(prep.instructor2, "email", None):
                attendees.append(prep.instructor2.email)
            if getattr(prep, "instructor3", None) and getattr(prep.instructor3, "email", None):
                attendees.append(prep.instructor3.email)

    # Add all active instructors from the employee table to the attendees list
    from fapi.utils.employee_utils import get_active_instructors
    try:
        active_instructors = get_active_instructors()
        for inst in active_instructors:
            if inst.get("email") and inst["email"] not in attendees:
                attendees.append(inst["email"])
    except Exception as e:
        logger.error(f"Failed to fetch active instructors for attendees: {e}")

    sync_data = {
        "id": interview.id,
        "interview_date": interview.interview_date,
        "interview_time": interview.interview_time,
        "company": interview.company,
        "type_of_interview": interview.type_of_interview,
        "mode_of_interview": interview.mode_of_interview,
        "notes": interview.notes,
        "interviewer_emails": interview.interviewer_emails,
        "feedback": interview.feedback,
        "duration_minutes": interview.duration_minutes,
    }

    result = create_meet_event(sync_data, candidate_name, attendees=attendees)
    
    if attendees and result and result.get("meet_link"):
        def send_invites_task(interview_data, result_data, attendees_list, cand_name):
            try:
                from fapi.utils.email_utils import get_email_config, send_html_email
                import smtplib
                
                config = get_email_config()
                date_str = str(interview_data.interview_date)
                time_str = str(interview_data.interview_time) if interview_data.interview_time else "TBD"
                
                subject = f"Interview Invitation: {cand_name} @ {interview_data.company}"
                html_content = f"""
                <div style="font-family: Arial, sans-serif; max-width: 600px; padding: 20px; border: 1px solid #eee; border-radius: 8px;">
                    <h2 style="color: #333;">Invitation</h2>
                    <p>Hello,</p>
                    <p>You have been invited for <strong>{cand_name}</strong> at <strong>{interview_data.company}</strong>.</p>
                    <div style="background-color: #f9f9f9; padding: 15px; border-radius: 5px; margin: 20px 0;">
                        <p style="margin: 5px 0;"><strong>Date:</strong> {date_str}</p>
                        <p style="margin: 5px 0;"><strong>Time:</strong> {time_str}</p>
                        <p style="margin: 5px 0;"><strong>Type:</strong> {interview_data.type_of_interview or 'N/A'}</p>
                        <p style="margin: 5px 0;"><strong>Mode:</strong> {interview_data.mode_of_interview or 'N/A'}</p>
                    </div>
                    <div style="text-align: center; margin-top: 30px;">
                        <a href="{result_data.get('meet_link')}" style="background-color: #4285f4; color: white; padding: 12px 24px; text-decoration: none; border-radius: 5px; font-weight: bold; display: inline-block;">Join Google Meet</a>
                    </div>
                    <p style="margin-top: 30px; font-size: 12px; color: #777;">If the button above does not work, use this link:<br>{result_data.get('meet_link')}</p>
                </div>
                """
                
                with smtplib.SMTP(config['smtp_server'], int(config['smtp_port']), timeout=10) as server:
                    server.starttls()
                    server.login(config['from_email'], config['password'])
                    send_html_email(
                        server=server,
                        from_email=config['from_email'],
                        to_emails=attendees_list,
                        subject=subject,
                        html_content=html_content
                    )
                logger.info(f"Custom email invites sent to: {attendees_list}")
            except Exception as e:
                logger.error(f"Failed to send custom email invites: {e}")

        from types import SimpleNamespace
        serialized_interview_data = SimpleNamespace(
            interview_date=interview.interview_date,
            interview_time=interview.interview_time,
            company=interview.company,
            type_of_interview=interview.type_of_interview,
            mode_of_interview=interview.mode_of_interview
        )
        if background_tasks:
            background_tasks.add_task(send_invites_task, serialized_interview_data, result, attendees, candidate_name)
        else:
            send_invites_task(serialized_interview_data, result, attendees, candidate_name)

    return result

def get_candidate_interview_with_instructors(db: Session, interview_id: int):
    return (
        db.query(CandidateInterview)
        .outerjoin(CandidatePreparation, CandidateInterview.candidate_id == CandidatePreparation.candidate_id)
        .options(
            joinedload(CandidateInterview.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor1),
            joinedload(CandidateInterview.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor2),
            joinedload(CandidateInterview.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor3),
            joinedload(CandidateInterview.position)
        )
        .filter(CandidateInterview.id == interview_id)
        .first()
    )


def list_interviews_with_instructors(db: Session):
    return (
        db.query(CandidateInterview)
        .outerjoin(CandidatePreparation, CandidateInterview.candidate_id == CandidatePreparation.candidate_id)
        .options(
            joinedload(CandidateInterview.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor1),
            joinedload(CandidateInterview.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor2),
            joinedload(CandidateInterview.candidate)
            .joinedload(CandidateORM.preparations)
            .joinedload(CandidatePreparation.instructor3),
            joinedload(CandidateInterview.position)
        )
        .order_by(CandidateInterview.interview_date.desc())
        .all()
    )

def serialize_interview(interview) -> dict:
    # When the result comes from a Redis cache hit, it's already a plain dict.
    # Return it as-is — it was serialized correctly on the original cache-write path.
    if isinstance(interview, dict):
        return interview

    data = CandidateInterviewOut.from_orm(interview).dict()

    data["instructor1_name"] = None
    data["instructor2_name"] = None
    data["instructor3_name"] = None

    if interview.candidate and interview.candidate.preparations:
        prep = interview.candidate.preparations[0]  
        if prep.instructor1:
            data["instructor1_name"] = prep.instructor1.name
        if prep.instructor2:
            data["instructor2_name"] = prep.instructor2.name
        if prep.instructor3:
            data["instructor3_name"] = prep.instructor3.name

    if interview.position:
        # Prioritize data from the linked position for a 'dynamic' experience
        data["company"] = interview.position.company_name or interview.company
        data["position_title"] = interview.position.title
        data["position_company"] = interview.position.company_name
    else:
        # Fallback to interview record's stored company if no position is linked
        data["position_title"] = None
        data["position_company"] = None

    return data


def update_candidate_interview(db: Session, interview_id: int, updates: CandidateInterviewUpdate):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db_obj = db.query(CandidateInterview).options(joinedload(CandidateInterview.candidate)) .join(CandidateORM, CandidateInterview.candidate_id == CandidateORM.id).filter(CandidateInterview.id == interview_id).first()
    if not db_obj:
        return None

    update_data = updates.dict(exclude_unset=True)

    if "company" in update_data and db_obj.position_id:
        pos = db_obj.position
        if pos and update_data["company"] != pos.company_name:
            if "position_id" not in update_data:
                db_obj.position_id = None

    if update_data.get("interviewer_emails"):
        update_data["interviewer_emails"] = ",".join(
            [email.strip().lower() for email in update_data["interviewer_emails"].split(",")]
        )
    if "position_title" in update_data:
        title = update_data.pop("position_title")
        if db_obj.position_id and db_obj.position:
            db_obj.position.title = title
        elif hasattr(db_obj, "position_title"):
            db_obj.position_title = title

    for key, value in update_data.items():
        setattr(db_obj, key, value)

    db.commit()
    db.refresh(db_obj)

    # --- GOOGLE CALENDAR SYNC ---
    try:
        candidate_name = db_obj.candidate.full_name if db_obj.candidate else "Candidate"
        sync_data = {
            "interview_date": db_obj.interview_date,
            "interview_time": db_obj.interview_time,
            "company": db_obj.company,
            "type_of_interview": db_obj.type_of_interview,
            "mode_of_interview": db_obj.mode_of_interview,
            "notes": db_obj.notes,
            "interviewer_emails": db_obj.interviewer_emails,
            "feedback": db_obj.feedback,
            "duration_minutes": db_obj.duration_minutes,
        }
        if not db_obj.gcal_event_id:
            event_id = create_calendar_event(sync_data, candidate_name)
            if event_id:
                db_obj.gcal_event_id = event_id
                db.commit()
        else:
            update_calendar_event(db_obj.gcal_event_id, sync_data, candidate_name)
    except Exception as e:
        logger.error(f"Gcal Sync Error (Update): {e}")

    return db_obj


def delete_candidate_interview(db: Session, interview_id: int):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db_obj = db.query(CandidateInterview).filter(CandidateInterview.id == interview_id).first()
    if db_obj:
        # Remove the Google Calendar event before deleting from DB
        if db_obj.gcal_event_id:
            try:
                delete_calendar_event(db_obj.gcal_event_id)
            except Exception as e:
                logger.error(f"Gcal Sync Error (Delete): {e}")
        db.delete(db_obj)
        db.commit()
    return db_obj



@cache_result(ttl=300, prefix="candidates")
def get_active_marketing_candidates(db: Session):
    results = (
        db.query(CandidateMarketingORM, CandidateORM)
        .join(CandidateORM, CandidateMarketingORM.candidate_id == CandidateORM.id)
        .filter(CandidateMarketingORM.status == "active")
        .all()
    )

    return [
        {
            "candidate_id": candidate.id,
            "full_name": candidate.full_name,
            "email": candidate.email,
            "phone": candidate.phone,
            "start_date": marketing.start_date,
            "status": marketing.status,
        }
        for marketing, candidate in results
    ]
def get_active_dropdown_candidates(db: Session) -> list:
    results = (
        db.query(CandidateORM.id, CandidateORM.full_name)
        .order_by(CandidateORM.full_name.asc())
        .all()
    )
    return [{"id": row.id, "full_name": row.full_name} for row in results]

# -------------------Candidate_Preparation-------------
def is_valid_date(date_str):
    if not date_str:
        return False
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return True
    except ValueError:
        return False
def create_candidate_preparation(db: Session, prep_data: CandidatePreparationCreate):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    
    # Verify candidate exists
    candidate = db.query(CandidateORM).filter(CandidateORM.id == prep_data.candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="Candidate not found")

    if prep_data.email:
        prep_data.email = prep_data.email.lower()
    db_prep = CandidatePreparation(**prep_data.dict(exclude_unset=True))
    db.add(db_prep)
    db.commit()
    db.refresh(db_prep)

    # Return the full object so it matches the response_model
    return db_prep

@cache_result(ttl=300, prefix="candidates")
def get_preparations_by_candidate(db: Session, candidate_id: int):
    results = (
        db.query(CandidatePreparation)
        .options(
            joinedload(CandidatePreparation.candidate),
            joinedload(CandidatePreparation.instructor1),
            joinedload(CandidatePreparation.instructor2),
            joinedload(CandidatePreparation.instructor3),
        )
        .filter(CandidatePreparation.candidate_id == candidate_id)
        .all()
    )

    if not results:
        raise HTTPException(status_code=404, detail="No preparations found for this candidate")

    return results


@cache_result(ttl=300, prefix="candidates")
def get_all_preparations(db: Session):
    preps = (
        db.query(CandidatePreparation)
        .options(
            joinedload(CandidatePreparation.candidate)
            .joinedload(CandidateORM.batch),  
            joinedload(CandidatePreparation.instructor1),
            joinedload(CandidatePreparation.instructor2),
            joinedload(CandidatePreparation.instructor3),
        )
        .all()
    )

    # Efficiently get candidates who have active marketing records
    active_marketing_ids = {r[0] for r in db.query(CandidateMarketingORM.candidate_id).filter(CandidateMarketingORM.status == "active").all()}

    for prep in preps:
        prep.is_in_marketing = "Yes" if prep.candidate_id in active_marketing_ids else "No"

    return preps

def update_candidate_preparation(db: Session, prep_id: int, updates: CandidatePreparationUpdate):
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db_prep = db.query(CandidatePreparation).filter(CandidatePreparation.id == prep_id).first()
    if not db_prep:
        return None

    update_data = updates.dict(exclude_unset=True)
 
    for key, value in update_data.items():
        if hasattr(db_prep, key):
            setattr(db_prep, key, value)

    db.flush()  

    candidate = db.query(CandidateORM).filter(CandidateORM.id == db_prep.candidate_id).first()
    if candidate and getattr(db_prep, "move_to_mrkt", False):
        marketing_exists = (
            db.query(CandidateMarketingORM)
            .filter_by(candidate_id=candidate.id, status="active")
            .first()
        )
        if not marketing_exists:
            new_marketing = CandidateMarketingORM(
                candidate_id=candidate.id,
                start_date=date.today(),
                status="active"
            )
            db.add(new_marketing)
    else:
        active_marketing = db.query(CandidateMarketingORM).filter_by(candidate_id=db_prep.candidate_id, status="active").first()
        if active_marketing:
            active_marketing.status = "inactive"
            db.flush()

    # Keep flag in sync with actual active marketing status
    final_marketing = db.query(CandidateMarketingORM).filter_by(candidate_id=db_prep.candidate_id, status="active").first()
    db_prep.move_to_mrkt = True if final_marketing else False

    db.commit()
    db.refresh(db_prep)
    return db_prep



def delete_candidate_preparation(db: Session, prep_id: int) -> Optional[dict]:
    invalidate_cache("candidates")
    invalidate_cache("metrics")
    db_prep = (
        db.query(CandidatePreparation)
        .options(
            joinedload(CandidatePreparation.candidate),
            joinedload(CandidatePreparation.instructor1),
        )
        .filter(CandidatePreparation.id == prep_id)
        .first()
    )
    if not db_prep:
        return None
  
    result = {
        "id": db_prep.id,
        "candidate_id": db_prep.candidate_id,
        "instructor1_id": db_prep.instructor1_id,
    }
    db.delete(db_prep)
    db.commit()
    return result

def get_candidate_suggestions(search_term: str, db: Session):
    if not search_term or len(search_term.strip()) < 2:
        return []

    try:
        candidates = (
            db.query(CandidateORM.id, CandidateORM.full_name, CandidateORM.email)
            .filter(
                or_(
                    CandidateORM.full_name.ilike(f"%{search_term}%"),
                    CandidateORM.email.ilike(f"%{search_term}%")
                )
            )
            .order_by(CandidateORM.full_name)
            .limit(10)
            .all()
        )

        return [
            {
                "id": c.id,
                "name": c.full_name,
                "email": c.email or "No email"
            }
            for c in candidates
        ]
    except Exception as e:
        return {"error": str(e)}



# ------------------------------------------------------ Candidate Search ------------------------------------------------------

def get_candidate_details(candidate_id: int, db: Session):
    try:
        candidate = (
            db.query(CandidateORM)
            .options(
                selectinload(CandidateORM.preparations).joinedload(CandidatePreparation.instructor1),
                selectinload(CandidateORM.preparations).joinedload(CandidatePreparation.instructor2),
                selectinload(CandidateORM.preparations).joinedload(CandidatePreparation.instructor3),
                selectinload(CandidateORM.marketing_records).joinedload(CandidateMarketingORM.marketing_manager_obj),
                selectinload(CandidateORM.interviews),
                selectinload(CandidateORM.placements),
            )
            .filter(CandidateORM.id == candidate_id)
            .first()
        )

        if not candidate:
            return {"error": "Candidate not found"}

        # Batch name
        batch_name = f"Batch ID: {candidate.batchid}"
        batch = db.query(Batch).filter(Batch.batchid == candidate.batchid).first()
        if batch:
            batch_name = batch.batchname

        # Auth user info
        authuser = None
        if candidate.email:
            authuser = db.query(AuthUserORM).filter(AuthUserORM.uname.ilike(candidate.email)).first()

        cli_tracking_summary = None
        cli_tracking_logs = []
        if authuser and authuser.uname:
            try:
                from fapi.utils import cli_analytics_utils
                user_summary = cli_analytics_utils.get_user_summary(db, authuser.uname)
                cli_tracking_summary = user_summary.dict() if hasattr(user_summary, "dict") else user_summary.model_dump()
                
                paginated_events = cli_analytics_utils.get_paginated_events(db, page=1, page_size=10, user_id=authuser.uname)
                for ev in paginated_events.events:
                    cli_tracking_logs.append(ev.dict() if hasattr(ev, "dict") else ev.model_dump())
            except Exception as e:
                logger.error(f"Error fetching cli_tracking for {authuser.uname}: {e}")

        return {
            "candidate_id": candidate.id,
            "basic_info": {
                "full_name": candidate.full_name,
                "email": candidate.email,
                "phone": candidate.phone,
                "secondary_email": getattr(candidate, "secondaryemail", None),
                "secondary_phone": getattr(candidate, "secondaryphone", None),
                "linkedin_id": candidate.linkedin_id,
                "status": candidate.status,
                "work_status": candidate.workstatus,
                "education": candidate.education,
                "work_experience": candidate.workexperience,
                "ssn": f"-*-{str(candidate.ssn)[-4:]}" if candidate.ssn and len(str(candidate.ssn)) >= 4 else "Not Provided",
                "dob": candidate.dob.isoformat() if candidate.dob else None,
                "address": candidate.address,
                "enrolled_date": candidate.enrolled_date.isoformat() if candidate.enrolled_date else None,
                "batch_name": batch_name,
                "candidate_folder": candidate.candidate_folder,
                "github_link": candidate.github_link,
                "notes": candidate.notes,
            },
            "emergency_contact": {
                "emergency_contact_name": candidate.emergcontactname,
                "emergency_contact_phone": candidate.emergcontactphone,
                "emergency_contact_email": candidate.emergcontactemail,
                "emergency_contact_address": candidate.emergcontactaddrs,
            },
            "fee_financials": {
                "fee_paid": candidate.fee_paid,
                "payment_status": "Paid" if candidate.fee_paid and candidate.fee_paid > 0 else "Pending",
                "notes": candidate.notes,
            },
            "preparation_records": [
                {
                    "start_date": prep.start_date.isoformat() if prep.start_date else None,
                    "instructor_1_name": prep.instructor1.name if prep.instructor1 else None,
                    "instructor_2_name": prep.instructor2.name if prep.instructor2 else None,
                    "instructor_3_name": prep.instructor3.name if prep.instructor3 else None,
                    "rating": prep.rating,

                    "communication": prep.communication,
                    "years_of_experience": prep.years_of_experience,
                    "last_modified": prep.last_mod_datetime.isoformat()
                    if getattr(prep, "last_mod_datetime", None)
                    else None,
                }
                for prep in candidate.preparations
            ],
            "marketing_records": [
                {
                    "start_date": m.start_date.isoformat() if m.start_date else None,
                    "Marketing Email": m.email,
                    "Email Password": m.password,
                    "Linkedin Username": m.linkedin_username,
                    "Linkedin Password": m.linkedin_passwd,
                    "marketing_manager_name": m.marketing_manager_obj.name if m.marketing_manager_obj else None,
                    "notes": m.notes,
                    "last_modified": m.last_mod_datetime.isoformat()
                    if getattr(m, "last_mod_datetime", None)
                    else None,
                }
                for m in candidate.marketing_records
            ],
            "interview_records": [
                {
                    "company": i.company,
                    "interview_date": i.interview_date.isoformat() if i.interview_date else None,
                    "interview_type": i.type_of_interview,
                    "company_type": i.company_type,
                    "mode_of_interview": i.mode_of_interview,
                    "feedback": i.feedback,
                    "recording_link": i.recording_link,
                    "notes": i.notes,
                }
                for i in candidate.interviews
            ],
            "job_listings_tracking": [
                {
                    "job_title": click.job_title,
                    "company_name": click.company_name,
                    "activity": f"{click.click_count} clicks",
                    "last_clicked_at": click.last_clicked_at.isoformat() if click.last_clicked_at else None
                }
                for click in (
                    db.query(
                        JobListingORM.title.label("job_title"),
                        JobListingORM.company_name,
                        JobLinkClicksORM.click_count,
                        JobLinkClicksORM.last_clicked_at
                    )
                    .join(JobListingORM, JobLinkClicksORM.job_listing_id == JobListingORM.id)
                    .filter(JobLinkClicksORM.authuser_id == authuser.id)
                    .order_by(JobLinkClicksORM.last_clicked_at.desc())
                    .all() if authuser else []
                )
            ],
            "coderpad_tracking": {
                "summary": {
                    "questions_solved": (
                        db.query(func.count(distinct(CodeExecutionLogORM.code_snippet_id)))
                        .filter(CodeExecutionLogORM.authuser_id == authuser.id, CodeExecutionLogORM.status == "success", CodeExecutionLogORM.code_snippet_id.isnot(None))
                        .scalar() if authuser else 0
                    ),
                    "total_attempts": (
                        db.query(func.count(CodeExecutionLogORM.id))
                        .filter(CodeExecutionLogORM.authuser_id == authuser.id)
                        .scalar() if authuser else 0
                    ),
                    "passed": (
                        db.query(func.count(CodeExecutionLogORM.id))
                        .filter(CodeExecutionLogORM.authuser_id == authuser.id, CodeExecutionLogORM.status == "success")
                        .scalar() if authuser else 0
                    ),
                    "failed": (
                        db.query(func.count(CodeExecutionLogORM.id))
                        .filter(CodeExecutionLogORM.authuser_id == authuser.id, CodeExecutionLogORM.status == "error")
                        .scalar() if authuser else 0
                    ),
                    "success_rate": (
                        round(
                            (db.query(func.count(CodeExecutionLogORM.id)).filter(CodeExecutionLogORM.authuser_id == authuser.id, CodeExecutionLogORM.status == "success").scalar() or 0) /
                            (db.query(func.count(CodeExecutionLogORM.id)).filter(CodeExecutionLogORM.authuser_id == authuser.id).scalar() or 1) * 100, 
                            2
                        ) if authuser and db.query(func.count(CodeExecutionLogORM.id)).filter(CodeExecutionLogORM.authuser_id == authuser.id).scalar() else 0
                    )
                },
                "logs": [
                    {
                        "language": log.language,
                        "status": log.status,
                        "execution_time": f"{log.execution_time_ms}ms",
                        "created_at": log.created_at.isoformat() if log.created_at else None,
                        "snippet_title": log.snippet.title if log.snippet else "Direct Execution"
                    }
                    for log in (
                        db.query(CodeExecutionLogORM)
                        .options(joinedload(CodeExecutionLogORM.snippet))
                        .filter(CodeExecutionLogORM.authuser_id == authuser.id)
                        .order_by(CodeExecutionLogORM.created_at.desc())
                        .limit(10)
                        .all() if authuser else []
                    )
                ]
            },
            "cli_tracking": {
                "summary": cli_tracking_summary,
                "logs": cli_tracking_logs,
            } if cli_tracking_summary else None,
            "placement_records": [
                {
                    "position": p.position,
                    "company": p.company,
                    "placement_date": p.placement_date.isoformat() if p.placement_date else None,
                    "status": p.status,
                    "type": p.type,
                    "base_salary_offered": float(p.base_salary_offered) if p.base_salary_offered else None,
                    "benefits": p.benefits,
                    "placement_fee_paid": float(p.fee_paid) if p.fee_paid else None,
                    "last_modified": p.last_mod_datetime.isoformat()
                    if getattr(p, "last_mod_datetime", None)
                    else None,
                    "notes": p.notes,
                }
                for p in candidate.placements
            ],
            "placement_fee_collection": [
                {
                    "id": fee.id,
                    "placement_id": fee.placement_id,
                    "installment_id": fee.installment_id,
                    "deposit_date": fee.deposit_date.isoformat() if fee.deposit_date else None,
                    "deposit_amount": float(fee.deposit_amount) if fee.deposit_amount else None,
                    "amount_collected": fee.amount_collected.value if fee.amount_collected else None,
                    "lastmod_user_id": fee.lastmod_user_id,
                    "last_mod_date": fee.last_mod_date.isoformat() if fee.last_mod_date else None,
                }
                for p in candidate.placements
                for fee in db.query(PlacementFeeCollection).filter(PlacementFeeCollection.placement_id == p.id).all()
            ],
            "login_access": {
                "login_count": getattr(authuser, "logincount", 0) if authuser else 0,
                "last_login": authuser.lastmoddatetime.isoformat()
                if authuser and getattr(authuser, "lastmoddatetime", None)
                else None,
                "registered_date": authuser.registereddate.isoformat()
                if authuser and getattr(authuser, "registereddate", None)
                else None,
                "status": getattr(authuser, "status", "No Account") if authuser else "No Account",
                "google_id": getattr(authuser, "googleId", None) if authuser else None,
            },
            "miscellaneous": {
                "notes": candidate.notes,
                "preparation_active": bool(candidate.preparations),
                "marketing_active": bool(candidate.marketing_records),
                "placement_active": bool(candidate.placements),
            },
        }

    except Exception as e:
        return {"error": str(e)}



def search_candidates_comprehensive(search_term: str, db: Session):
    """
    Search candidates by name and return detailed information for accordion display.
    """
    try:
        candidates = (
            db.query(CandidateORM)
            .filter(CandidateORM.full_name.ilike(f"%{search_term}%"))
            .options(
                selectinload(CandidateORM.preparations),
                selectinload(CandidateORM.marketing_records),
                selectinload(CandidateORM.interviews),
                selectinload(CandidateORM.placements),
            )
            .all()
        )

        if not candidates:
            return []

        results = []

        for c in candidates:
            batch = db.query(Batch).filter(Batch.batchid == c.batchid).first()
            batch_name = batch.batchname if batch else f"Batch ID: {c.batchid}"

            authuser = db.query(AuthUserORM).filter(AuthUserORM.uname.ilike(c.email)).first() if c.email else None

            results.append(
                {
                    "candidate_id": c.id,
                    "full_name": c.full_name,
                    "email": c.email,
                    "phone": c.phone,
                    "status": c.status,
                    "batch_name": batch_name,
                    "preparation_count": len(c.preparations),
                    "marketing_count": len(c.marketing_records),
                    "interview_count": len(c.interviews),
                    "placement_count": len(c.placements),
                    "registered_date": authuser.registereddate.isoformat()
                    if authuser and getattr(authuser, "registereddate", None)
                    else None,
                    "login_count": getattr(authuser, "logincount", 0) if authuser else 0,
                }
            )

        return results

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")



def get_candidate_sessions(candidate_id: int, db: Session) -> dict:
    """
    Get sessions with smart name matching
    Returns two separate lists:
    - sessions_took: matches in title/subject
    - sessions_attended: matches in notes only
    """
    try:
        
        
        candidate = db.query(CandidateORM).filter(CandidateORM.id == candidate_id).first()
        if not candidate:
            return {"error": "Candidate not found", "sessions_took": [], "sessions_attended": []}
        

        all_words = [word for word in candidate.full_name.split() if len(word) >= 3]
        
    
        common_names = ['sai', 'sri', 'kumar', 'reddy', 'rao', 'prasad']
        
     
        priority_words = []
        common_words = []
        
        for word in all_words:
            if word.lower() in common_names:
                common_words.append(word)
            else:
                priority_words.append(word)
        
        
        search_words = priority_words if priority_words else all_words
        
        if not search_words:
            return {"candidate_id": candidate_id, "candidate_name": candidate.full_name, "sessions_took": [], "sessions_attended": []}
        
        
        one_year_ago = datetime.now() - timedelta(days=365)
        

        recent_sessions = (
            db.query(SessionModel)
            .filter(SessionModel.sessiondate >= one_year_ago)
            .all()
        )
        
        
        sessions_took = []
        sessions_attended = []
        
        for session in recent_sessions:
            title_text = (session.title or "").lower()
            subject_text = (session.subject or "").lower()
            notes_text = (session.notes or "").lower()
            
            title_subject_combined = f"{title_text} {subject_text}"
            
            # Check if name appears in title/subject
            title_match = False
            notes_match = False
            
          
            for word in priority_words:
                word_lower = word.lower()
                
         
                pattern = r'\b' + re.escape(word_lower) + r'\b'
                
                # Check title/subject
                if re.search(pattern, title_subject_combined):
                    title_match = True
                
                # Check notes
                if re.search(pattern, notes_text):
                    notes_match = True
                
                # Substring match for longer words
                if len(word_lower) >= 4:
                    if word_lower in title_subject_combined:
                        title_match = True
                    if word_lower in notes_text:
                        notes_match = True
            
        
            if not title_match and not notes_match and common_words and not priority_words:
                for word in common_words:
                    word_lower = word.lower()
                    
            
                    pattern = r'\b' + re.escape(word_lower) + r'\b'
                    if re.search(pattern, title_subject_combined):
                        title_match = True
                    if re.search(pattern, notes_text):
                        notes_match = True
            
            
            if not title_match and not notes_match and priority_words and common_words:
                priority_title_matches = 0
                priority_notes_matches = 0
                common_title_matches = 0
                common_notes_matches = 0
                
                
                for word in priority_words:
                    word_lower = word.lower()
                    pattern = r'\b' + re.escape(word_lower) + r'\b'
                    if re.search(pattern, title_subject_combined):
                        priority_title_matches += 1
                    if re.search(pattern, notes_text):
                        priority_notes_matches += 1
                
                
                for word in common_words:
                    word_lower = word.lower()
                    pattern = r'\b' + re.escape(word_lower) + r'\b'
                    if re.search(pattern, title_subject_combined):
                        common_title_matches += 1
                    if re.search(pattern, notes_text):
                        common_notes_matches += 1
                
                
                if priority_title_matches >= 1 or (priority_title_matches + common_title_matches >= 2):
                    title_match = True
                if priority_notes_matches >= 1 or (priority_notes_matches + common_notes_matches >= 2):
                    notes_match = True
            
            # Add to appropriate list
            session_data = {
                "session_id": session.sessionid,
                "title": session.title,
                "session_date": session.sessiondate.isoformat() if session.sessiondate else None,
                "type": session.type,
                "subject": session.subject,
                "link": session.link
            }
            
            if title_match:
                sessions_took.append(session_data)
            if notes_match:
                sessions_attended.append(session_data)
        
        
        sessions_took.sort(key=lambda x: x.get('session_date') or '', reverse=True)
        sessions_attended.sort(key=lambda x: x.get('session_date') or '', reverse=True)
        
        return {
            "candidate_id": candidate_id,
            "candidate_name": candidate.full_name,
            "sessions_took": sessions_took,
            "sessions_attended": sessions_attended,
            "debug_info": {
                "all_words": all_words,
                "priority_words": priority_words,
                "common_words": common_words,
                "search_strategy": "priority_first" if priority_words else "all_words"
            }
        }
        
    except Exception as e:
        return {"error": str(e), "sessions_took": [], "sessions_attended": []}

def get_candidates_version(db: Session) -> Response:
    return generate_version_for_model(db, CandidateORM)

def get_marketing_version(db: Session) -> Response:
    """
    Combined version of Marketing depends on Marketing records, 
    active Preparation mappings (instructors), Employee/Instructor details, 
    and core Candidate details.
    """
    f1 = get_model_fingerprint(db, CandidateMarketingORM)
    f2 = get_model_fingerprint(db, CandidatePreparation)
    f3 = get_model_fingerprint(db, EmployeeORM)
    f4 = get_model_fingerprint(db, CandidateORM)
    
    combined_fingerprint = f"{f1}|{f2}|{f3}|{f4}"
    version_hash = hashlib.md5(combined_fingerprint.encode()).hexdigest()
    
    response = Response(status_code=200)
    response.headers["X-Data-Version"] = version_hash
    response.headers["Last-Modified"] = version_hash
    # Total count from marketing table
    cnt = f1.split("|")[0] if "|" in f1 else "0"
    response.headers["X-Total-Count"] = cnt
    return response

def get_placements_version(db: Session) -> Response:
    return generate_version_for_model(db, CandidatePlacementORM)

def get_interviews_version(db: Session) -> Response:
    return generate_version_for_model(db, CandidateInterview)

def get_preparations_version(db: Session) -> Response:
    """
    Combined version of Preparation depends on Preparation records,
    Employee/Instructor details, and core Candidate details.
    """
    f1 = get_model_fingerprint(db, CandidatePreparation)
    f2 = get_model_fingerprint(db, EmployeeORM)
    f3 = get_model_fingerprint(db, CandidateORM)
    
    combined_fingerprint = f"{f1}|{f2}|{f3}"
    version_hash = hashlib.md5(combined_fingerprint.encode()).hexdigest()
    
    response = Response(status_code=200)
    response.headers["X-Data-Version"] = version_hash
    response.headers["Last-Modified"] = version_hash
    # Total count from preparation table
    cnt = f1.split("|")[0] if "|" in f1 else "0"
    response.headers["X-Total-Count"] = cnt
    return response

def get_candidates_for_outreach(db: Session = None) -> List[Dict[str, Any]]:
    """Return primary candidates where `run_daily_workflow` is true and `outreach_date` is today or earlier.
    If `db` is not provided, a new session is created and closed automatically.
    """
    close_session = False
    if db is None:
        db = SessionLocal()
        close_session = True
    try:
        today = date.today()
        results = (
            db.query(CandidateMarketingORM, CandidateORM)
            .join(CandidateORM, CandidateMarketingORM.candidate_id == CandidateORM.id)
            .filter(
                CandidateMarketingORM.run_daily_workflow == True,
                CandidateMarketingORM.outreach_date != None,
                CandidateMarketingORM.outreach_date <= today,
                CandidateMarketingORM.status == "active",
                CandidateMarketingORM.email != None,
                CandidateMarketingORM.email != "",
                or_(
                    CandidateMarketingORM.password != None,
                    CandidateMarketingORM.imap_password != None
                )
            )
            .all()
        )
        candidates = []
        for marketing, candidate in results:
            candidates.append({
                "id": candidate.id,
                "full_name": candidate.full_name,
                "email": candidate.email,
                "run_daily_workflow": marketing.run_daily_workflow,
                "outreach_date": marketing.outreach_date,
                "daily_outreach_limit": marketing.daily_outreach_limit,
                "max_outreach_limit": marketing.max_outreach_limit,
                "total_outreach_count": marketing.total_outreach_count,
                "fcount": marketing.fcount,
            })
        return candidates
    finally:
        if close_session:
            db.close()

def get_backup_candidates(exclude_ids: List[int] = None, db: Session = None) -> List[Dict[str, Any]]:
    """Return up to 5 backup candidates for daily outreach.

    Excludes any IDs in ``exclude_ids``. Candidates must have valid SMTP credentials.
    Ordered by earlier start_date, then fcount, then total_outreach_count.
    """
    exclude_ids = exclude_ids or []
    close_session = False
    if db is None:
        db = SessionLocal()
        close_session = True
    try:
        query = (
            db.query(CandidateMarketingORM, CandidateORM)
            .join(CandidateORM, CandidateMarketingORM.candidate_id == CandidateORM.id)
            .filter(
                CandidateMarketingORM.status == "active",
                CandidateMarketingORM.email != None,
                CandidateMarketingORM.email != "",
                or_(
                    CandidateMarketingORM.password != None,
                    CandidateMarketingORM.imap_password != None
                )
            )
        )
        if exclude_ids:
            query = query.filter(~CandidateMarketingORM.candidate_id.in_(exclude_ids))
        # Prioritize older candidates based on start_date, fcount, and total_outreach_count
        query = query.order_by(
            CandidateMarketingORM.start_date.asc(),
            CandidateMarketingORM.fcount.asc(),
            CandidateMarketingORM.total_outreach_count.asc()
        )
        candidates_pool = query.all()
        sampled = random.sample(candidates_pool, k=min(5, len(candidates_pool)))
        backups = []
        for marketing, candidate in sampled:
            backups.append({
                "id": candidate.id,
                "full_name": candidate.full_name,
                "email": candidate.email,
                "run_daily_workflow": marketing.run_daily_workflow,
                "outreach_date": marketing.outreach_date,
                "daily_outreach_limit": marketing.daily_outreach_limit,
                "max_outreach_limit": marketing.max_outreach_limit,
                "total_outreach_count": marketing.total_outreach_count,
                "fcount": marketing.fcount,
            })
        return backups
    finally:
        if close_session:
            db.close()

def get_server_time_utc() -> dict:
    from datetime import datetime
    return {"server_time": datetime.utcnow().isoformat() + "Z"}
