"""Tests for Guest & Candidate mode resume parsing with OpenRouter (Free) and OpenAI (Paid)."""
import asyncio
import io
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("ENV", "test")

from fapi.ai_prep.clients import llm_client
from fapi.db.database import get_db
from fapi.db.models import AuthUserORM, CandidateMarketingORM
from fapi.main import app
from fapi.utils import aiprep_setup_utils, candidate_dashboard_utils
from fapi.utils.auth_dependencies import get_current_user
from fapi.utils.permission_gate import enforce_access


def _make_key_row(
    *,
    key_id: int = 1,
    provider_name: str = "OpenRouter",
    api_key: str = "enc:sk-or-v1-test",
    model_name: str = "nvidia/nemotron-3.5-super-vl:free",
    status: str = "active",
    is_default: bool = True,
):
    row = MagicMock()
    row.id = key_id
    row.provider_name = provider_name
    row.api_key = api_key
    row.model_name = model_name
    row.status = status
    row.is_default = is_default
    return row


def _mock_db_with_keys(keys):
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.all.return_value = keys
    return db


def test_guest_mode_setup_resume_openrouter_free_and_openai_paid():
    """Guest mode uses POST /api/setup/resume with either OpenRouter Free or OpenAI Paid key."""
    guest_user = AuthUserORM(id=101, uname="guest@example.com", fullname="Guest User", role="guest")
    sample_resume = {
        "basics": {"name": "Guest Candidate", "email": "guest@example.com"},
        "work": [],
        "education": [],
        "skills": [{"name": "Python", "keywords": ["FastAPI"]}],
    }
    ok_resp = ({"choices": [{"message": {"content": f"```json\n{json.dumps(sample_resume)}\n```"}}]}, {})

    cases = [
        ("OpenRouter", "sk-or-v1-guest-free", "fish-audio/transcribe-2-pro:free", "openrouter", "https://openrouter.ai/api/v1/chat/completions", "nvidia/nemotron-3.5-super-vl:free"),
        ("OpenAI", "sk-proj-guest-paid", "gpt-4o", "openai", "https://api.openai.com/v1/chat/completions", "gpt-4o"),
    ]

    for prov_name, raw_key, stored_model, expected_prov, expected_url, expected_model in cases:
        db = _mock_db_with_keys([_make_key_row(provider_name=prov_name, api_key=f"enc:{raw_key}", model_name=stored_model)])
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: guest_user
        app.dependency_overrides[enforce_access] = lambda: guest_user
        try:
            client = TestClient(app)
            with patch.object(aiprep_setup_utils, "_get_candidate_id", return_value=501), \
                 patch.object(aiprep_setup_utils, "parse_resume", return_value="Guest Candidate Python FastAPI"), \
                 patch.object(aiprep_setup_utils, "_save_candidate_resume_json", side_effect=lambda _d, _cid, r: r), \
                 patch("fapi.utils.encryption_utils.decrypt_api_key", return_value=raw_key), \
                 patch("fapi.ai_prep.clients.llm_client._execute_http_post", new_callable=AsyncMock, return_value=ok_resp) as mock_post, \
                 patch.object(aiprep_setup_utils, "extract_latest_company_bg"):
                resp = client.post(
                    "/api/setup/resume",
                    files={"file": ("resume.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
                )

            assert resp.status_code == 201, resp.text
            assert resp.json()["resume_json"]["basics"]["name"] == "Guest Candidate"
            call_kwargs = mock_post.call_args.kwargs
            assert call_kwargs["provider"] == expected_prov
            assert call_kwargs["url"] == expected_url
            assert call_kwargs["payload"]["model"] == expected_model
            assert call_kwargs["headers"]["Authorization"] == f"Bearer {raw_key}"
            if expected_prov == "openrouter":
                assert call_kwargs["payload"]["reasoning"] == {"enabled": False}
        finally:
            app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "prov_name,raw_key,stored_model,expected_prov,expected_url,expected_model",
    [
        ("OpenRouter", "sk-or-v1-cand-free", "", "openrouter", "https://openrouter.ai/api/v1/chat/completions", "nvidia/nemotron-3.5-super-vl:free"),
        ("OpenAI", "sk-proj-cand-paid", "gpt-4o", "openai", "https://api.openai.com/v1/chat/completions", "gpt-4o"),
    ],
)
def test_candidate_mode_marketing_upload_resume_openrouter_and_openai(
    prov_name, raw_key, stored_model, expected_prov, expected_url, expected_model
):
    """Candidate mode uses upload_candidate_resume -> await process_resume_parsing."""
    marketing_record = MagicMock(spec=CandidateMarketingORM)
    marketing_record.id = 88
    marketing_record.candidate_id = 301

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = marketing_record
    db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
        _make_key_row(provider_name=prov_name, api_key=f"enc:{raw_key}", model_name=stored_model)
    ]

    upload_file = MagicMock()
    upload_file.filename = "candidate_resume.pdf"
    upload_file.read = AsyncMock(return_value=b"%PDF-1.4 candidate")

    ok_resp = ({"choices": [{"message": {"content": '{"basics": {"name": "Regular Candidate"}}'}}]}, {})

    with patch.object(aiprep_setup_utils, "parse_resume", return_value="Regular Candidate experience"), \
         patch("fapi.utils.encryption_utils.decrypt_api_key", return_value=raw_key), \
         patch("fapi.ai_prep.clients.llm_client._execute_http_post", new_callable=AsyncMock, return_value=ok_resp) as mock_post, \
         patch.object(aiprep_setup_utils, "extract_latest_company_bg"):
        result = asyncio.run(candidate_dashboard_utils.upload_candidate_resume(db=db, candidate_id=301, file=upload_file))

    assert result["candidate_json"]["basics"]["name"] == "Regular Candidate"
    assert marketing_record.candidate_json["basics"]["name"] == "Regular Candidate"
    call_kwargs = mock_post.call_args.kwargs
    assert call_kwargs["provider"] == expected_prov
    assert call_kwargs["url"] == expected_url
    assert call_kwargs["payload"]["model"] == expected_model


def test_process_resume_parsing_prioritizes_active_keys_over_invalid_default():
    invalid_default = _make_key_row(
        key_id=1, provider_name="OpenAI", api_key="enc:bad", model_name="gpt-4o", status="invalid", is_default=True
    )
    active_backup = _make_key_row(
        key_id=2, provider_name="OpenRouter", api_key="enc:good", model_name="", status="active", is_default=False
    )
    db = _mock_db_with_keys([invalid_default, active_backup])
    ok_resp = ({"choices": [{"message": {"content": '{"basics": {"name": "Active First"}}'}}]}, {})

    def decrypt_side_effect(val):
        return "sk-or-v1-good" if val == "enc:good" else "sk-bad"

    with patch.object(aiprep_setup_utils, "parse_resume", return_value="Resume text"), \
         patch("fapi.utils.encryption_utils.decrypt_api_key", side_effect=decrypt_side_effect), \
         patch("fapi.ai_prep.clients.llm_client._execute_http_post", new_callable=AsyncMock, return_value=ok_resp) as mock_post, \
         patch.object(aiprep_setup_utils, "extract_latest_company_bg"):
        res = aiprep_setup_utils.process_resume_parsing(
            content=b"fake",
            filename="cv.pdf",
            candidate_id=10,
            marketing_id=10,
            db=db,
        )

    assert res["basics"]["name"] == "Active First"
    assert mock_post.call_count == 1
    assert mock_post.call_args.kwargs["provider"] == "openrouter"


@pytest.mark.parametrize(
    "exc_to_raise,expected_status",
    [
        (llm_client.LLMAuthenticationError("Authentication failed (401)", provider="openrouter", status_code=401), 400),
        (llm_client.LLMRateLimitError("Rate limit exceeded (429)", provider="openrouter", status_code=429), 429),
        (llm_client.LLMTimeoutError("Request timed out", provider="openrouter"), 504),
        (llm_client.LLMClientError("HTTP error 502", provider="openrouter", status_code=502), 502),
    ],
)
def test_setup_resume_endpoint_maps_llm_errors_to_non_500_status(exc_to_raise, expected_status):
    user = AuthUserORM(id=99, uname="sekhar1234@gmail.com", fullname="Sekhar", role="candidate")
    db = _mock_db_with_keys([_make_key_row()])

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[enforce_access] = lambda: user

    try:
        client = TestClient(app)
        with patch.object(aiprep_setup_utils, "_get_candidate_id", return_value=42), \
             patch.object(aiprep_setup_utils, "parse_resume", return_value="Resume text"), \
             patch("fapi.utils.encryption_utils.decrypt_api_key", return_value="sk-or-v1-test"), \
             patch("fapi.ai_prep.clients.llm_client._execute_http_post", new_callable=AsyncMock, side_effect=exc_to_raise):
            resp = client.post(
                "/api/setup/resume",
                files={"file": ("resume.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
            )
        assert resp.status_code == expected_status, resp.text
        assert "All candidate LLM API keys failed" in resp.json()["detail"]
    finally:
        app.dependency_overrides.clear()
