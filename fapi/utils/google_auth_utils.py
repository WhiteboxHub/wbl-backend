from sqlalchemy.orm import Session
from sqlalchemy import func
from fastapi import HTTPException
from fapi.db.models import AuthUserORM, LeadORM, CandidateORM
from datetime import datetime, date


def get_google_user_by_email(db: Session, email: str):
    normalized_email = (email or "").lower().strip()
    return db.query(AuthUserORM).filter(AuthUserORM.uname == normalized_email).first()


def insert_google_user_db(db: Session, email: str, name: str, google_id: str):
    normalized_email = (email or "").lower().strip()
    try:
        new_user = AuthUserORM(
            uname=normalized_email,
            fullname=(name or "").lower().strip() or normalized_email,
            googleId=google_id,
            passwd="google_register",
            status="active",
            role="guest",
            lastmoddatetime=datetime.utcnow(),
        )
        db.add(new_user)

        existing_lead = db.query(LeadORM).filter(LeadORM.email == normalized_email).first()
        if not existing_lead:
            new_lead = LeadORM(
                full_name=name,
                email=normalized_email,
                status="guest",
                entry_date=datetime.utcnow(),
                last_modified=datetime.utcnow(),
                massemail_unsubscribe=False,
                massemail_email_sent=False,
                moved_to_candidate=False
            )
            db.add(new_lead)

        existing_candidate = (
            db.query(CandidateORM)
            .execution_options(include_guests=True)
            .filter(func.lower(CandidateORM.email) == normalized_email)
            .first()
        )
        if not existing_candidate:
            from fapi.utils.candidate_utils import _get_default_batch_id
            db.add(
                CandidateORM(
                    full_name=(name or "").strip() or normalized_email,
                    enrolled_date=date.today(),
                    email=normalized_email,
                    status="active",
                    batchid=_get_default_batch_id(db),
                    is_guest=True,
                )
            )
        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error inserting user: {str(e)}")
