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

from fapi.db.models import AuthUserORM, CandidateLlmApiKeyORM, GuestLlmApiKeyORM
from fapi.utils.db_queries import fetch_candidate_id_and_status_by_email
from fapi.utils.encryption_utils import decrypt_api_key, encrypt_api_key


def _llm_model_and_owner(owner_id: int):
    """Return (ORM class, owner FK column, positive key id) for candidate (>0) or guest (<0)."""
    if owner_id < 0:
        return GuestLlmApiKeyORM, GuestLlmApiKeyORM.authuser_id, -int(owner_id)
    return CandidateLlmApiKeyORM, CandidateLlmApiKeyORM.candidate_id, int(owner_id)


def _owner_field_name(owner_id: int) -> str:
    return "authuser_id" if owner_id < 0 else "candidate_id"


def _is_guest_user(current_user: AuthUserORM) -> bool:
    role = getattr(current_user, "role", None)
    if hasattr(role, "value"):
        role = role.value
    return str(role or "").lower().strip() == "guest"


def _optional_owner_id_for_user(db: Session, current_user: AuthUserORM) -> Optional[int]:
    """Return +candidate.id for candidates, or -authuser.id for authenticated guests."""
    uname = (getattr(current_user, "uname", None) or "").strip()
    if uname:
        row = fetch_candidate_id_and_status_by_email(db, uname)
        if row and row.candidateid is not None:
            return int(row.candidateid)
    if _is_guest_user(current_user) and getattr(current_user, "id", None) is not None:
        return -int(current_user.id)
    return None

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


def _keys_for_candidate_id(
    db: Session,
    candidate_id: int,
) -> List[Any]:
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    return (
        db.query(model_cls)
        .filter(owner_col == raw_id)
        .order_by(model_cls.id.desc())
        .all()
    )


def ensure_default_llm_key_for_candidate(
    db: Session,
    candidate_id: int,
    *,
    commit: bool = False,
) -> None:
    """Ensures a default key exists.
    If the current default key is already active, keep it as default.
    Only if the current default key is missing or invalid/inactive, switch to the first active key.
    """
    rows = _keys_for_candidate_id(db, candidate_id)
    if not rows or not _llm_has_column(db, "is_default"):
        return

    current_default = None
    first_active_key = None

    for r in rows:
        st = (getattr(r, "status", None) or "").lower()
        if st == "active" and first_active_key is None:
            first_active_key = r
        if bool(r.is_default):
            current_default = r

    # 1. If current default key exists and is ACTIVE, DO NOT SWITCH!
    if current_default and (getattr(current_default, "status", None) or "").lower() == "active":
        if commit:
            db.commit()
        return

    # 2. Current default is missing or NOT active — switch to first active key if available
    if first_active_key:
        _set_default_key_for_candidate(db, candidate_id, int(first_active_key.id))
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
) -> Optional[Any]:
    """Row marked default, or the only key when exactly one exists."""
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    if candidate_id < 0 or _llm_has_column(db, "is_default"):
        r = (
            db.query(model_cls)
            .filter(
                owner_col == raw_id,
                model_cls.is_default.is_(True),
            )
            .order_by(model_cls.id.desc())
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
    """Whether an OpenAI key row exists for the authenticated user, masked hint, and row id."""
    candidate_id = _optional_owner_id_for_user(db, current_user)
    if candidate_id is None:
        return False, None, None
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    default_row = _default_llm_key_row(db, candidate_id)
    r = default_row
    if r and not _provider_is_openai(r.provider_name):
        model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
        r = (
            db.query(model_cls)
            .filter(
                owner_col == raw_id,
                func.lower(model_cls.provider_name) == "openai",
            )
            .order_by(model_cls.id.desc())
            .first()
        )
    if not r:
        return False, None, None
    secret = _row_secret(r)
    if not secret:
        return False, None, None
    return True, mask_openai_api_key(secret), int(r.id)


def get_stored_openai_key_for_owner(db: Session, current_user: AuthUserORM) -> Optional[str]:
    """Full OpenAI API key from stored keys for the authenticated candidate or guest."""
    owner_id = _optional_owner_id_for_user(db, current_user)
    if owner_id is None:
        return None
    return _openai_key_for_candidate_id(db, owner_id)


def candidate_has_openai_key_in_db(db: Session, current_user: AuthUserORM) -> bool:
    """True if the authenticated candidate or guest has a non-empty OpenAI key stored."""
    owner_id = _optional_owner_id_for_user(db, current_user)
    if owner_id is None:
        return False
    raw = _openai_key_for_candidate_id(db, owner_id)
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
    if candidate_id < 0:
        rows = (
            db.query(GuestLlmApiKeyORM.id, GuestLlmApiKeyORM.is_default)
            .filter(GuestLlmApiKeyORM.authuser_id == -int(candidate_id))
            .all()
        )
        wanted = {int(i) for i in key_ids}
        return {int(r[0]): bool(r[1]) for r in rows if int(r[0]) in wanted}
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
    if candidate_id < 0:
        return (
            db.query(GuestLlmApiKeyORM.id)
            .filter(
                GuestLlmApiKeyORM.authuser_id == -int(candidate_id),
                GuestLlmApiKeyORM.is_default.is_(True),
            )
            .first()
            is not None
        )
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
    """Mark one row as default and clear default on all other keys for this candidate or guest."""
    if candidate_id < 0:
        raw_id = -int(candidate_id)
        db.query(GuestLlmApiKeyORM).filter(
            GuestLlmApiKeyORM.authuser_id == raw_id,
            GuestLlmApiKeyORM.id != key_id,
        ).update({GuestLlmApiKeyORM.is_default: False})
        db.query(GuestLlmApiKeyORM).filter(
            GuestLlmApiKeyORM.authuser_id == raw_id,
            GuestLlmApiKeyORM.id == key_id,
        ).update({GuestLlmApiKeyORM.is_default: True})
        return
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
    if candidate_id < 0:
        row = (
            db.query(GuestLlmApiKeyORM.is_default)
            .filter(
                GuestLlmApiKeyORM.authuser_id == -int(candidate_id),
                GuestLlmApiKeyORM.id == key_id,
            )
            .first()
        )
        return bool(row[0]) if row else False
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
    if candidate_id < 0:
        return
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
}

_DEFAULT_MODEL_BY_PROVIDER: Dict[str, str] = {
    "OpenAI": "gpt-4o",
    "Claude": "claude-3-7-sonnet-20250219",
    "Mistral": "mistral-large-latest",
    "Gemini": "gemini-2.0-flash",
    "Groq": "llama-3.3-70b-versatile",
    "Grok": "grok-2-1212",
    "DeepSeek": "deepseek-chat",
    "OpenRouter": "openai/gpt-4o",
}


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
) -> Optional[Any]:
    """Latest row for this owner + provider (canonical name), optionally excluding one id."""
    provider = normalize_llm_provider_name(provider_name)
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    q = db.query(model_cls).filter(
        owner_col == raw_id,
        func.lower(model_cls.provider_name) == provider.lower(),
    )
    if exclude_key_id is not None:
        q = q.filter(model_cls.id != exclude_key_id)
    return q.order_by(model_cls.id.desc()).first()


def create_candidate_llm_key_to_db(
    db: Session,
    current_user: AuthUserORM,
    provider_name: str,
    api_key: str,
    model_name: Optional[str] = None,
    voice_enabled: bool = False,
) -> int:
    """Insert a new LLM key row with auto-detected provider & model."""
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
    model_cls, _, raw_id = _llm_model_and_owner(candidate_id)
    owner_field = _owner_field_name(candidate_id)
    is_guest = candidate_id < 0
    m = (detected_model or _default_model_for_provider(provider)).strip()
    ve = bool(voice_enabled)
    encrypted_key = encrypt_api_key(key)
    row_kwargs: Dict[str, Any] = {
        owner_field: raw_id,
        "provider_name": provider,
        "api_key": encrypted_key,
        "model_name": m,
    }
    if is_guest or _llm_has_column(db, "voice_enabled"):
        row_kwargs["voice_enabled"] = ve
    if is_guest or _llm_has_column(db, "created_at"):
        row_kwargs["created_at"] = datetime.now(timezone.utc)
    if is_guest or _llm_has_column(db, "status"):
        row_kwargs["status"] = val_status
        row_kwargs["failure_reason"] = val_msg if val_status != "active" else None
        row_kwargs["last_validated_at"] = datetime.now(timezone.utc)
    if is_guest or _llm_has_column(db, "is_default"):
        row_kwargs["is_default"] = False
    row = model_cls(**row_kwargs)
    db.add(row)
    db.flush()
    row_id = int(row.id)
    _sync_voice_enabled_to_api_keys(db, candidate_id, provider, ve)
    db.commit()
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    try:
        from fapi.core.cache import invalidate_cache
        invalidate_cache("aiprep")
    except Exception:
        pass
    return row_id


def update_candidate_llm_key_to_db(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
    provider_name: str,
    api_key: Optional[str] = None,
    model_name: Optional[str] = None,
    voice_enabled: bool = False,
) -> None:
    """Update an existing LLM key row (API key optional — keeps current when omitted)."""
    candidate_id = _candidate_id_for_user(db, current_user)
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    is_guest = candidate_id < 0
    r = (
        db.query(model_cls)
        .filter(
            model_cls.id == key_id,
            owner_col == raw_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")
    key = (api_key or "").strip()
    provider = normalize_llm_provider_name(provider_name)
    m = (model_name or r.model_name or _default_model_for_provider(provider)).strip()

    existing_secret = _row_secret(r)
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
        if is_guest or _llm_has_column(db, "status"):
            r.status = detection.get("status", "inactive")
            r.failure_reason = detection.get("message") if r.status != "active" else None
            r.last_validated_at = datetime.now(timezone.utc)
        if key:
            r.api_key = encrypt_api_key(key)

    r.provider_name = provider
    r.model_name = m
    if is_guest or _llm_has_column(db, "voice_enabled"):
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
    owner_id = _optional_owner_id_for_user(db, current_user)
    if owner_id is None:
        uname = (getattr(current_user, "uname", None) or "").strip()
        if not uname:
            raise LookupError("User session has no username")
        raise LookupError("No candidate profile linked to this account")
    return owner_id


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
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    r = (
        db.query(model_cls)
        .filter(
            owner_col == raw_id,
            func.lower(model_cls.provider_name) == p,
        )
        .order_by(model_cls.id.desc())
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
    """Resolve secret from stored LLM keys by id, then provider name."""
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    if key_id > 0:
        r = (
            db.query(model_cls)
            .filter(
                model_cls.id == key_id,
                owner_col == raw_id,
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
    Masked rows from candidate_llm_api_keys or guest_llm_api_keys for the authenticated user.
    """
    candidate_id = _candidate_id_for_user(db, current_user)
    api_keys_voice = {} if candidate_id < 0 else _voice_enabled_by_provider_from_api_keys(db, candidate_id)
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    rows = _keys_for_candidate_id(db, candidate_id)
    key_ids = [int(r.id) for r in rows]
    if candidate_id < 0 or _llm_has_column(db, "is_default"):
        default_by_id = {int(r.id): bool(r.is_default) for r in rows}
    elif rows and len(rows) == 1:
        default_by_id = {key_ids[0]: True}
    else:
        default_by_id = _default_flags_for_keys(db, candidate_id, key_ids)

    out: List[Dict[str, Any]] = []
    for r in rows:
        secret = _row_secret(r)
        masked = mask_openai_api_key(secret) if secret else ""
        entry = getattr(r, "created_at", None)
        rid = int(r.id)
        out.append(
            {
                "id": rid,
                "provider_name": str(r.provider_name or "Unknown"),
                "masked_key": masked or "••••••••••••",
                "api_key": None,
                "model_name": r.model_name,
                "entry_date": entry,
                "voice_enabled": bool(r.voice_enabled) if candidate_id < 0 else _resolve_voice_enabled(r, api_keys_voice),
                "is_default": bool(default_by_id.get(rid, False)),
                "validation_status": getattr(r, "status", None) or "inactive",
                "validation_message": getattr(r, "failure_reason", None),
                "last_validated_at": getattr(r, "last_validated_at", None),
            }
        )
    return out


def reveal_candidate_llm_key_by_id(
    db: Session,
    current_user: AuthUserORM,
    key_id: int,
) -> str:
    candidate_id = _candidate_id_for_user(db, current_user)
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    r = (
        db.query(model_cls)
        .filter(
            model_cls.id == key_id,
            owner_col == raw_id,
        )
        .first()
    )
    if not r:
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
    """Update ``voice_enabled`` on stored LLM key and sync ``candidate_api_keys`` for candidates."""
    candidate_id = _candidate_id_for_user(db, current_user)
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    r = (
        db.query(model_cls)
        .filter(
            model_cls.id == key_id,
            owner_col == raw_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")
    ve = bool(voice_enabled)
    if candidate_id < 0 or _llm_has_column(db, "voice_enabled"):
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
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    r = (
        db.query(model_cls)
        .filter(
            model_cls.id == key_id,
            owner_col == raw_id,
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
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    r = (
        db.query(model_cls)
        .filter(
            model_cls.id == key_id,
            owner_col == raw_id,
        )
        .first()
    )
    if not r:
        raise LookupError("Key not found")
    db.delete(r)
    db.commit()
    ensure_default_llm_key_for_candidate(db, candidate_id, commit=True)
    try:
        from fapi.core.cache import invalidate_cache
        invalidate_cache("aiprep")
    except Exception:
        pass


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
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)
    results: List[Dict[str, Any]] = []
    for item in keys:
        key_id = int(item.get("id", 0))
        provider = str(item.get("provider_name") or "")
        source = str(item.get("source") or "wbl").lower()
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
                db.query(model_cls)
                .filter(
                    model_cls.id == key_id,
                    owner_col == raw_id,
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
    try:
        from fapi.core.cache import invalidate_cache
        invalidate_cache("aiprep")
    except Exception:
        pass

    return results


def finish_setup_for_user(
    db: Session,
    current_user: AuthUserORM,
) -> Dict[str, Any]:
    from fapi.utils.llm_provider_registry import provider_registry
    candidate_id = _candidate_id_for_user(db, current_user)
    model_cls, owner_col, raw_id = _llm_model_and_owner(candidate_id)

    keys = (
        db.query(model_cls)
        .filter(owner_col == raw_id)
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
    
    active_keys = [k for k in keys if k.status == "active"]
    if not active_keys:
        return {
            "setup_complete": False,
            "error_code": "NO_USABLE_LLM_KEY",
            "error": "A valid and usable LLM API key is required to complete setup.",
        }

    if not default_row or default_row.status != "active":
        default_row = active_keys[0]
        default_row.is_default = True
        db.commit()

    secret = _row_secret(default_row)
    if not secret:
        return {
            "setup_complete": False,
            "error_code": "NO_USABLE_LLM_KEY",
            "error": "The selected default LLM API key has an invalid format or is empty.",
        }
        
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
        if new_default and new_default.status == "active":
            new_secret = _row_secret(new_default)
            if new_secret:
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
