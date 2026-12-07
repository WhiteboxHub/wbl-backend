from sqlalchemy import func
from sqlalchemy.orm import Session
from fastapi import HTTPException
from fapi.db.models import AuthUserORM, LeadORM
from fapi.utils.db_queries import fetch_candidate_id_and_status_by_email
from fapi.utils.employee_utils import get_employee_by_email
from datetime import datetime, date


def get_google_user_by_email(db: Session, email: str):
    cleaned = (email or "").lower().strip()
    if not cleaned:
        return None
    return db.query(AuthUserORM).filter(func.lower(AuthUserORM.uname) == func.lower(cleaned)).first()


def insert_google_user_db(db: Session, email: str, name: str, google_id: str):
    try:
        uname = (email or "").lower().strip()
        now = datetime.utcnow()

        user_role = "guest"
        user_status = "active"
        lead_status = "guest"

        candidate_info = fetch_candidate_id_and_status_by_email(db, uname)
        if candidate_info:
            user_role = "candidate"
            cand_status = (getattr(candidate_info, "status", None) or "").lower().strip()
            user_status = "active" if cand_status in ("active", "closed") else "inactive"
            lead_status = "candidate"
        else:
            employee = get_employee_by_email(uname)
            if employee:
                user_role = "employee"
                user_status = "active" if employee.get("status") == 1 else "inactive"
                lead_status = "employee"

        new_user = AuthUserORM(
            uname=uname,
            fullname=(name or "").strip(),
            googleId=google_id,
            passwd="google_register",
            status=user_status,
            role=user_role,
            enddate=date(1990, 1, 1),
            registereddate=now,
            lastmoddatetime=now,
        )
        db.add(new_user)

        existing_lead = db.query(LeadORM).filter(func.lower(LeadORM.email) == func.lower(uname)).first()
        if not existing_lead:
            new_lead = LeadORM(
                full_name=name,
                email=uname,
                status=lead_status,
                entry_date=now,
                last_modified=now,
                massemail_unsubscribe=False,
                massemail_email_sent=False,
                moved_to_candidate=(user_role == "candidate"),
            )
            db.add(new_lead)

        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error inserting user: {str(e)}")
