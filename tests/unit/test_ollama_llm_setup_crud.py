"""Unit tests for Ollama (Local) Host URL CRUD using encrypted candidate_llm_api_keys.api_key."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fapi.db.models import Base, CandidateLlmApiKeyORM
from fapi.utils.coderpad_openai_key import (
    create_candidate_llm_key_to_db,
    delete_candidate_llm_key_for_user,
    finish_setup_for_user,
    list_candidate_llm_keys_for_user,
    reveal_candidate_llm_key_by_id,
    update_candidate_llm_key_to_db,
    validate_llm_key_batch_for_user,
)
from fapi.utils.encryption_utils import decrypt_api_key


@pytest.fixture()
def sqlite_db():
    engine = create_engine("sqlite:///:memory:")
    CandidateLlmApiKeyORM.__table__.create(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    db.info["llm_key_columns"] = {
        "id",
        "candidate_id",
        "provider_name",
        "api_key",
        "model_name",
        "created_at",
        "voice_enabled",
        "is_default",
        "status",
        "failure_reason",
        "failure_code",
        "last_validated_at",
    }
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _fake_user():
    return SimpleNamespace(id=1, uname="candidate@example.com")


def test_ollama_save_retrieve_edit_delete_crud(sqlite_db):
    user = _fake_user()
    with (
        patch("fapi.utils.coderpad_openai_key._candidate_id_for_user", return_value=42),
        patch("fapi.utils.coderpad_openai_key._voice_enabled_by_provider_from_api_keys", return_value={}),
        patch("fapi.utils.coderpad_openai_key._sync_voice_enabled_to_api_keys"),
        patch("fapi.utils.llm_provider_registry.provider_registry.detect_and_validate") as mock_validate,
    ):
        # 1. Save Ollama Host URL + Model
        row_id = create_candidate_llm_key_to_db(
            sqlite_db,
            user,
            provider_name="Ollama",
            api_key=None,
            model_name="llama3",
            voice_enabled=False,
            host_url="http://localhost:11434",
        )
        assert row_id > 0
        mock_validate.assert_not_called()

        stored = sqlite_db.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.id == row_id).first()
        assert stored is not None
        assert stored.provider_name == "Ollama"
        assert stored.model_name == "llama3"
        assert stored.api_key != "http://localhost:11434"
        assert decrypt_api_key(stored.api_key) == "http://localhost:11434"
        assert stored.status == "inactive"

        # 2. Retrieve: Host URL returned in host_url field, never as api_key
        items = list_candidate_llm_keys_for_user(sqlite_db, user)
        assert len(items) == 1
        assert items[0]["provider_name"] == "Ollama"
        assert items[0]["host_url"] == "http://localhost:11434"
        assert items[0]["api_key"] is None
        assert items[0]["masked_key"] == "—"
        assert items[0]["model_name"] == "llama3"

        # Reveal must not expose Ollama Host URL as an API key
        with pytest.raises(LookupError):
            reveal_candidate_llm_key_by_id(sqlite_db, user, row_id)

        # 3. Edit Host URL, Model, and Speech Enabled
        update_candidate_llm_key_to_db(
            sqlite_db,
            user,
            row_id,
            provider_name="Ollama",
            model_name="mistral",
            voice_enabled=True,
            host_url="http://127.0.0.1:11435",
        )
        mock_validate.assert_not_called()

        updated_items = list_candidate_llm_keys_for_user(sqlite_db, user)
        assert updated_items[0]["host_url"] == "http://127.0.0.1:11435"
        assert updated_items[0]["model_name"] == "mistral"
        assert updated_items[0]["voice_enabled"] is True

        # Edit model only while preserving existing Host URL
        update_candidate_llm_key_to_db(
            sqlite_db,
            user,
            row_id,
            provider_name="Ollama",
            model_name="phi4",
            voice_enabled=False,
            host_url=None,
        )
        preserved_items = list_candidate_llm_keys_for_user(sqlite_db, user)
        assert preserved_items[0]["host_url"] == "http://127.0.0.1:11435"
        assert preserved_items[0]["model_name"] == "phi4"

        # 4. Batch validation skips Ollama without calling detect_and_validate
        batch_res = validate_llm_key_batch_for_user(
            sqlite_db,
            user,
            [{"id": row_id, "provider_name": "Ollama", "source": "wbl"}],
        )
        assert batch_res[0]["status"] == "inactive"
        mock_validate.assert_not_called()

        # 4b. Complete Setup succeeds for Ollama without live validation
        finish_res = finish_setup_for_user(sqlite_db, user)
        assert finish_res == {"setup_complete": True}
        mock_validate.assert_not_called()

        # Row remains default after finish_setup_for_user
        after_finish_items = list_candidate_llm_keys_for_user(sqlite_db, user)
        assert after_finish_items[0]["is_default"] is True

        # 5. Delete Ollama row
        delete_candidate_llm_key_for_user(sqlite_db, user, row_id)
        assert list_candidate_llm_keys_for_user(sqlite_db, user) == []


def test_ollama_requires_valid_http_host_url(sqlite_db):
    user = _fake_user()
    with patch("fapi.utils.coderpad_openai_key._candidate_id_for_user", return_value=42):
        with pytest.raises(ValueError, match="Host URL is required"):
            create_candidate_llm_key_to_db(
                sqlite_db,
                user,
                provider_name="Ollama",
                host_url="",
            )
        with pytest.raises(ValueError, match="http:// or https://"):
            create_candidate_llm_key_to_db(
                sqlite_db,
                user,
                provider_name="Ollama",
                host_url="localhost:11434",
            )


def test_existing_api_key_providers_regression(sqlite_db):
    user = _fake_user()
    with (
        patch("fapi.utils.coderpad_openai_key._candidate_id_for_user", return_value=42),
        patch("fapi.utils.coderpad_openai_key._voice_enabled_by_provider_from_api_keys", return_value={}),
        patch("fapi.utils.coderpad_openai_key._sync_voice_enabled_to_api_keys"),
        patch(
            "fapi.utils.llm_provider_registry.provider_registry.detect_and_validate",
            return_value={
                "detected_provider": "OpenAI",
                "display_name": "OpenAI",
                "status": "active",
                "message": "Key is active",
                "available_models": ["gpt-4.1", "gpt-4o"],
                "default_model": "gpt-4.1",
            },
        ) as mock_validate,
    ):
        # Missing API key still rejected for OpenAI
        with pytest.raises(ValueError, match="API key is required"):
            create_candidate_llm_key_to_db(sqlite_db, user, provider_name="OpenAI", api_key=None)

        # Save OpenAI key
        openai_id = create_candidate_llm_key_to_db(
            sqlite_db,
            user,
            provider_name="OpenAI",
            api_key="sk-proj-test1234567890abcd",
            model_name="gpt-4.1",
            voice_enabled=True,
        )
        assert mock_validate.called

        items = list_candidate_llm_keys_for_user(sqlite_db, user)
        assert len(items) == 1
        assert items[0]["provider_name"] == "OpenAI"
        assert items[0]["host_url"] is None
        assert items[0]["api_key"] is None
        assert items[0]["masked_key"].startswith("sk-proj")
        assert items[0]["validation_status"] == "active"
        assert items[0]["is_default"] is True

        # Reveal returns full OpenAI key
        assert reveal_candidate_llm_key_by_id(sqlite_db, user, openai_id) == "sk-proj-test1234567890abcd"

        # Update OpenAI model without changing key
        update_candidate_llm_key_to_db(
            sqlite_db,
            user,
            openai_id,
            provider_name="OpenAI",
            model_name="gpt-4o",
            voice_enabled=False,
        )
        updated = list_candidate_llm_keys_for_user(sqlite_db, user)[0]
        assert updated["model_name"] == "gpt-4o"
        assert updated["voice_enabled"] is False

        # Delete OpenAI key
        delete_candidate_llm_key_for_user(sqlite_db, user, openai_id)
        assert list_candidate_llm_keys_for_user(sqlite_db, user) == []
