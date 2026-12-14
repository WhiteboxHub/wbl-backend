from sqlalchemy.orm import Session
from sqlalchemy import func
from fastapi import HTTPException
from datetime import datetime, date
from fapi.db.models import AuthUserORM, LeadORM, CandidateORM
from fapi.db.schemas import UserRegistration

def clean_datetime_fields(value):
    if value and isinstance(value, str) and 'T' in value:
        return value.replace('T', ' ').split('.')[0]
    return value or None

def combine_notes(experience: str, education: str, specialization: str, referby:str) -> str:
    parts = [
        f"Experience: {experience}" if experience else None,
        f"Education: {education}" if education else None,
        f"Specialization: {specialization}" if specialization else None,
        f"Referby: {referby}" if referby else None
    ]
    return "; ".join(p for p in parts if p)

def create_user_and_lead(db: Session, user: UserRegistration):
    uname = user.uname.lower().strip()

    requested_role = (user.role or "guest").strip().lower()
    if requested_role != "guest":
        raise HTTPException(
            status_code=400,
            detail="Public registration creates Guest accounts only. Candidate or Employee access must be granted by an admin.",
        )

    if db.query(AuthUserORM).filter_by(uname=uname).first():
        raise HTTPException(status_code=409, detail="User already exists. Please use a different email")

    existing_lead = db.query(LeadORM).filter_by(email=uname).first()

    full_name = f"{user.firstname or ''} {user.lastname or ''}".strip()

    notes_text = combine_notes(user.experience, user.education, user.specialization, user.referby)

    new_user = AuthUserORM(
        uname=uname,
        passwd=user.passwd,  # Already hashed in main route
        team=user.team,
        status="active",
        # lastlogin=user.lastlogin,
        logincount=user.logincount or 0,
        fullname=full_name.lower(),
        address=user.address,
        phone=user.phone,
        state=user.state,
        zip=user.zip,
        city=user.city,
        country=user.country,
        message=user.message,
        registereddate=user.registereddate,
        # level3date=user.level3date,
        # demo=user.demo or "N",
        enddate=user.enddate or date(1990, 1, 1),
        googleId=user.googleId,
        reset_token=user.reset_token,
        token_expiry=user.token_expiry,
        role="guest",
        visa_status=user.visa_status,
        notes=notes_text,
        lastmoddatetime=datetime.utcnow()
       
    )

    db.add(new_user)

    if not existing_lead:
        new_lead = LeadORM(
            full_name=full_name,
            phone=user.phone,
            email=uname,
            status="guest",
            address=user.address,
            workstatus=user.visa_status,
            notes=notes_text,
            moved_to_candidate=False,
            entry_date=datetime.utcnow(),
            last_modified=datetime.utcnow()
        )
        db.add(new_lead)

    existing_candidate = (
        db.query(CandidateORM)
        .execution_options(include_guests=True)
        .filter(func.lower(CandidateORM.email) == func.lower(uname))
        .first()
    )
    if not existing_candidate:
        from fapi.utils.candidate_utils import _get_default_batch_id
        db.add(
            CandidateORM(
                full_name=full_name or uname,
                enrolled_date=date.today(),
                email=uname,
                phone=user.phone,
                status="active",
                workstatus=user.visa_status,
                education=user.education,
                workexperience=user.experience,
                address=user.address,
                zip_code=user.zip,
                notes=notes_text,
                batchid=_get_default_batch_id(db),
                is_guest=True,
            )
        )

    db.commit()
