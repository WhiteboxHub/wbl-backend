import logging
from fastapi import APIRouter, BackgroundTasks, Depends, Request, HTTPException
from sqlalchemy.orm import Session
from fapi.db.database import SessionLocal, get_db
from fapi.db.schemas import UserRegistration
from fapi.utils.register_utils import create_user_and_lead
from fapi.utils.email_utils import send_email_to_user
from fapi.utils.auth_utils import md5_hash
from fapi.utils.recaptcha_utils import verify_recaptcha_token, ReCAPTCHAVerificationError
from fapi.auth import create_access_token, cache_set


router = APIRouter()
logger = logging.getLogger("wbl")


def _send_registration_emails_safe(user_email: str, user_name: str, user_phone: str) -> None:
    try:
        send_email_to_user(
            user_email=user_email,
            user_name=user_name,
            user_phone=user_phone,
        )
    except Exception as exc:
        logger.warning(f"Non-fatal registration email failure for {user_email}: {exc}")


@router.post("/signup")
async def register_user_api(
    request: Request,
    user: UserRegistration,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    # Verify reCAPTCHA token first
    try:
        recaptcha_result = await verify_recaptcha_token(user.recaptcha_token)
    except ReCAPTCHAVerificationError as e:
        raise HTTPException(status_code=400, detail=f"CAPTCHA verification failed: {str(e)}")
    
    user.uname = user.uname.lower().strip()
    user.passwd = md5_hash(user.passwd)

    created_user = create_user_and_lead(db, user)

    cache_set(created_user.uname, created_user)
    access_token = create_access_token(
        {
            "sub": created_user.uname,
            "team": created_user.team or "default_team",
            "role": "guest",
            "is_admin": False,
            "is_employee": False,
        }
    )

    background_tasks.add_task(
        _send_registration_emails_safe,
        user_email=user.uname,
        user_name=f"{user.firstname or ''} {user.lastname or ''}".strip(),
        user_phone=user.phone,
    )

    return {
        "message": "User registered successfully. Confirmation email sent to the user and admin.",
        "access_token": access_token,
        "token_type": "bearer",
        "role": "guest",
    }
