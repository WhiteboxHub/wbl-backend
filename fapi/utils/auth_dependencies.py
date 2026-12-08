import os
import secrets
import logging
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from jose import jwt, JWTError

from fapi.db.database import get_db
from fapi.db.models import AuthUserORM

logger = logging.getLogger("wbl")
security = HTTPBearer(auto_error=False)

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")


def decode_token(token: str):
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
):
    token = None

    if credentials and credentials.credentials:
        token = credentials.credentials
    else:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ")[1]

    if not token:
        token = (
            request.cookies.get("token")
            or request.cookies.get("access_token")
            or request.query_params.get("token")
            or request.query_params.get("access_token")
        )

    if not token:
        internal_secret = request.headers.get("X-Internal-Secret")
        configured_secret = os.getenv("INTERNAL_WORKFLOW_SECRET")
        if (
            configured_secret
            and internal_secret
            and secrets.compare_digest(str(internal_secret), str(configured_secret))
        ):
            class DummyInternalUser:
                id = 0
                uname = "scheduler_worker"
                role = "admin"
                is_admin = True
                is_employee = True
            return DummyInternalUser()
            
        # Check bypass early if token is absent or invalid
        path = request.url.path.rstrip("/")
        is_public = request.method.upper() == "GET" and (path == "/api/course-content" or path.startswith("/api/course-content/") or path == "/api/course-contents" or path.startswith("/api/course-contents/"))

        if not token:
            if is_public:
                return None
            raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        payload = decode_token(token)
    except Exception:
        if 'is_public' not in locals():
            path = request.url.path.rstrip("/")
            is_public = request.method.upper() == "GET" and (path == "/api/course-content" or path.startswith("/api/course-content/") or path == "/api/course-contents" or path.startswith("/api/course-contents/"))
        if is_public:
            return None
        raise HTTPException(status_code=401, detail="Invalid token payload")
    user_id_or_name = payload.get("sub") or payload.get("user_id")

    if not user_id_or_name:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    # fetch AuthUser by ID or uname
    user = None
    try:
        user = db.query(AuthUserORM).filter(AuthUserORM.id == int(user_id_or_name)).first()
    except ValueError:
        user = db.query(AuthUserORM).filter(AuthUserORM.uname == str(user_id_or_name)).first()

    if not user:
        raise HTTPException(status_code=401, detail="User not found")

    # Resolve authoritative role from DB (so live role upgrades take effect without re-login),
    # falling back to JWT claims only when DB role is unset or for admin-elevated employees.
    db_role = getattr(user, "role", None)
    if hasattr(db_role, "value"):
        db_role = db_role.value
    db_role_str = str(db_role).lower().strip() if db_role else ""
    uname_lower = (getattr(user, "uname", "") or "").lower().strip()

    if uname_lower == "admin" or db_role_str == "admin":
        effective_role = "admin"
        is_admin = True
        is_employee = True
    elif db_role_str == "employee":
        elevated_admin = bool(payload.get("is_admin", False) or payload.get("role") == "admin")
        effective_role = "admin" if elevated_admin else "employee"
        is_admin = elevated_admin
        is_employee = True
    elif db_role_str in ("candidate", "guest"):
        effective_role = db_role_str
        is_admin = False
        is_employee = False
    else:
        effective_role = payload.get("role")
        is_admin = bool(payload.get("is_admin", False))
        is_employee = bool(payload.get("is_employee", False))

    for attr, val in (("role", effective_role), ("is_admin", is_admin), ("is_employee", is_employee)):
        try:
            setattr(user, attr, val)
        except Exception:
            pass

    return user
User = AuthUserORM


def admin_required(current_user=Depends(get_current_user)):
    uname = (getattr(current_user, "uname", "") or "").lower()

    if (
        getattr(current_user, "role", None) == "admin"
        or getattr(current_user, "is_admin", False)
        or uname == "admin"
    ):
        return current_user

    raise HTTPException(status_code=403, detail="Admin privileges required")


def staff_or_admin_required(current_user=Depends(get_current_user)):
    """Admin, or employee (JWT is_employee), for CoderPad authoring and similar internal tools."""
    uname = (getattr(current_user, "uname", "") or "").lower()
    if (
        getattr(current_user, "role", None) == "admin"
        or getattr(current_user, "is_admin", False)
        or getattr(current_user, "is_employee", False)
        or uname == "admin"
    ):
        return current_user
    raise HTTPException(status_code=403, detail="Staff privileges required")


def check_modify_permission(request: Request, current_user=Depends(get_current_user)):
    modifying_methods = {"POST", "PUT", "PATCH", "DELETE"}
    method = request.method.upper()

    uname = (getattr(current_user, "uname", "") or "").lower()
    is_admin = (
        getattr(current_user, "role", None) == "admin"
        or getattr(current_user, "is_admin", False)
        or uname == "admin"
    )

    logger.info(
        "check_modify_permission invoked -> user_id=%s uname=%s role=%s is_admin=%s method=%s",
        getattr(current_user, "id", None),
        uname,
        getattr(current_user, "role", None),
        getattr(current_user, "is_admin", None),
        method,
    )

    if method in modifying_methods and not is_admin:
        raise HTTPException(
            status_code=403,
            detail=f"Only admin users are allowed to perform {method} requests."
        )

    return True


def require_admin(current_user=Depends(get_current_user)):
    uname = (getattr(current_user, "uname", "") or "").lower()

    if getattr(current_user, "role", None) == "admin" or getattr(current_user, "is_admin", False) or uname == "admin":
        return current_user

    raise HTTPException(status_code=403, detail="only admins can access")


