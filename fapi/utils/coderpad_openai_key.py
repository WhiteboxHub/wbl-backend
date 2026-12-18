"""Resolve LLM API keys for CoderPad and My LLM keys UI.

DB lookup: ``authuser.uname`` (email) → ``candidate.id`` via ``candidate.email``,
then ``candidate_llm_api_keys.candidate_id`` = that ``candidate.id``.

CoderPad OpenAI calls use the row marked **default** in My LLM keys when that row is
OpenAI; otherwise the latest OpenAI row. If only one key exists for a candidate, it
is promoted to default automatically.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from fapi.db.models import AuthUserORM, CandidateLlmApiKeyORM
from fapi.utils.db_queries import fetch_candidate_id_and_status_by_email
from fapi.utils.encryption_utils import decrypt_api_key, encrypt_api_key

CODERPAD_MISSING_OPENAI_KEY_MSG = (
    "No OpenAI API key available. Add an OpenAI key under My LLM keys and set it as "
    "default (or mark it default when it is your only key), or paste a key in the "
    "optional override field if you are staff."
)


def resolve_coderpad_openai_api_key(
    db: Session,
    current_user: AuthUserORM,
    header_key: Optional[str],
) -> str:
    h = (header_key or "").strip()
    if h:
        return h
    uname = (getattr(current_user, "uname", None) or "").strip()
    if uname:
        row = fetch_candidate_id_and_status_by_email(db, uname)
        if row and row.candidateid is not None:
            db_key = _openai_key_for_candidate_id(db, int(row.candidateid))
            if db_key:
                return db_key
    return (os.getenv("CODERPAD_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()


def _provider_is_openai(provider_name: Optional[str]) -> bool:
    p = (provider_name or "").strip().lower()
    return p in ("openai", "gpt")


def _provider_is_ollama(provider_name: Optional[str]) -> bool:
    p = (provider_name or "").strip().lower()
    return p in ("ollama", "ollama (local)")


def _normalize_ollama_host_url(host_url: Optional[str]) -> str:
    url = (host_url or "").strip()
    if not url:
        raise ValueError("Host URL is required for Ollama (Local)")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("Host URL must start with http:// or https://")
    return url


def _keys_for_candidate_id(
    db: Session,
    candidate_id: int,
) -> List[CandidateLlmApiKeyORM]:
    return (
        db.query(CandidateLlmApiKeyORM)
        .filter(CandidateLlmApiKeyORM.candidate_id == candidate_id)
        .order_by(CandidateLlmApiKeyORM.id.desc())
        .all()
    )


def _is_row_usable_for_setup(row: CandidateLlmApiKeyORM) -> bool:
    """Return True if an API-key row is active or an Ollama row has a saved Host URL."""
    if _provider_is_ollama(row.provider_name):
        return bool(_row_secret(row))
    return (getattr(row, "status", None) or "").lower() == "active"


def ensure_default_llm_key_for_candidate(
    db: Session,
    candidate_id: int,
    *,
    commit: bool = False,
) -> None:
    """Ensures a default key exists.
    If the current default row is already usable, keep it as default.
    Only if the current default row is missing or unusable, switch to the first usable row.
    """
    rows = _keys_for_candidate_id(db, candidate_id)
    if not rows or not _llm_has_column(db, "is_default"):
        return

    current_default = None
    first_usable_key = None

    for r in rows:
        if _is_row_usable_for_setup(r) and first_usable_key is None:
            first_usable_key = r
        if bool(r.is_default):
            current_default = r

    # 1. If current default key exists and is usable, DO NOT SWITCH!
    if current_default and _is_row_usable_for_setup(current_default):
        if commit:
            db.commit()
        return

    # 2. Current default is missing or unusable — switch to first usable key if available
    if first_usable_key:
        _set_default_key_for_candidate(db, candidate_id, int(first_usable_key.id))
        if commit:
            db.commit()
        return

    # 3. If no active key exists (all keys invalid or credits exhausted), clear all default flags
    for r in rows:
        r.is_default = False
    if commit:
        db.commit()


def _default_llm_key_row(
    db: Session,
    candidate_id: int,
) -> Optional[CandidateLlmApiKeyORM]:
    """Row marked default, or the only key when exactly one exists."""
    if _llm_has_column(db, "is_default"):
        r = (
            db.query(CandidateLlmApiKeyORM)
            .filter(
                CandidateLlmApiKeyORM.candidate_id == candidate_id,
                CandidateLlmApiKeyORM.is_default.is_(True),
            )
            .order_by(CandidateLlmApiKeyORM.id.desc())
            .first()
        )
        if r:
            return r
    rows = _keys_for_candidate_id(db, candidate_id)
    if len(rows) == 1:
        return rows[0]
    return None


def _openai_key_for_candidate_id(db: Session, candidate_id: int) -> Optional[str]:
    """Default My LLM key when OpenAI, else latest active OpenAI row."""
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    default_row = _default_llm_key_row(db, candidate_id)
    if default_row and _provider_is_openai(default_row.provider_name):
        secret = _row_secret(default_row)
        if secret:
            return secret
    # Fallback to first active OpenAI key
    rows = _keys_for_candidate_id(db, candidate_id)
    for r in rows:
        if _provider_is_openai(r.provider_name) and (getattr(r, "status", None) or "").lower() == "active":
            secret = _row_secret(r)
            if secret:
                return secret
    # Final fallback to newest OpenAI key
    for r in rows:
        if _provider_is_openai(r.provider_name):
            secret = _row_secret(r)
            if secret:
                return secret
    return None


def mask_openai_api_key(secret: str) -> str:
    """Short masked hint (never returns full key)."""
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 12:
        return "•" * len(s)
    return f"{s[:7]}…{s[-4:]}"


def openai_key_db_preview_for_user(
    db: Session,
    current_user: AuthUserORM,
) -> tuple[bool, Optional[str], Optional[int]]:
    """Whether an OpenAI key row exists for ``candidate.id``, masked hint, and row id."""
    uname = (getattr(current_user, "uname", None) or "").strip()
    if not uname:
        return False, None, None
    cand = fetch_candidate_id_and_status_by_email(db, uname)
    if not cand or cand.candidateid is None:
        return False, None, None
    candidate_id = int(cand.candidateid)
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    default_row = _default_llm_key_row(db, candidate_id)
    r = default_row
    if r and not _provider_is_openai(r.provider_name):
        r = (
            db.query(CandidateLlmApiKeyORM)
            .filter(
                CandidateLlmApiKeyORM.candidate_id == candidate_id,
                func.lower(CandidateLlmApiKeyORM.provider_name) == "openai",
            )
            .order_by(CandidateLlmApiKeyORM.id.desc())
            .first()
        )
    if not r:
        return False, None, None
    secret = _row_secret(r)
    if not secret:
        return False, None, None
    return True, mask_openai_api_key(secret), int(r.id)


def get_stored_openai_key_for_owner(db: Session, current_user: AuthUserORM) -> Optional[str]:
    """Full OpenAI API key from ``candidate_llm_api_keys`` for this user's ``candidate.id``."""
    uname = (getattr(current_user, "uname", None) or "").strip()
    if not uname:
        return None
    row = fetch_candidate_id_and_status_by_email(db, uname)
    if not row or row.candidateid is None:
        return None
    return _openai_key_for_candidate_id(db, int(row.candidateid))


def candidate_has_openai_key_in_db(db: Session, current_user: AuthUserORM) -> bool:
    """True if ``candidate_llm_api_keys`` has a non-empty OpenAI row for this user's ``candidate.id``."""
    uname = (getattr(current_user, "uname", None) or "").strip()
    if not uname:
        return False
    row = fetch_candidate_id_and_status_by_email(db, uname)
    if not row or row.candidateid is None:
        return False
    raw = _openai_key_for_candidate_id(db, int(row.candidateid))
    return bool(raw and str(raw).strip())


def openai_key_configured_for_user(db: Session, current_user: AuthUserORM) -> bool:
    """Whether LLM calls can proceed without the client sending X-OpenAI-Api-Key."""
    return bool(resolve_coderpad_openai_api_key(db, current_user, None).strip())


def _voice_enabled_by_provider_from_api_keys(
    db: Session,
    candidate_id: int,
) -> Dict[str, bool]:
    """``candidate_api_keys.voice_enabled`` keyed by lowercased provider name."""
    try:
        rows = db.execute(
            text(
                """
                SELECT LOWER(provider_name) AS p, voice_enabled
                FROM candidate_api_keys
                WHERE candidate_id = :cid
                """
            ),
            {"cid": candidate_id},
        ).fetchall()
        return {str(r[0]): bool(r[1]) for r in rows if r[0]}
    except Exception:
        return {}


def _resolve_voice_enabled(
    row: CandidateLlmApiKeyORM,
    api_keys_voice: Dict[str, bool],
) -> bool:
    """Speech flag from ``candidate_api_keys.voice_enabled``, else ``candidate_llm_api_keys``."""
    p = (row.provider_name or "").strip().lower()
    if p in api_keys_voice:
        return api_keys_voice[p]
    return bool(row.voice_enabled)


def _llm_key_db_columns(db: Session) -> set[str]:
    """Cached set of physical columns on ``candidate_llm_api_keys``."""
    cached = db.info.get("llm_key_columns")
    if cached is not None:
        return cached
    try:
        rows = db.execute(
            text(
                """
                SELECT COLUMN_NAME
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'candidate_llm_api_keys'
                """
            )
        ).fetchall()
        cached = {str(r[0]).lower() for r in rows}
    except Exception:
        cached = {
            "id",
            "candidate_id",
            "provider_name",
            "api_key",
            "model_name",
        }
    db.info["llm_key_columns"] = cached
    return cached


def _llm_has_column(db: Session, column_name: str) -> bool:
    return column_name.lower() in _llm_key_db_columns(db)


def _default_flags_for_keys(
    db: Session,
    candidate_id: int,
    key_ids: List[int],
) -> Dict[int, bool]:
    if not key_ids:
        return {}
    if not _llm_has_column(db, "is_default"):
        return {key_ids[0]: True} if key_ids else {}
    try:
        rows = db.execute(
            text(
                """
                SELECT id, is_default
                FROM candidate_llm_api_keys
                WHERE candidate_id = :cid
                """
            ),
            {"cid": candidate_id},
        ).fetchall()
        wanted = {int(i) for i in key_ids}
        return {int(r[0]): bool(r[1]) for r in rows if int(r[0]) in wanted}
    except Exception:
        return {}


def _has_default_key(db: Session, candidate_id: int) -> bool:
    if not _llm_has_column(db, "is_default"):
        return False
    try:
        row = db.execute(
            text(
                """
                SELECT 1
                FROM candidate_llm_api_keys
                WHERE candidate_id = :cid AND is_default = 1
                LIMIT 1
                """
            ),
            {"cid": candidate_id},
        ).first()
        return row is not None
    except Exception:
        return False


def _set_default_key_for_candidate(
    db: Session,
    candidate_id: int,
    key_id: int,
) -> None:
    """Mark one row as default and clear default on all other keys for this candidate."""
    if not _llm_has_column(db, "is_default"):
        return
    try:
        db.execute(
            text(
                """
                UPDATE candidate_llm_api_keys
                SET is_default = 0
                WHERE candidate_id = :cid AND id <> :kid
                """
            ),
            {"cid": candidate_id, "kid": key_id},
        )
        db.execute(
            text(
                """
                UPDATE candidate_llm_api_keys
                SET is_default = 1
                WHERE candidate_id = :cid AND id = :kid
                """
            ),
            {"cid": candidate_id, "kid": key_id},
        )
    except Exception:
        pass


def _is_key_default(db: Session, candidate_id: int, key_id: int) -> bool:
    rows = _keys_for_candidate_id(db, candidate_id)
    if len(rows) == 1:
        return int(rows[0].id) == key_id
    if not _llm_has_column(db, "is_default"):
        return False
    try:
        row = db.execute(
            text(
                """
                SELECT is_default
                FROM candidate_llm_api_keys
                WHERE candidate_id = :cid AND id = :kid
                LIMIT 1
                """
            ),
            {"cid": candidate_id, "kid": key_id},
        ).first()
        return bool(row[0]) if row else False
    except Exception:
        return False


def _ensure_candidate_has_default_key(db: Session, candidate_id: int) -> None:
    """If no default is set, promote the newest key (used after delete)."""
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=False)


def _sync_voice_enabled_to_api_keys(
    db: Session,
    candidate_id: int,
    provider_name: str,
    voice_enabled: bool,
) -> None:
    """Keep ``candidate_api_keys.voice_enabled`` aligned when that row exists."""
    p = (provider_name or "OpenAI").strip()
    try:
        db.execute(
            text(
                """
                UPDATE candidate_api_keys
                SET voice_enabled = :ve
                WHERE candidate_id = :cid
                  AND LOWER(provider_name) = LOWER(:p)
                """
            ),
            {"ve": bool(voice_enabled), "cid": candidate_id, "p": p},
        )
    except Exception:
        pass


_PROVIDER_ALIASES: Dict[str, str] = {
    "openai": "OpenAI",
    "gpt": "OpenAI",
    "claude": "Claude",
    "anthropic": "Claude",
    "mistral": "Mistral",
    "gemini": "Gemini",
    "google": "Gemini",
    "groq": "Groq",
    "grok": "Grok",
    "xai": "Grok",
    "deepseek": "DeepSeek",
    "openrouter": "OpenRouter",
    "llama": "Llama",
    "cohere": "Cohere",
    "together": "Together",
    "perplexity": "Perplexity",
    "ollama": "Ollama",
    "ollama (local)": "Ollama",
}

_DEFAULT_MODEL_BY_PROVIDER: Dict[str, str] = {
    "OpenAI": "gpt-4o",
    "Claude": "claude-3-7-sonnet-20250219",
    "Mistral": "mistral-large-latest",
    "Gemini": "gemini-2.0-flash",
    "Groq": "llama-3.3-70b-versatile",
    "Grok": "grok-2-1212",
    "DeepSeek": "deepseek-chat",
    "OpenRouter": "nvidia/nemotron-3.5-super-vl:free",
    "Ollama": "llama3",
}


def resolve_llm_key_mode(provider_name: Optional[str], model_name: Optional[str]) -> str:
    """Derive 'free' vs 'paid' from existing provider_name and model_name columns."""
    prov = (provider_name or "").strip().lower()
    model = (model_name or "").strip().lower()
    if prov == "openrouter" and (not model or model.endswith(":free")):
        return "free"
    return "paid"


def normalize_llm_provider_name(provider_name: str) -> str:
    k = (provider_name or "").strip().lower()
    if k in _PROVIDER_ALIASES:
        return _PROVIDER_ALIASES[k]
    return (provider_name or "OpenAI").strip()


def _default_model_for_provider(provider: str) -> str:
    return _DEFAULT_MODEL_BY_PROVIDER.get(provider, "gpt-4o")


def _find_key_row_for_provider(
    db: Session,
    candidate_id: int,
    provider_name: str,
    *,
    exclude_key_id: Optional[int] = None,
) -> Optional[CandidateLlmApiKeyORM]:
    """Latest row for this candidate + provider (canonical name), optionally excluding one id."""
    provider = normalize_llm_provider_name(provider_name)
    q = db.query(CandidateLlmApiKeyORM).filter(
        CandidateLlmApiKeyORM.candidate_id == candidate_id,
        func.lower(CandidateLlmApiKeyORM.provider_name) == provider.lower(),
    )
    if exclude_key_id is not None:
        q = q.filter(CandidateLlmApiKeyORM.id != exclude_key_id)
    return q.order_by(CandidateLlmApiKeyORM.id.desc()).first()


def _enforce_openrouter_free_eval_model(provider: str, model_name: Optional[str]) -> str:
    """For OpenRouter free mode, always enforce nvidia/nemotron-3.5-super-vl:free as the eval model."""
    m = (model_name or "").strip()
    if provider == "OpenRouter" and (
        not m
        or m.lower().endswith(":free")
        or m.lower().startswith("fish-audio/")
    ):
        return _DEFAULT_MODEL_BY_PROVIDER["OpenRouter"]
    return m or _default_model_for_provider(provider)


def create_candidate_llm_key_to_db(
    db: Session,
    current_user: AuthUserORM,
    provider_name: str,
    api_key: Optional[str] = None,
    model_name: Optional[str] = None,
    voice_enabled: bool = False,
    host_url: Optional[str] = None,
) -> int:
    """Insert a new LLM key (or Ollama Host URL) row."""
    if _provider_is_ollama(provider_name):
        provider = "Ollama"
        normalized_host = _normalize_ollama_host_url(host_url)
        candidate_id = _candidate_id_for_user(db, current_user)
        m = (model_name or "").strip() or _default_model_for_provider(provider)
        ve = bool(voice_enabled)
        encrypted_host = encrypt_api_key(normalized_host)
        row_kwargs: Dict[str, Any] = {
            "candidate_id": candidate_id,
            "provider_name": provider,
            "api_key": encrypted_host,
            "model_name": m,
        }
        if _llm_has_column(db, "voice_enabled"):
            row_kwargs["voice_enabled"] = ve
        if _llm_has_column(db, "created_at"):
            row_kwargs["created_at"] = datetime.now(timezone.utc)
        if _llm_has_column(db, "status"):
            row_kwargs["status"] = "inactive"
            row_kwargs["failure_reason"] = "Live validation skipped for Ollama (Local)"
            row_kwargs["last_validated_at"] = None
        if _llm_has_column(db, "is_default"):
            row_kwargs["is_default"] = False
        row = CandidateLlmApiKeyORM(**row_kwargs)
        db.add(row)
        db.flush()
        row_id = int(row.id)
        _sync_voice_enabled_to_api_keys(db, candidate_id, provider, ve)
        db.commit()
        ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
        return row_id

    key = (api_key or "").strip()
    if not key:
        raise ValueError("API key is required")

    from fapi.utils.llm_provider_registry import provider_registry
    detection = provider_registry.detect_and_validate(key, override_provider_id=provider_name)
    detected_prov = detection.get("detected_provider") or provider_name
    detected_model = model_name or detection.get("default_model") or _default_model_for_provider(detected_prov)
    val_status = detection.get("status") or "inactive"
    val_msg = detection.get("message")

    provider = normalize_llm_provider_name(detected_prov)
    candidate_id = _candidate_id_for_user(db, current_user)
    m = _enforce_openrouter_free_eval_model(provider, detected_model)
    ve = bool(voice_enabled)
    encrypted_key = encrypt_api_key(key)
    row_kwargs = {
        "candidate_id": candidate_id,
        "provider_name": provider,
        "api_key": encrypted_key,
        "model_name": m,
    }
    if _llm_has_column(db, "voice_enabled"):
        row_kwargs["voice_enabled"] = ve
    if _llm_has_column(db, "created_at"):
        row_kwargs["created_at"] = datetime.now(timezone.utc)
    if _llm_has_column(db, "status"):
        row_kwargs["status"] = val_status
        row_kwargs["failure_reason"] = val_msg if val_status != "active" else None
        row_kwargs["last_validated_at"] = datetime.now(timezone.utc)
    if _llm_has_column(db, "is_default"):
        row_kwargs["is_default"] = False
    row = CandidateLlmApiKeyORM(**row_kwargs)
    db.add(row)
    db.flush()
    row_id = int(row.id)
    _sync_voice_enabled_to_api_keys(db, candidate_id, provider, ve)
    db.commit()
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    return row_id


def update_candidate_llm_key_to_db(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
    provider_name: str,
    api_key: Optional[str] = None,
    model_name: Optional[str] = None,
    voice_enabled: bool = False,
    host_url: Optional[str] = None,
) -> None:
    """Update an existing LLM key row (or Ollama Host URL row)."""
    candidate_id = _candidate_id_for_user(db, current_user)
    r = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.id == key_id,
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")

    if _provider_is_ollama(provider_name):
        provider = "Ollama"
        m = (model_name or "").strip() or r.model_name or _default_model_for_provider(provider)
        trimmed_host = (host_url or "").strip()
        if trimmed_host:
            normalized_host = _normalize_ollama_host_url(trimmed_host)
            r.api_key = encrypt_api_key(normalized_host)
        elif _provider_is_ollama(r.provider_name) and _row_secret(r):
            pass
        else:
            raise ValueError("Host URL is required for Ollama (Local)")

        if _llm_has_column(db, "status"):
            r.status = "inactive"
            r.failure_reason = "Live validation skipped for Ollama (Local)"
            r.last_validated_at = None
        r.provider_name = provider
        r.model_name = m
        if _llm_has_column(db, "voice_enabled"):
            r.voice_enabled = bool(voice_enabled)
        _sync_voice_enabled_to_api_keys(db, candidate_id, provider, bool(voice_enabled))
        db.commit()
        return

    key = (api_key or "").strip()
    provider = normalize_llm_provider_name(provider_name)
    m = _enforce_openrouter_free_eval_model(provider, model_name or r.model_name)

    existing_secret = None if _provider_is_ollama(r.provider_name) else _row_secret(r)
    if not existing_secret and not key:
        raise ValueError("API key is required")

    if not key and provider != r.provider_name:
        key_to_validate = existing_secret
    else:
        key_to_validate = key

    if key_to_validate:
        from fapi.utils.llm_provider_registry import provider_registry
        detection = provider_registry.detect_and_validate(key_to_validate, override_provider_id=provider_name)
        if detection.get("detected_provider"):
            provider = normalize_llm_provider_name(detection["detected_provider"])
        if not model_name and detection.get("default_model"):
            m = detection["default_model"]
        if _llm_has_column(db, "status"):
            r.status = detection.get("status", "inactive")
            r.failure_reason = detection.get("message") if r.status != "active" else None
            r.last_validated_at = datetime.now(timezone.utc)
        if key:
            r.api_key = encrypt_api_key(key)

    r.provider_name = provider
    r.model_name = m
    if _llm_has_column(db, "voice_enabled"):
        r.voice_enabled = bool(voice_enabled)
    _sync_voice_enabled_to_api_keys(db, candidate_id, provider, bool(voice_enabled))
    db.commit()


def save_candidate_openai_key_to_db(
    db: Session,
    current_user: AuthUserORM,
    api_key: str,
    model_name: Optional[str] = None,
    voice_enabled: bool = False,
) -> None:
    """Legacy OpenAI save: update the latest OpenAI row in place, or insert if none (no deletes)."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError("API key is required")
    candidate_id = _candidate_id_for_user(db, current_user)
    existing = _find_key_row_for_provider(db, candidate_id, "OpenAI")
    if existing:
        update_candidate_llm_key_to_db(
            db,
            current_user,
            int(existing.id),
            "OpenAI",
            key,
            model_name,
            voice_enabled,
        )
    else:
        create_candidate_llm_key_to_db(
            db,
            current_user,
            "OpenAI",
            key,
            model_name,
            voice_enabled,
        )


def _candidate_id_for_user(db: Session, current_user: AuthUserORM) -> int:
    uname = (getattr(current_user, "uname", None) or "").strip()
    if not uname:
        raise LookupError("User session has no username")
    row = fetch_candidate_id_and_status_by_email(db, uname)
    if not row or row.candidateid is None:
        raise LookupError("No candidate profile linked to this account")
    return int(row.candidateid)


def _plaintext_api_key(raw: str) -> str:
    """Return usable API key text (plain or decrypted from Fernet storage)."""
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith(("sk-", "sk-ant-", "sk-proj-", "AIza", "gsk_", "xai-", "sk-or-", "sk-ds-", "msk-")):
        return s
    dec = decrypt_api_key(s)
    if dec and dec != "DECRYPTION_FAILED":
        return dec.strip()
    return s


def _row_secret(row: CandidateLlmApiKeyORM) -> Optional[str]:
    if row.api_key is None:
        return None
    s = _plaintext_api_key(str(row.api_key))
    return s or None


def get_stored_key_for_candidate_provider(
    db: Session,
    candidate_id: int,
    provider_name: str,
) -> Optional[str]:
    p = (provider_name or "").strip().lower()
    r = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
            func.lower(CandidateLlmApiKeyORM.provider_name) == p,
        )
        .order_by(CandidateLlmApiKeyORM.id.desc())
        .first()
    )
    if not r:
        return None
    return _row_secret(r)


def get_stored_key_for_validation(
    db: Session,
    candidate_id: int,
    key_id: int,
    provider_name: str,
) -> Optional[str]:
    """Resolve secret from ``candidate_llm_api_keys`` by id, then provider name."""
    if key_id > 0:
        r = (
            db.query(CandidateLlmApiKeyORM)
            .filter(
                CandidateLlmApiKeyORM.id == key_id,
                CandidateLlmApiKeyORM.candidate_id == candidate_id,
            )
            .first()
        )
        if r:
            secret = _row_secret(r)
            if secret:
                return secret
    return get_stored_key_for_candidate_provider(db, candidate_id, provider_name)


def list_candidate_llm_keys_for_user(
    db: Session,
    current_user: AuthUserORM,
) -> List[Dict[str, Any]]:
    """
    Masked rows from ``candidate_llm_api_keys`` where ``candidate_id`` matches
    ``candidate.id`` for the authenticated user's email (``authuser.uname``).
    """
    candidate_id = _candidate_id_for_user(db, current_user)
    api_keys_voice = _voice_enabled_by_provider_from_api_keys(db, candidate_id)
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    rows = _keys_for_candidate_id(db, candidate_id)
    key_ids = [int(r.id) for r in rows]
    if _llm_has_column(db, "is_default"):
        default_by_id = {int(r.id): bool(r.is_default) for r in rows}
    elif rows and len(rows) == 1:
        default_by_id = {key_ids[0]: True}
    else:
        default_by_id = _default_flags_for_keys(db, candidate_id, key_ids)

    out: List[Dict[str, Any]] = []
    for r in rows:
        secret = _row_secret(r)
        entry = getattr(r, "created_at", None)
        rid = int(r.id)
        prov_name = str(r.provider_name or "Unknown")
        is_ollama = _provider_is_ollama(prov_name)
        masked = "—" if is_ollama else (mask_openai_api_key(secret) if secret else "••••••••••••")
        mode = resolve_llm_key_mode(prov_name, r.model_name)
        out.append(
            {
                "id": rid,
                "provider_name": prov_name,
                "masked_key": masked,
                "api_key": None,
                "host_url": secret if is_ollama else None,
                "model_name": r.model_name,
                "mode": mode,
                "cost": mode,
                "entry_date": entry,
                "voice_enabled": _resolve_voice_enabled(r, api_keys_voice),
                "is_default": bool(default_by_id.get(rid, False)),
                "validation_status": getattr(r, "status", None) or "inactive",
                "validation_message": getattr(r, "failure_reason", None),
                "last_validated_at": getattr(r, "last_validated_at", None),
            }
        )
    return out


def get_active_llm_mode_for_user(
    db: Session,
    current_user: AuthUserORM,
) -> Dict[str, Any]:
    """Return active/default key provider, model, and free/paid mode for AI PrepTool chip."""
    rows = list_candidate_llm_keys_for_user(db, current_user)
    if not rows:
        return {
            "configured": False,
            "key_id": None,
            "provider_name": None,
            "model_name": None,
            "mode": None,
            "cost": None,
            "label": "Not configured",
        }
    active = next((r for r in rows if r.get("is_default")), rows[0])
    prov = active.get("provider_name") or "OpenAI"
    mode = active.get("mode") or "paid"
    mode_label = "Free" if mode == "free" else "Paid"
    return {
        "configured": True,
        "key_id": active.get("id"),
        "provider_name": prov,
        "model_name": active.get("model_name"),
        "mode": mode,
        "cost": mode,
        "label": f"{prov} · {mode_label}",
    }


def reveal_candidate_llm_key_by_id(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
) -> str:
    candidate_id = _candidate_id_for_user(db, current_user)
    r = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.id == key_id,
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
        )
        .first()
    )
    if not r or _provider_is_ollama(r.provider_name):
        raise LookupError("Key not found")
    secret = _row_secret(r)
    if not secret:
        raise LookupError("Key not found")
    return secret


def update_candidate_llm_key_voice_enabled(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
    voice_enabled: bool,
) -> None:
    """Update ``voice_enabled`` on ``candidate_llm_api_keys`` and sync ``candidate_api_keys``."""
    candidate_id = _candidate_id_for_user(db, current_user)
    r = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.id == key_id,
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")
    ve = bool(voice_enabled)
    if _llm_has_column(db, "voice_enabled"):
        r.voice_enabled = ve
    _sync_voice_enabled_to_api_keys(db, candidate_id, r.provider_name or "OpenAI", ve)
    db.commit()


def update_candidate_llm_key_is_default(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
    is_default: bool,
) -> None:
    candidate_id = _candidate_id_for_user(db, current_user)
    r = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.id == key_id,
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")
    if is_default:
        _set_default_key_for_candidate(db, candidate_id, key_id)
    elif _is_key_default(db, candidate_id, key_id):
        raise ValueError(
            "Cannot unset the default key. Set another key as default first."
        )
    db.commit()


def delete_candidate_llm_key_for_user(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
) -> None:
    candidate_id = _candidate_id_for_user(db, current_user)
    r = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.id == key_id,
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")
    db.delete(r)
    db.commit()
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)


def validate_llm_key_batch_for_user(
    db: Session,
    current_user: AuthUserORM,
    keys: List[Dict[str, Any]],
    session_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    from fapi.utils.llm_provider_registry import provider_registry
    from datetime import datetime, timezone

    del session_id  # unused; validation reads from DB
    candidate_id = _candidate_id_for_user(db, current_user)
    results: List[Dict[str, Any]] = []
    for item in keys:
        key_id = int(item.get("id", 0))
        provider = str(item.get("provider_name") or "")
        source = str(item.get("source") or "wbl").lower()
        if _provider_is_ollama(provider):
            results.append(
                {
                    "id": key_id,
                    "source": source,
                    "status": "inactive",
                    "message": "Live validation skipped for Ollama (Local)",
                }
            )
            continue
        raw = get_stored_key_for_validation(db, candidate_id, key_id, provider)
        if not raw:
            status, message = "inactive", "Key not found"
        else:
            detection = provider_registry.detect_and_validate(raw, override_provider_id=provider)
            status = detection.get("status") or "inactive"
            message = detection.get("message") or ""

        # Persist result back to DB — eliminates the need for localStorage cache
        row = None
        try:
            row = (
                db.query(CandidateLlmApiKeyORM)
                .filter(
                    CandidateLlmApiKeyORM.id == key_id,
                    CandidateLlmApiKeyORM.candidate_id == candidate_id,
                )
                .first()
            )
            if row:
                row.status = status
                row.failure_reason = message if status != "active" else None
                row.failure_code = None
                row.last_validated_at = datetime.now(timezone.utc)
                db.commit()
        except Exception:
            db.rollback()
            if row:
                db.expire(row)

        results.append(
            {
                "id": key_id,
                "source": source,
                "status": status,
                "message": message,
            }
        )

    # Automatically shift default to first active key if current default became invalid/inactive
    try:
        ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    except Exception:
        pass

    return results


def finish_setup_for_user(
    db: Session,
    current_user: AuthUserORM,
) -> Dict[str, Any]:
    from fapi.utils.llm_provider_registry import provider_registry
    candidate_id = _candidate_id_for_user(db, current_user)
    
    keys = (
        db.query(CandidateLlmApiKeyORM)
        .filter(CandidateLlmApiKeyORM.candidate_id == candidate_id)
        .all()
    )
    if not keys:
        return {
            "setup_complete": False,
            "error_code": "NO_USABLE_LLM_KEY",
            "error": "No LLM API keys found. Add and validate at least one usable LLM key to complete your profile setup.",
        }

    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    default_row = _default_llm_key_row(db, candidate_id)

    usable_keys = [k for k in keys if _is_row_usable_for_setup(k)]
    if not usable_keys:
        return {
            "setup_complete": False,
            "error_code": "NO_USABLE_LLM_KEY",
            "error": "A valid and usable LLM API key is required to complete setup.",
        }

    if not default_row or not _is_row_usable_for_setup(default_row):
        default_row = usable_keys[0]
        default_row.is_default = True
        db.commit()

    secret = _row_secret(default_row)
    if not secret:
        return {
            "setup_complete": False,
            "error_code": "NO_USABLE_LLM_KEY",
            "error": "The selected default LLM API key has an invalid format or is empty.",
        }

    if _provider_is_ollama(default_row.provider_name):
        return {"setup_complete": True}

    detection = provider_registry.detect_and_validate(secret, override_provider_id=default_row.provider_name)
    status = detection.get("status") or "inactive"
    message = detection.get("message") or ""
    if status == "active":
        return {"setup_complete": True}
    else:
        default_row.status = status
        db.commit()
        ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
        new_default = _default_llm_key_row(db, candidate_id)
        if new_default and _is_row_usable_for_setup(new_default):
            new_secret = _row_secret(new_default)
            if new_secret:
                if _provider_is_ollama(new_default.provider_name):
                    return {"setup_complete": True}
                det2 = provider_registry.detect_and_validate(new_secret, override_provider_id=new_default.provider_name)
                st2 = det2.get("status") or "inactive"
                msg2 = det2.get("message") or ""
                if st2 == "active":
                    return {"setup_complete": True}
        return {
            "setup_complete": False,
            "error_code": "NO_USABLE_LLM_KEY",
            "error": f"LLM API key validation failed: {message}",
        }
async def test_llm_key_for_user(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
) -> Dict[str, Any]:
    """Run a live structured-prompt inference test against the key's configured model(s)."""
    from datetime import datetime, timezone
    from fapi.ai_prep.clients.llm_client import (
        LLMAuthenticationError,
        test_llm_connection,
    )
    from fapi.utils.llm_provider_registry import OpenRouterProvider

    candidate_id = _candidate_id_for_user(db, current_user)
    row = (
        db.query(CandidateLlmApiKeyORM)
        .filter(
            CandidateLlmApiKeyORM.id == key_id,
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
        )
        .first()
    )
    if not row:
        raise LookupError("LLM API key not found")

    secret = _row_secret(row)
    if not secret:
        raise ValueError("Stored LLM API key is empty")

    provider = normalize_llm_provider_name(row.provider_name)
    client_provider_map = {
        "OpenAI": "openai",
        "Claude": "anthropic",
        "Gemini": "gemini",
        "Groq": "groq",
        "DeepSeek": "deepseek",
        "OpenRouter": "openrouter",
        "Mistral": "mistral",
        "Grok": "xai",
        "Together": "together",
        "Perplexity": "perplexity",
    }
    client_provider = client_provider_map.get(provider, provider.lower())

    primary_model = (row.model_name or "").strip() or _default_model_for_provider(provider)
    if provider == "OpenRouter":
        primary_model = _enforce_openrouter_free_eval_model(provider, primary_model)
    models_to_test: List[str] = [primary_model]
    if provider == "OpenRouter":
        for fm in OpenRouterProvider.free_models:
            if not fm.lower().startswith("fish-audio/") and fm not in models_to_test:
                models_to_test.append(fm)

    results: List[Dict[str, Any]] = []
    account_credits: Optional[Dict[str, Any]] = None
    requests_remaining: Optional[int] = None
    saw_auth_error = False

    for model_id in models_to_test:
        try:
            res = await test_llm_connection(
                api_key=secret,
                provider=client_provider,
                model=model_id,
                timeout_seconds=30.0,
            )
            if account_credits is None and res.get("account_credits") is not None:
                account_credits = res.get("account_credits")
            if requests_remaining is None and res.get("requests_remaining") is not None:
                requests_remaining = res.get("requests_remaining")

            results.append(
                {
                    "model": model_id,
                    "success": bool(res.get("success")),
                    "error": None,
                }
            )
        except LLMAuthenticationError as exc:
            saw_auth_error = True
            results.append(
                {
                    "model": model_id,
                    "success": False,
                    "error": str(exc),
                }
            )
        except Exception as exc:
            results.append(
                {
                    "model": model_id,
                    "success": False,
                    "error": str(exc),
                }
            )

    passed = [r for r in results if r["success"]]
    overall_success = len(passed) > 0
    if overall_success and len(passed) == len(results):
        summary_msg = f"All {len(results)} model(s) passed live prompt test."
    elif overall_success:
        summary_msg = f"{len(passed)}/{len(results)} model(s) passed live prompt test."
    else:
        first_err = next((r["error"] for r in results if r.get("error")), "Model test failed")
        summary_msg = f"Live prompt test failed: {first_err}"

    try:
        row.status = "active" if overall_success else ("invalid" if saw_auth_error else "inactive")
        row.failure_reason = None if overall_success else summary_msg[:500]
        row.last_validated_at = datetime.now(timezone.utc)
        db.commit()
    except Exception:
        db.rollback()
        db.expire(row)

    return {
        "id": key_id,
        "provider_name": provider,
        "overall_success": overall_success,
        "message": summary_msg,
        "account_credits": account_credits,
        "requests_remaining": requests_remaining,
        "results": results,
    }
