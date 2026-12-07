"""
test_role_access.py
====================
Verifies that the permission_gate correctly blocks non-admin
users from admin-only routes, and allows admins through.
Strategy:
  - We create two users in the in-memory test DB (from conftest):
      1. A regular candidate-linked user (no role → gets 403 on admin routes)
      2. An admin user (role="admin" → passes through)
  - We forge valid JWTs for each using the same SECRET_KEY conftest injects.
  - We hit a sample of known admin-only routes and assert:
      * candidate → 403 (or 422 if a body is required, which also means auth passed)
      * admin     → NOT 401 or 403
"""

import pytest
from jose import jwt
from datetime import datetime, timedelta, timezone, date
from fapi.db.models import AuthUserORM
import os
import uuid

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SECRET_KEY = os.environ["SECRET_KEY"]
ALGORITHM = os.environ.get("ALGORITHM", "HS256")


def _make_token(
    user_id: int, uname: str, role: str = "", is_admin: bool = False
) -> str:
    """Forge a JWT token using the same secret conftest injects."""
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": str(user_id),
        "uname": uname,
        "role": role,
        "is_admin": is_admin,
        "exp": now + timedelta(hours=1),
        "iat": now,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _auth_headers(token: str) -> dict:
    return {"authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Fixtures: seed two users into the in-memory DB
# ---------------------------------------------------------------------------


@pytest.fixture
def candidate_user(db_session):
    """a regular (non admin) authuser with no role"""
    unique_id = uuid.uuid4().hex[:8]
    user = AuthUserORM(
        uname=f"candidate_{unique_id}@example.com",
        passwd="hashed_password",  # pragma: allowlist secret
        status="active",
        role=None,
        enddate=date(1990, 1, 1),
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def admin_user(db_session):
    """An admin AuthUser with role='admin'."""
    unique_id = uuid.uuid4().hex[:8]
    user = AuthUserORM(
        uname=f"admin_{unique_id}@example.com",
        passwd="hashed_password",  # pragma: allowlist secret
        status="active",
        role="admin",
        enddate=date(1990, 1, 1),
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


# ---------------------------------------------------------------------------
# The actual tests
# ---------------------------------------------------------------------------
# A sample of routes that go through enforce_access and are NOT in
# the ALLOWED_*_PREFIXES for non-admin users.

ADMIN_ONLY_GET_ROUTES = [
    "/api/leads",
    "/api/vendors",
    "/api/employees",
    "/api/job-types",
    "/api/companies",
]
ADMIN_ONLY_POST_ROUTES = [
    "/api/leads",
    "/api/vendors",
]


class TestcandidateBlockedOnAdminRoutes:
    """Non-admin users must receive 403 on admin-only routes."""

    def test_candidate_blocked_on_get_routes(self, client, candidate_user):
        token = _make_token(
            candidate_user.id, candidate_user.uname, role="candidate", is_admin=False
        )
        headers = _auth_headers(token)

        for route in ADMIN_ONLY_GET_ROUTES:
            response = client.get(route, headers=headers)
            assert (
                response.status_code == 403
            ), f"Expected 403 on GET {route} for candidate, got {response.status_code}"

    def test_candidate_blocked_on_post_routes(self, client, candidate_user):
        token = _make_token(
            candidate_user.id, candidate_user.uname, role="candidate", is_admin=False
        )
        headers = _auth_headers(token)

        for route in ADMIN_ONLY_POST_ROUTES:
            response = client.post(route, json={}, headers=headers)
            assert (
                response.status_code == 403
            ), f"Expected 403 on POST {route} for candidate, got {response.status_code}"


class TestAdminPassesThroughGate:
    """Admin users must NOT receive 401 or 403 on those same routes."""

    def test_admin_not_blocked_on_get_routes(self, client, admin_user):
        token = _make_token(
            admin_user.id, admin_user.uname, role="admin", is_admin=True
        )
        headers = _auth_headers(token)

        for route in ADMIN_ONLY_GET_ROUTES:
            response = client.get(route, headers=headers)
            assert response.status_code not in [
                401,
                403,
            ], f"Admin should not be blocked on GET {route}, got {response.status_code}"

    def test_admin_not_blocked_on_post_routes(self, client, admin_user):
        token = _make_token(
            admin_user.id, admin_user.uname, role="admin", is_admin=True
        )
        headers = _auth_headers(token)

        for route in ADMIN_ONLY_POST_ROUTES:
            response = client.post(route, json={}, headers=headers)
            assert response.status_code not in [
                401,
                403,
            ], f"Admin should not be blocked on POST {route}, got {response.status_code}"


@pytest.fixture
def guest_user(db_session):
    """An active AuthUser with role='guest'."""
    unique_id = uuid.uuid4().hex[:8]
    user = AuthUserORM(
        uname=f"guest_{unique_id}@example.com",
        passwd="hashed_password",  # pragma: allowlist secret
        status="active",
        role="guest",
        enddate=date(1990, 1, 1),
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


GUEST_ALLOWED_GET_ROUTES = [
    "/api/course-content",
    "/api/course-contents",
    "/api/batches?course=ML",
    "/api/recording?course=ML&batchid=99999",
    "/api/materials?course=ML&search=Presentations",
    "/api/materials?course=ML&search=Git%20Repo's",
    "/api/github-classroom-repos?course=ML",
    "/api/user_dashboard",
    "/api/setup/me",
    "/api/setup/setup-status",
    "/api/coderpad/me/llm-keys",
    "/api/aiprep/candidates/me/assessments",
    "/api/aiprep/candidates/me/assessment-readiness-precheck",
]

GUEST_FORBIDDEN_GET_ROUTES = [
    "/api/batches/metrics",
    "/api/recordings",
    "/api/session-types",
    "/api/sessions?course_name=ML&session_type=Group+Mock",
    "/api/session",
    "/api/materials?course=ML&search=Cheatsheets",
    "/api/materials?course=ML&search=Study+Guides",
    "/api/materials?course=ML&search=Questions",
    "/api/materials?course=ML&search=Books",
    "/api/materials?course=ML&search=Must+Watch",
    "/api/materials?course=ML&search=Newsletters",
    "/api/materials?course=ML&search=Interactive+Visual+Explainers",
    "/api/candidates",
    "/api/candidates/1/dashboard/overview",
    "/api/candidates/1/test-basic",
    "/api/interviews",
    "/api/positions/",
    "/api/coderpad/snippets",
    "/api/internal-documents/",
    "/api/leads",
    "/api/employees",
    "/api/aiprep/media/storage-info",
]

GUEST_FORBIDDEN_WRITE_ROUTES = [
    ("POST", "/api/interviews"),
    ("POST", "/api/referrals"),
    ("POST", "/api/coderpad/snippets"),
    ("PUT", "/api/candidates/1"),
    ("POST", "/api/candidates/1/marketing/upload-resume"),
]


class TestGuestAccessControl:
    """Guest users can read Class recordings & Presentations only, and auto-upgrade when promoted."""

    def test_guest_allowed_resources_pass_gate(self, client, guest_user):
        token = _make_token(guest_user.id, guest_user.uname, role="guest", is_admin=False)
        headers = _auth_headers(token)

        for route in GUEST_ALLOWED_GET_ROUTES:
            response = client.get(route, headers=headers)
            assert response.status_code not in (
                401,
                403,
            ), f"Guest should be allowed on GET {route}, got {response.status_code}"

    def test_guest_blocked_on_restricted_get_routes(self, client, guest_user):
        token = _make_token(guest_user.id, guest_user.uname, role="guest", is_admin=False)
        headers = _auth_headers(token)

        for route in GUEST_FORBIDDEN_GET_ROUTES:
            response = client.get(route, headers=headers)
            assert (
                response.status_code == 403
            ), f"Expected 403 on GET {route} for guest, got {response.status_code}"

    def test_guest_blocked_on_write_routes(self, client, guest_user):
        token = _make_token(guest_user.id, guest_user.uname, role="guest", is_admin=False)
        headers = _auth_headers(token)

        for method, route in GUEST_FORBIDDEN_WRITE_ROUTES:
            response = client.request(method, route, json={}, headers=headers)
            assert (
                response.status_code == 403
            ), f"Expected 403 on {method} {route} for guest, got {response.status_code}"

    def test_guest_upgrade_to_candidate_and_employee_without_relogin(self, client, guest_user, db_session):
        """
        Even with an existing Guest JWT, upgrading authuser.role in DB immediately
        grants Candidate/Employee access without requiring logout/login.
        """
        from fapi.auth import create_access_token

        guest_token = create_access_token(
            {"sub": guest_user.uname, "role": "guest", "is_admin": False, "is_employee": False}
        )
        headers = _auth_headers(guest_token)

        # Initially blocked as guest
        assert client.get("/api/materials?course=ML&search=Cheatsheets", headers=headers).status_code == 403
        assert client.get("/api/recordings", headers=headers).status_code == 403

        # Admin upgrades user to candidate in DB
        guest_user.role = "candidate"
        db_session.commit()

        assert client.get("/api/user_role", headers=headers).json()["role"] == "candidate"
        assert client.get("/api/materials?course=ML&search=Cheatsheets", headers=headers).status_code not in (401, 403)
        assert client.get("/api/recordings", headers=headers).status_code not in (401, 403)
        # Still blocked from admin-only routes
        assert client.get("/api/leads", headers=headers).status_code == 403

        # Admin upgrades user to employee in DB
        guest_user.role = "employee"
        db_session.commit()

        assert client.get("/api/user_role", headers=headers).json()["role"] == "employee"
        assert client.get("/api/leads", headers=headers).status_code not in (401, 403)

    def test_guest_recordings_2025_05_and_kumar_only(self, client, guest_user, db_session):
        from datetime import date
        from fapi.db.models import Batch, Course, CourseSubject, Recording, RecordingBatch, Subject

        course_ml = db_session.query(Course).filter(Course.alias == "ML").first()
        if not course_ml:
            course_ml = Course(name="Machine Learning", alias="ML")
            db_session.add(course_ml)
            db_session.flush()
        subj_py = db_session.query(Subject).filter(Subject.id == 59).first()
        if not subj_py:
            subj_py = Subject(id=59, name="Python", description="Python Programming")
            db_session.add(subj_py)
            db_session.flush()
        cs_ml = (
            db_session.query(CourseSubject)
            .filter(CourseSubject.course_id == course_ml.id, CourseSubject.subject_id == subj_py.id)
            .first()
        )
        if not cs_ml:
            db_session.add(CourseSubject(course_id=course_ml.id, subject_id=subj_py.id))
            db_session.flush()
        b_allowed = Batch(batchname="2025-05", subject="ML", courseid=course_ml.id, startdate=date(2025, 5, 1))
        b_other = Batch(batchname="2026-01", subject="ML", courseid=course_ml.id, startdate=date(2026, 1, 1))
        db_session.add_all([b_allowed, b_other])
        db_session.flush()

        r1 = Recording(
            description="Class_2025-05-19_Kumar_Intro.mp4",
            type="class",
            classdate=date(2025, 5, 19),
            link="https://www.youtube.com/watch?v=vid1",
            videoid="vid1",
            subject="Python",
            new_subject_id=59,
            filename="Class_2025-05-19_Kumar_Intro.mp4",
        )
        r2 = Recording(
            description="Class_2025-08-25_Syed_Agentic.wmv",
            type="class",
            classdate=date(2025, 8, 25),
            link="https://www.youtube.com/watch?v=vid2",
            videoid="vid2",
            subject="GenAI",
            new_subject_id=59,
            filename="Class_2025-08-25_Syed_Agentic.wmv",
        )
        r3 = Recording(
            description="Class_2026-01-05_OtherBatch.mp4",
            type="class",
            classdate=date(2026, 1, 5),
            link="https://www.youtube.com/watch?v=vid3",
            videoid="vid3",
            subject="Python",
            new_subject_id=59,
            filename="Class_2026-01-05_OtherBatch.mp4",
        )
        db_session.add_all([r1, r2, r3])
        db_session.flush()

        db_session.add_all([
            RecordingBatch(recording_id=r1.id, batch_id=b_allowed.batchid),
            RecordingBatch(recording_id=r2.id, batch_id=b_allowed.batchid),
            RecordingBatch(recording_id=r3.id, batch_id=b_other.batchid),
        ])
        db_session.commit()

        token = _make_token(guest_user.id, guest_user.uname, role="guest", is_admin=False)
        headers = _auth_headers(token)

        batches_resp = client.get("/api/batches?course=ML", headers=headers)
        assert batches_resp.status_code == 200
        batch_names = [b["batchname"] for b in batches_resp.json()]
        assert batch_names == ["2025-05"]

        rec_2025 = client.get(f"/api/recording?course=ML&batchid={b_allowed.batchid}", headers=headers)
        assert rec_2025.status_code == 200
        descriptions = {r["description"] for r in rec_2025.json()["batch_recordings"]}
        assert "Class_2025-05-19_Kumar_Intro.mp4" in descriptions
        assert "Class_2025-08-25_Syed_Agentic.wmv" in descriptions

        rec_kumar = client.get("/api/recording?course=ML&batchid=99999", headers=headers)
        assert rec_kumar.status_code == 200
        kumar_descs = [r["description"] for r in rec_kumar.json()["batch_recordings"]]
        assert "Class_2025-05-19_Kumar_Intro.mp4" in kumar_descs
        assert "Class_2025-08-25_Syed_Agentic.wmv" not in kumar_descs

        rec_forbidden = client.get(f"/api/recording?course=ML&batchid={b_other.batchid}", headers=headers)
        assert rec_forbidden.status_code == 403

    def test_guest_resume_llm_aiprep_isolation(self, client, guest_user, db_session):
        import io
        from datetime import date
        from docx import Document
        from fapi.db.models import AuthUserORM, CandidateORM, GuestResumeORM

        # Create second guest user to test strict cross-user ownership
        other_guest = AuthUserORM(
            uname="guest_two@example.com",
            passwd="hashedpassword",
            fullname="Second Guest",
            status="active",
            role="guest",
            enddate=date(1990, 1, 1),
        )
        db_session.add(other_guest)
        db_session.commit()
        db_session.refresh(other_guest)

        g1_headers = _auth_headers(_make_token(guest_user.id, guest_user.uname, role="guest", is_admin=False))
        g2_headers = _auth_headers(_make_token(other_guest.id, other_guest.uname, role="guest", is_admin=False))

        # Verify no CandidateORM exists for Guest 1
        assert db_session.query(CandidateORM).filter(CandidateORM.email == guest_user.uname).first() is None

        # Create real DOCX in memory for Guest 1 without any LLM API key configured
        buf = io.BytesIO()
        doc = Document()
        doc.add_paragraph("Jordan Taylor")
        doc.add_paragraph("jordan.taylor@example.com | 555-0199")
        doc.add_paragraph("Summary")
        doc.add_paragraph("Backend Python engineer building FastAPI microservices.")
        doc.add_paragraph("Skills")
        doc.add_paragraph("Python, FastAPI, MySQL")
        doc.save(buf)
        buf.seek(0)

        upload_resp = client.post(
            "/api/setup/resume",
            headers=g1_headers,
            files={"file": ("jordan_resume.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert upload_resp.status_code == 201, upload_resp.text
        uploaded_json = upload_resp.json()["resume_json"]
        assert uploaded_json["basics"]["name"] == "Jordan Taylor"
        assert "FastAPI" in uploaded_json["basics"]["summary"]
        assert db_session.query(CandidateORM).filter(CandidateORM.email == guest_user.uname).first() is None
        assert db_session.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == guest_user.id).first() is not None

        # Unsupported binary .doc fails cleanly with 400 (does not pretend success)
        bad_doc = client.post(
            "/api/setup/resume",
            headers=g1_headers,
            files={"file": ("legacy.doc", b"\xd0\xcf\x11\xe0dummy_binary_doc", "application/msword")},
        )
        # Note: on macOS textutil may or may not parse arbitrary bytes; invalid binary must raise 400
        assert bad_doc.status_code == 400

        # Guest 2 cannot view or access Guest 1's session/summary or AI Prep readiness
        assert client.get(f"/api/setup/summary?session_id=guest-{guest_user.id}", headers=g2_headers).status_code == 403
        assert client.get("/api/setup/resume", headers=g2_headers).status_code == 404
        assert client.get(f"/api/aiprep/candidates/{guest_user.id}/assessment-readiness-precheck", headers=g2_headers).status_code == 403
        assert client.get("/api/aiprep/candidates/1/assessments", headers=g1_headers).status_code == 403

        # Guest 1 readiness reflects uploaded resume and missing LLM key accurately
        pre_resp = client.get("/api/aiprep/candidates/me/assessment-readiness-precheck", headers=g1_headers)
        assert pre_resp.status_code == 200, pre_resp.text
        pre_data = pre_resp.json()
        assert pre_data["resume_check"]["has_resume"] is True
        assert pre_data["llm_check"]["is_configured"] is False
        assert pre_data["action_required"] == "my-llm-setup"

        # Edit JSON persists cleanly and stays isolated to Guest 1
        edit_resp = client.put(
            "/api/setup/resume",
            headers=g1_headers,
            json={
                "resume_json": {
                    "basics": {
                        "name": "Jordan Taylor Edited",
                        "email": "jordan.taylor@example.com",
                        "summary": "Edited FastAPI summary",
                    },
                    "work": uploaded_json.get("work", []),
                    "education": uploaded_json.get("education", []),
                    "skills": uploaded_json.get("skills", []),
                },
                "file_name": "jordan_resume.docx",
            },
        )
        assert edit_resp.status_code == 200, edit_resp.text
        fetched_g1 = client.get("/api/setup/resume", headers=g1_headers)
        assert fetched_g1.status_code == 200
        assert fetched_g1.json()["resume_json"]["basics"]["name"] == "Jordan Taylor Edited"

        # Guest 1 can delete their stored resume and DB row is actually removed
        del_resp = client.delete("/api/setup/resume", headers=g1_headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True
        assert db_session.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == guest_user.id).first() is None

    def test_admin_guest_to_candidate_upgrade_creates_linked_candidate_and_preserves_assets(
        self, client, admin_user, guest_user, db_session
    ):
        """
        Admin upgrading a Guest -> Candidate must create/link CandidateORM without fake PII,
        auto-mark enrollment completed using real Guest fields/notes, sync LeadORM, migrate
        LLM keys / resume / AI Prep assessments, and work with the existing Guest JWT.
        """
        import uuid
        from datetime import datetime, timedelta, timezone
        from jose import jwt
        from sqlalchemy import func
        from fapi.core.config import ALGORITHM, SECRET_KEY
        from fapi.ai_prep.models import AiPrepAssessmentORM
        from fapi.db.models import (
            Batch,
            CandidateLlmApiKeyORM,
            CandidateORM,
            GuestLlmApiKeyORM,
            GuestResumeORM,
            LeadORM,
        )

        # Populate realistic guest metadata + lead + assets before promotion
        guest_user.fullname = "Guest Upgrade User"
        guest_user.phone = "555-010-2030"
        guest_user.address = "100 Main St"
        guest_user.zip = "95054"
        guest_user.visa_status = "H1B"
        guest_user.notes = "Experience: IT; Education: Bachelor's Degree"
        db_session.commit()
        db_session.refresh(guest_user)

        batch = Batch(batchname="QA Batch", subject="ML")
        db_session.add(batch)

        lead = LeadORM(
            full_name="Guest Upgrade User",
            email=guest_user.uname.upper(),
            phone="555-010-2030",
            status="Open",
            moved_to_candidate=False,
        )
        db_session.add(lead)

        guest_key = GuestLlmApiKeyORM(
            authuser_id=guest_user.id,
            provider_name="openai",
            api_key="sk-guest-upgrade-key",  # pragma: allowlist secret
            model_name="gpt-4o-mini",
            is_default=True,
            status="active",
        )
        db_session.add(guest_key)

        guest_resume = GuestResumeORM(
            authuser_id=guest_user.id,
            resume_filename="guest_upgrade_resume.docx",
            resume_json={
                "basics": {
                    "name": "Guest Upgrade User",
                    "email": guest_user.uname,
                    "summary": "Backend engineer",
                }
            },
        )
        db_session.add(guest_resume)

        guest_assessment = AiPrepAssessmentORM(
            assessment_uuid=str(uuid.uuid4()),
            candidate_id=-guest_user.id,
            assessment_type="INTRO",
            media_type="VIDEO",
            status="COMPLETED",
        )
        db_session.add(guest_assessment)
        db_session.commit()

        # Issue an existing Guest JWT before upgrade (matching /api/login token structure: sub=uname)
        guest_token = jwt.encode(
            {
                "sub": guest_user.uname,
                "user_id": guest_user.id,
                "role": "guest",
                "is_admin": False,
                "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
            },
            SECRET_KEY,
            algorithm=ALGORITHM,
        )
        existing_guest_headers = _auth_headers(guest_token)
        admin_headers = _auth_headers(
            jwt.encode(
                {
                    "sub": admin_user.uname,
                    "user_id": admin_user.id,
                    "role": "admin",
                    "is_admin": True,
                    "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
                },
                SECRET_KEY,
                algorithm=ALGORITHM,
            )
        )

        upgrade_resp = client.put(
            f"/api/user/{guest_user.id}",
            headers=admin_headers,
            json={"role": "candidate"},
        )
        assert upgrade_resp.status_code == 200, upgrade_resp.text

        db_session.expire_all()
        candidate = (
            db_session.query(CandidateORM)
            .filter(func.lower(CandidateORM.email) == guest_user.uname.lower())
            .first()
        )
        assert candidate is not None
        assert candidate.agreement == "Y"
        assert candidate.enrollment_status == "completed"
        assert candidate.education == "Bachelor's Degree"
        assert candidate.workexperience == "IT"
        assert candidate.address == "100 Main St"
        assert candidate.zip_code == "95054"
        assert candidate.dob is None
        assert candidate.emergcontactname is None

        refreshed_lead = db_session.query(LeadORM).filter(LeadORM.id == lead.id).first()
        assert refreshed_lead.moved_to_candidate is True

        migrated_keys = (
            db_session.query(CandidateLlmApiKeyORM)
            .filter(CandidateLlmApiKeyORM.candidate_id == candidate.id)
            .all()
        )
        assert any(k.api_key == "sk-guest-upgrade-key" for k in migrated_keys)

        migrated_assessment = (
            db_session.query(AiPrepAssessmentORM)
            .filter(AiPrepAssessmentORM.assessment_uuid == guest_assessment.assessment_uuid)
            .first()
        )
        assert migrated_assessment is not None
        assert migrated_assessment.candidate_id == candidate.id

        # Same pre-upgrade Guest JWT works seamlessly without logout/re-login
        role_resp = client.get("/api/user_role", headers=existing_guest_headers)
        assert role_resp.status_code == 200, role_resp.text
        assert role_resp.json()["role"] == "candidate"

        dash_resp = client.get("/api/user_dashboard", headers=existing_guest_headers)
        assert dash_resp.status_code == 200, dash_resp.text
        assert dash_resp.json()["candidate_id"] == candidate.id

        profile_resp = client.get(f"/api/candidates/{candidate.id}/profile", headers=existing_guest_headers)
        assert profile_resp.status_code == 200, profile_resp.text
        profile_data = profile_resp.json()
        assert profile_data["enrollment"]["agreement"] == "Y"
        assert profile_data["enrollment"]["enrollment_status"] == "completed"

        setup_resp = client.post(
            "/api/setup/init-and-summary",
            headers=existing_guest_headers,
            json={"prep_token": f"guest-{guest_user.id}", "candidate_email": guest_user.uname},
        )
        assert setup_resp.status_code == 200, setup_resp.text

        summary_resp = client.get(
            f"/api/setup/summary?session_id=guest-{guest_user.id}",
            headers=existing_guest_headers,
        )
        assert summary_resp.status_code == 200, summary_resp.text
        assert summary_resp.json()["candidate_email"] == guest_user.uname

        coderpad_resp = client.get("/api/coderpad/questions", headers=existing_guest_headers)
        assert coderpad_resp.status_code == 200, coderpad_resp.text

