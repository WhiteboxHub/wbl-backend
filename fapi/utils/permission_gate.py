from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from fapi.db.database import get_db
from fapi.utils.auth_dependencies import get_current_user


ALLOWED_GET_PREFIXES = {
    "/api/course-content",
    "/api/session-types",
    "/api/sessions",
    "/api/materials",
    "/api/recordings",
    "/api/batches",
    "/api/referrals",
    "/api/candidate/placements",
    "/api/user_dashboard",
    "/api/candidates",
    "/api/interviews",
    "/api/session",
    "/api/recording",
    "/api/materials",
    "/api/course-contents",
    "/api/referrals",
    "/api/positions",
    "/api/weekly-workflow/eligible-candidates",
    "/api/automation-workflow",
    "/api/candidates/track-clicks-batch",
    "/api/setup",
}


ALLOWED_POST_PREFIXES = {
    "/api/candidates/track-clicks-batch",
    "/api/interviews",
    "/api/candidate/generate-prep-token",
    "/api/setup",
}

ALLOWED_PUT_PREFIXES = {
    "/api/interviews",
    "/api/candidates",
    "/api/setup",
}

ALLOWED_PATCH_PREFIXES = {
    "/api/candidates/interviews",
}

ALLOWED_DELETE_PREFIXES = {
    "/api/setup",
}

GUEST_ALLOWED_EXACT_GET_PATHS = {
    "/api/course-content",
    "/api/course-contents",
    "/api/batches",
    "/api/recording",
    "/api/materials",
    "/api/github-classroom-repos",
    "/api/user_dashboard",
    "/api/coderpad/llm-providers",
    "/api/llm/providers",
}

GUEST_ALLOWED_GET_PREFIXES = (
    "/api/course-content/",
    "/api/course-contents/",
    "/api/setup",
    "/api/coderpad/me/llm-keys",
    "/api/coderpad/me/openai-key-status",
    "/api/coderpad/me/openai-key-preview",
    "/api/coderpad/me/openai-key-reveal",
    "/api/aiprep/candidate/",
    "/api/aiprep/candidates/",
    "/api/aiprep/assessments",
    "/api/aiprep/assessment-types",
    "/api/aiprep/assessment_types",
    "/api/aiprep/llm-keys",
    "/api/aiprep/llm_keys",
    "/api/aiprep/resume-status",
    "/api/aiprep/resume_status",
    "/api/aiprep/media/chunk-status",
    "/aiprep/candidate/",
    "/aiprep/candidates/",
    "/aiprep/assessments",
    "/aiprep/assessment-types",
    "/aiprep/assessment_types",
    "/aiprep/llm-keys",
    "/aiprep/llm_keys",
    "/aiprep/resume-status",
    "/aiprep/resume_status",
    "/aiprep/media/chunk-status",
)

GUEST_ALLOWED_POST_PREFIXES = (
    "/api/setup/",
    "/api/coderpad/me/llm-keys",
    "/api/coderpad/me/openai-api-key",
    "/api/coderpad/me/finish-setup",
    "/api/llm/providers/",
    "/api/aiprep/candidates/",
    "/api/aiprep/candidate/assessments/",
    "/api/aiprep/assessments/",
    "/api/aiprep/media/upload",
    "/aiprep/candidates/",
    "/aiprep/candidate/assessments/",
    "/aiprep/assessments/",
    "/aiprep/media/upload",
)

GUEST_ALLOWED_PUT_PREFIXES = (
    "/api/setup/resume",
    "/api/coderpad/me/llm-keys",
    "/api/aiprep/candidates/",
    "/aiprep/candidates/",
)

GUEST_ALLOWED_PATCH_PREFIXES = (
    "/api/coderpad/me/llm-keys",
    "/api/aiprep/assessments/",
    "/aiprep/assessments/",
)

GUEST_ALLOWED_DELETE_PREFIXES = (
    "/api/setup/resume",
    "/api/setup/api-keys",
    "/api/coderpad/me/llm-keys",
)

GUEST_BLOCKED_AIPREP_PREFIXES = (
    "/api/aiprep/employee/",
    "/api/aiprep/media/storage-info",
    "/api/aiprep/questions",
    "/api/aiprep/audio-engine/",
    "/aiprep/employee/",
    "/aiprep/media/storage-info",
    "/aiprep/questions",
    "/aiprep/audio-engine/",
)


def _matches_prefix(path: str, prefixes: tuple[str, ...]) -> bool:
    for prefix in prefixes:
        if prefix.endswith("/"):
            if path.startswith(prefix):
                return True
        elif path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def _get_role_str(user) -> str:
    if not user:
        return ""
    role = getattr(user, "role", None)
    if hasattr(role, "value"):
        role = role.value
    return str(role).lower().strip() if role else ""


def _is_admin(user) -> bool:
    if not user:
        return False
    uname = (getattr(user, "uname", None) or getattr(user, "username", "") or "").lower()
    return (
        _get_role_str(user) == "admin"
        or getattr(user, "is_admin", False)
        or uname == "admin"
    )

def _is_employee(user) -> bool:
    if not user:
        return False
    return _get_role_str(user) == "employee" or getattr(user, "is_employee", False)


def _is_guest(user) -> bool:
    if not user:
        return False
    return _get_role_str(user) == "guest"

def get_optional_current_user(request: Request, db: Session = Depends(get_db)):
    """Resolve the user without turning unexpected backend failures into anonymous access.

    Missing/invalid credentials are handled by the permission gate as unauthenticated.
    Unexpected database or application errors must remain visible as server errors.
    """
    try:
        return get_current_user(request=request, credentials=None, db=db)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            return None
        raise


def block_guest_access(current_user=Depends(get_optional_current_user)):
    """Reject authenticated guest users on routers not guarded by enforce_access."""
    if _is_guest(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest users do not have permission to access this resource.",
        )
    return current_user

def enforce_access(request: Request, current_user=Depends(get_optional_current_user)):
    method = request.method.upper()
    path = request.url.path.rstrip("/")
    
    # 1. Truly public unauthenticated routes (no login required)
    if current_user is None:
        if (
            (method == "GET" and (path in ("/api/course-content", "/api/course-contents") or path.startswith(("/api/course-content/", "/api/course-contents/"))))
        ):
            return None
        
        # All other endpoints require authentication
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated"
        )

    # 2. Authenticated user authorization
    if _is_admin(current_user):
        return current_user

    if _is_employee(current_user):
        forbidden_prefixes = ["/api/employees", "/api/user", "/api/users"]
        if method in ["POST", "PUT", "DELETE", "PATCH"]:
            if any(path == prefix or path.startswith(prefix + "/") for prefix in forbidden_prefixes):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Employees do not have permission to modify this resource."
                )
        return current_user

    if _is_guest(current_user):
        if _matches_prefix(path, GUEST_BLOCKED_AIPREP_PREFIXES):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Guest users do not have permission to access this resource."
            )
        if method in ("GET", "HEAD") and (
            path in GUEST_ALLOWED_EXACT_GET_PATHS
            or _matches_prefix(path, GUEST_ALLOWED_GET_PREFIXES)
        ):
            return current_user
        if method == "POST" and _matches_prefix(path, GUEST_ALLOWED_POST_PREFIXES):
            return current_user
        if method == "PUT" and _matches_prefix(path, GUEST_ALLOWED_PUT_PREFIXES):
            return current_user
        if method == "PATCH" and _matches_prefix(path, GUEST_ALLOWED_PATCH_PREFIXES):
            return current_user
        if method == "DELETE" and _matches_prefix(path, GUEST_ALLOWED_DELETE_PREFIXES):
            return current_user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest users do not have permission to access this resource."
        )

    # Authenticated learners may use CoderPad and AI Prep Tool.
    if path in ("/api/coderpad", "/api/aiprep", "/aiprep") or path.startswith(("/api/coderpad/", "/api/aiprep/", "/aiprep/")):
        return current_user

    if method == "GET":
        for prefix in ALLOWED_GET_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                return current_user

    if method == "POST":
        for prefix in ALLOWED_POST_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                return current_user

    if method == "PUT":
        for prefix in ALLOWED_PUT_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                return current_user

    if method == "PATCH":
        for prefix in ALLOWED_PATCH_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                return current_user

    if method == "DELETE":
        for prefix in ALLOWED_DELETE_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                return current_user

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to access this resource."
    )



