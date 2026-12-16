"""Tests for OpenRouter Free Mode enforcement:
- STT: fish-audio/transcribe-2-pro:free via OpenRouter cloud API
- Evaluation: nvidia/nemotron-3.5-super-vl:free via OpenRouter cloud API (native JSON mode, reasoning disabled)
- Paid Mode (OpenAI whisper-1 + OpenAI eval): unchanged
"""
import asyncio
import base64
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ["ENV"] = "test"

import fapi.db.database
from fapi.main import app
from fapi.db.database import get_db
from fapi.db.models import AuthUserORM, Base, CandidateLlmApiKeyORM, CandidateMarketingORM, CandidateORM
from fapi.ai_prep import crud
from fapi.ai_prep.clients import llm_client
from fapi.ai_prep.core.audio_engine.providers import (
    OpenRouterTranscriptionProvider,
    get_transcription_provider,
)
from fapi.ai_prep.models import (
    AiPrepAssessmentDataORM,
    AiPrepAssessmentORM,
    AiPrepAssessmentReportORM,
    AiPrepQuestionORM,
)
from fapi.ai_prep.orchestrator import assessment_orchestrator
from fapi.utils.auth_dependencies import get_current_user
from fapi.utils.coderpad_openai_key import create_candidate_llm_key_to_db
from fapi.utils.llm_provider_registry import OpenRouterProvider

if getattr(fapi.db.database, "_is_test_engine", False):
    _test_engine = fapi.db.database.engine
    _TestingSessionLocal = fapi.db.database.SessionLocal
else:
    _test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_test_engine)
    fapi.db.database.SessionLocal = _TestingSessionLocal
    fapi.db.database.engine = _test_engine
    fapi.db.database._is_test_engine = True

Base.metadata.create_all(
    bind=_test_engine,
    tables=[
        AuthUserORM.__table__,
        CandidateORM.__table__,
        CandidateMarketingORM.__table__,
        CandidateLlmApiKeyORM.__table__,
        AiPrepAssessmentORM.__table__,
        AiPrepAssessmentDataORM.__table__,
        AiPrepAssessmentReportORM.__table__,
        AiPrepQuestionORM.__table__,
    ],
)


@pytest.fixture
def openrouter_db_session():
    db = _TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        app.dependency_overrides.clear()


@pytest.fixture
def openrouter_test_client(openrouter_db_session):
    cand = openrouter_db_session.query(CandidateORM).filter(CandidateORM.id == 3099).first()
    if not cand:
        cand = CandidateORM(
            id=3099,
            full_name="OpenRouter Candidate",
            email="openrouter3099@example.com",
        )
        openrouter_db_session.add(cand)
        openrouter_db_session.commit()

    user = AuthUserORM(
        id=3099,
        uname="openrouter3099@example.com",
        fullname="OpenRouter Candidate",
        role="candidate",
    )
    setattr(user, "is_employee", False)
    setattr(user, "is_admin", False)

    def override_get_db():
        try:
            yield openrouter_db_session
        finally:
            pass

    from fapi.utils.permission_gate import enforce_access

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[enforce_access] = lambda: user
    client = TestClient(app)
    yield client, user
    app.dependency_overrides.clear()


def test_provider_registry_returns_openrouter_provider():
    provider = get_transcription_provider("openrouter")
    assert isinstance(provider, OpenRouterTranscriptionProvider)
    assert provider.provider_name == "openrouter"


def test_openrouter_stt_provider_transcribe_with_timestamps(tmp_path):
    audio_file = tmp_path / "answer.webm"
    raw_bytes = b"dummy webm bytes"
    audio_file.write_bytes(raw_bytes)

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"{}"
    mock_resp.json.return_value = {
        "text": "Distributed tracing tracks requests across services.",
        "duration": 4.2,
        "words": [
            {"word": "Distributed", "start": 0.0, "end": 0.65},
            {"word": "tracing", "start": 0.7, "end": 1.12},
        ],
    }

    mock_http_client = MagicMock()
    mock_http_client.__enter__.return_value = mock_http_client
    mock_http_client.post.return_value = mock_resp

    provider = OpenRouterTranscriptionProvider()
    with patch("fapi.ai_prep.core.audio_engine.providers.httpx.Client", return_value=mock_http_client):
        res = provider.transcribe(
            audio_path=str(audio_file),
            openrouter_api_key="sk-or-v1-test-key",  # pragma: allowlist secret
        )

    assert res["transcript_text"] == "Distributed tracing tracks requests across services."
    assert res["duration"] == 4.2
    assert res["word_timestamps"] == [
        {"word": "Distributed", "start": 0.0, "end": 0.65},
        {"word": "tracing", "start": 0.7, "end": 1.12},
    ]

    call_args = mock_http_client.post.call_args
    assert call_args.args[0] == "https://openrouter.ai/api/v1/audio/transcriptions"
    sent_payload = call_args.kwargs["json"]
    assert sent_payload["model"] == "fish-audio/transcribe-2-pro:free"
    assert sent_payload["input_audio"]["format"] == "webm"
    assert sent_payload["input_audio"]["data"] == base64.b64encode(raw_bytes).decode("utf-8")
    assert call_args.kwargs["headers"]["Authorization"] == "Bearer sk-or-v1-test-key"


def test_openrouter_stt_provider_transcribe_without_timestamps_fallback(tmp_path):
    audio_file = tmp_path / "answer.wav"
    audio_file.write_bytes(b"RIFFmockwav")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"{}"
    mock_resp.json.return_value = {
        "text": "Hello from fish audio.",
        "usage": {"seconds": 3.5},
    }

    mock_http_client = MagicMock()
    mock_http_client.__enter__.return_value = mock_http_client
    mock_http_client.post.return_value = mock_resp

    provider = OpenRouterTranscriptionProvider()
    with patch("fapi.ai_prep.core.audio_engine.providers.httpx.Client", return_value=mock_http_client):
        res = provider.transcribe(
            audio_path=str(audio_file),
            openrouter_api_key="sk-or-v1-test-key",  # pragma: allowlist secret
        )

    assert res["transcript_text"] == "Hello from fish audio."
    assert res["duration"] == 3.5
    assert res["word_timestamps"] == []


def test_submit_assessment_openrouter_free_routes_to_fish_audio_stt(
    openrouter_test_client, openrouter_db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr("fapi.ai_prep.utils.aiprep_utils.STORAGE_BASE_DIR", str(tmp_path))
    client, _ = openrouter_test_client

    assessment = crud.create_assessment(
        openrouter_db_session,
        candidate_id=3099,
        assessment_type="TECHNICAL",
        media_type="AUDIO",
        consent={"save_recording": True, "save_transcript": True, "video_analytics": False},
    )

    mock_llm_cfg = {
        "is_configured": True,
        "api_key": "sk-or-v1-free-key-123",  # pragma: allowlist secret
        "provider": "OpenRouter",
        "model": "nvidia/nemotron-3.5-super-vl:free",
    }

    long_transcript = (
        "Retrieval augmented generation combines semantic vector search over indexed documents "
        "with large language model synthesis to ground responses in verified enterprise knowledge "
        "and reduce hallucinations significantly."
    )
    mock_audio_result = {
        "spoken_content": {"full_text": long_transcript, "word_count": 23, "segments": []},
        "audio_telemetry": {"speaking_duration_seconds": 18.0, "wpm": 115, "total_audio_duration_seconds": 20.0},
    }

    mock_transcription_provider = MagicMock()
    mock_transcription_provider.provider_name = "openrouter"
    mock_transcription_provider.transcribe.return_value = {
        "transcript_text": long_transcript,
        "word_timestamps": [],
        "duration": 20.0,
    }

    with patch("fapi.ai_prep.crud.get_candidate_llm_config", return_value=mock_llm_cfg), \
         patch("fapi.ai_prep.utils.aiprep_utils.get_transcription_provider", return_value=mock_transcription_provider) as mock_get_provider, \
         patch("fapi.ai_prep.core.audio_engine.metrics_engine.AudioMetricsEngine.compute_telemetry_only", return_value=mock_audio_result), \
         patch("fapi.ai_prep.orchestrator.assessment_orchestrator.run_full_evaluation", new_callable=AsyncMock) as mock_eval:

        resp = client.put(
            f"/api/aiprep/candidates/3099/assessments/{assessment.id}",
            files={"audio": ("answer.webm", b"RIFFmockwebm", "audio/webm")},
            data={"assessment_data": json.dumps({"is_final": True, "client_duration_seconds": 20.0})},
        )

        assert resp.status_code == 200, resp.text
        mock_get_provider.assert_called_once_with("openrouter")
        mock_transcription_provider.transcribe.assert_called_once()
        _, kwargs = mock_transcription_provider.transcribe.call_args
        assert kwargs["provider_name"] == "openrouter"
        assert kwargs["openrouter_api_key"] == "sk-or-v1-free-key-123"  # pragma: allowlist secret
        assert kwargs["model_size"] == "fish-audio/transcribe-2-pro:free"
        assert "openai_api_key" not in kwargs
        mock_eval.assert_called_once()


@pytest.mark.parametrize(
    "bad_model",
    [None, "", "fish-audio/transcribe-2-pro:free", "google/gemma-4-26b-a4b-it:free", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"],
)
def test_orchestrator_enforces_nemotron_super_vl_for_openrouter_free(bad_model):
    mock_ctx = {
        "assessment_id": 99,
        "candidate_id": 3042,
        "assessment_type": "INTRO",
        "media_type": "AUDIO",
        "job_description": None,
        "questions": [],
        "transcript": {"full_text": "Hello, I am a software engineer with five years of experience."},
        "audio_telemetry": {"speaking_duration_seconds": 15.0, "wpm": 120},
        "video_telemetry": {"is_video_mode": False},
        "llm_config": {
            "is_configured": True,
            "api_key": "sk-or-v1-free-key",  # pragma: allowlist secret
            "provider": "OpenRouter",
            "model": bad_model,
        },
        "resume_json": {},
    }

    with patch("fapi.ai_prep.orchestrator.assessment_orchestrator._load_assessment_context", return_value=mock_ctx), \
         patch("fapi.ai_prep.orchestrator.assessment_orchestrator.crud.save_assessment_report"), \
         patch("fapi.ai_prep.orchestrator.assessment_orchestrator.crud.update_assessment_status"), \
         patch(
             "fapi.ai_prep.orchestrator.llm_orchestrator.run_evaluation",
             new_callable=AsyncMock,
             return_value={"transcript_evaluation": {"overall_score": 80}, "audio_evaluation": {}, "video_evaluation": None},
         ) as mock_run_eval:
        asyncio.run(assessment_orchestrator.run_full_evaluation(db=MagicMock(), assessment_id=99))

    sent_cfg = mock_run_eval.call_args.kwargs["llm_config"]
    assert sent_cfg["provider"] == "openrouter"
    assert sent_cfg["model"] == "nvidia/nemotron-3.5-super-vl:free"


def test_orchestrator_leaves_paid_openai_unchanged():
    mock_ctx = {
        "assessment_id": 100,
        "candidate_id": 3042,
        "assessment_type": "INTRO",
        "media_type": "AUDIO",
        "job_description": None,
        "questions": [],
        "transcript": {"full_text": "Hello, I am a software engineer."},
        "audio_telemetry": {"speaking_duration_seconds": 15.0, "wpm": 120},
        "video_telemetry": {"is_video_mode": False},
        "llm_config": {
            "is_configured": True,
            "api_key": "sk-proj-paid-openai-key",  # pragma: allowlist secret
            "provider": "OpenAI",
            "model": "gpt-4o",
        },
        "resume_json": {},
    }

    with patch("fapi.ai_prep.orchestrator.assessment_orchestrator._load_assessment_context", return_value=mock_ctx), \
         patch("fapi.ai_prep.orchestrator.assessment_orchestrator.crud.save_assessment_report"), \
         patch("fapi.ai_prep.orchestrator.assessment_orchestrator.crud.update_assessment_status"), \
         patch(
             "fapi.ai_prep.orchestrator.llm_orchestrator.run_evaluation",
             new_callable=AsyncMock,
             return_value={"transcript_evaluation": {"overall_score": 80}, "audio_evaluation": {}, "video_evaluation": None},
         ) as mock_run_eval:
        asyncio.run(assessment_orchestrator.run_full_evaluation(db=MagicMock(), assessment_id=100))

    sent_cfg = mock_run_eval.call_args.kwargs["llm_config"]
    assert sent_cfg["provider"] == "OpenAI"
    assert sent_cfg["model"] == "gpt-4o"


def test_llm_client_openrouter_default_and_reasoning_disabled():
    assert llm_client.DEFAULT_MODELS["openrouter"] == "nvidia/nemotron-3.5-super-vl:free"

    ok_resp = ({"choices": [{"message": {"content": '{"overall_score": 85}'}}]}, {})

    with patch(
        "fapi.ai_prep.clients.llm_client._execute_http_post",
        new_callable=AsyncMock,
        return_value=ok_resp,
    ) as mock_post:
        result = asyncio.run(
            llm_client.call_llm(
                api_key="sk-or-v1-key",  # pragma: allowlist secret
                provider="openrouter",
                model="nvidia/nemotron-3.5-super-vl:free",
                system_prompt="Return JSON",
                user_prompt="Evaluate",
            )
        )

    assert result == '{"overall_score": 85}'
    assert mock_post.call_count == 1
    sent_payload = mock_post.call_args.kwargs["payload"]
    assert sent_payload["response_format"] == {"type": "json_object"}
    assert sent_payload["reasoning"] == {"enabled": False}


def test_llm_orchestrator_runs_nemotron_super_vl_sequentially_with_16k_tokens():
    from fapi.ai_prep.orchestrator import llm_orchestrator

    in_flight = 0
    max_in_flight = 0
    seen_max_tokens = []

    async def fake_invoke(**kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        seen_max_tokens.append(kwargs.get("max_tokens"))
        await asyncio.sleep(0.01)
        in_flight -= 1
        return '{"overall_score": 88}'

    with patch("fapi.ai_prep.orchestrator.llm_orchestrator._invoke_llm", side_effect=fake_invoke), \
         patch("fapi.ai_prep.orchestrator.llm_orchestrator._validate_response", return_value={"overall_score": 88}), \
         patch("fapi.ai_prep.orchestrator.llm_orchestrator.asyncio.sleep", new_callable=AsyncMock):
        res = asyncio.run(
            llm_orchestrator.run_evaluation(
                candidate_id=3042,
                assessment_type="INTRO",
                transcript_text="I built distributed microservices with Python and FastAPI.",
                audio_telemetry={"speaking_duration_seconds": 30.0, "wpm": 130},
                video_telemetry={"is_video_mode": True, "duration_seconds": 30.0},
                llm_config={
                    "is_configured": True,
                    "api_key": "sk-or-v1-key",  # pragma: allowlist secret
                    "provider": "openrouter",
                    "model": "nvidia/nemotron-3.5-super-vl:free",
                },
            )
        )

    assert max_in_flight == 1
    assert seen_max_tokens[0] == 16384
    assert res["transcript_evaluation"] == {"overall_score": 88}


def test_openrouter_provider_registry_probes_nemotron_super_vl_no_dynamic_fetch(monkeypatch):
    monkeypatch.setenv("OPENROUTER_FREE_MODELS", "openai/gpt-4o,fish-audio/transcribe-2-pro:free")
    r_auth = MagicMock(status_code=200)
    r_auth.json.return_value = {"data": {"is_free_tier": True}}

    r_probe = MagicMock(status_code=200)
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get.return_value = r_auth
    mock_client.post.return_value = r_probe

    with patch("fapi.utils.llm_provider_registry.httpx.Client", return_value=mock_client):
        status, msg, models, default_model = OpenRouterProvider().validate_and_fetch_models("sk-or-v1-test")

    assert status == "active"
    assert default_model == "nvidia/nemotron-3.5-super-vl:free"
    assert models == ["nvidia/nemotron-3.5-super-vl:free", "fish-audio/transcribe-2-pro:free"]
    assert mock_client.get.call_count == 1
    assert mock_client.post.call_count == 1
    assert mock_client.post.call_args.kwargs["json"]["model"] == "nvidia/nemotron-3.5-super-vl:free"
    assert mock_client.post.call_args.kwargs["json"]["reasoning"] == {"enabled": False}


def test_coderpad_create_key_enforces_nemotron_super_vl_on_openrouter_free(openrouter_test_client, openrouter_db_session):
    _, user = openrouter_test_client
    mock_detection = {
        "detected_provider": "OpenRouter",
        "status": "active",
        "message": "Key is active",
        "available_models": ["nvidia/nemotron-3.5-super-vl:free"],
        "default_model": "nvidia/nemotron-3.5-super-vl:free",
    }

    with patch("fapi.utils.llm_provider_registry.provider_registry.detect_and_validate", return_value=mock_detection), \
         patch("fapi.utils.coderpad_openai_key.encrypt_api_key", return_value="enc:sk-or-v1-test"):
        row_id = create_candidate_llm_key_to_db(
            openrouter_db_session,
            user,
            provider_name="OpenRouter",
            api_key="sk-or-v1-test",  # pragma: allowlist secret
            model_name="fish-audio/transcribe-2-pro:free",
            voice_enabled=False,
        )

    saved = openrouter_db_session.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.id == row_id).first()
    assert saved is not None
    assert saved.provider_name == "OpenRouter"
    assert saved.model_name == "nvidia/nemotron-3.5-super-vl:free"
