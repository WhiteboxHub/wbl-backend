import os
import json
from pathlib import Path
from typing import Any, Optional, List
import logging

with open(os.path.join(os.path.dirname(__file__), "resume_parser_prompt.txt"), "r") as f:
    RESUME_PARSER_SYSTEM_PROMPT = f.read()

from fapi.db.database import get_db
from fastapi import HTTPException
from fapi.db.models import CandidateORM, CandidateMarketingORM, CandidateLlmApiKeyORM

logger = logging.getLogger(__name__)

def parse_pdf(file_path: str) -> str:
    import fitz  # PyMuPDF
    text = []
    with fitz.open(file_path) as doc:
        for page in doc:
            page_text = page.get_text()
            links = page.get_links()
            for link in links:
                if 'uri' in link:
                    page_text += f"\n[Link found in document: {link['uri']}]"
            text.append(page_text)
    return "\n".join(text).strip()

def parse_docx(file_path: str) -> str:
    from docx import Document
    doc = Document(file_path)
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n".join(paragraphs).strip()

def parse_json(file_path: str) -> str:
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return json.dumps(data, indent=2)

def parse_resume(file_path: str) -> str:
    ext = Path(file_path).suffix.lower()
    if ext == ".pdf":
        return parse_pdf(file_path)
    elif ext in (".docx", ".doc"):
        return parse_docx(file_path)
    elif ext == ".json":
        return parse_json(file_path)
    else:
        raise ValueError(f"Unsupported file format: {ext}. Please upload a PDF, DOCX, or JSON.")

def generate_fallback_template(candidate_name: str, candidate_email: str, candidate_phone: str) -> dict:
    first_name = ""
    last_name = ""
    if candidate_name:
        parts = candidate_name.strip().split()
        if len(parts) > 0:
            first_name = parts[0]
            if len(parts) > 1:
                last_name = " ".join(parts[1:])
            else:
                last_name = ""
    return {
        "personal": {
            "first_name": first_name or "First",
            "last_name": last_name or "Last",
            "email": candidate_email or "email@example.com",
            "phone": candidate_phone or "+1 (123) 456-7890",
            "location": "City, State, Country",
            "linkedin": "https://www.linkedin.com/in/yourprofile",
            "github": "https://github.com/yourprofile"
        },
        "education": [
            {
                "degree": "Degree / Field of Study (e.g., Bachelor of Science)",
                "institution": "University / Institution Name",
                "location": "City, State",
                "start_date": "YYYY-MM",
                "end_date": "YYYY-MM"
            }
        ],
        "experience": [
            {
                "company": "Company Name Placeholder",
                "title": "Your Role / Position",
                "location": "City, State",
                "start_date": "YYYY-MM",
                "end_date": "Present",
                "description": "Brief summary of your role and responsibilities.",
                "achievements": [
                    "Designed and implemented high-performance backend systems and APIs."
                ]
            }
        ],
        "skills": [
            "Python",
            "JavaScript",
            "SQL",
            "Docker",
            "Git"
        ]
    }

def _resolve_llm_provider_and_model(
    provider_name: Optional[str],
    model_name: Optional[str],
    api_key: str,
) -> tuple[str, Optional[str]]:
    """Normalize stored provider/model and enforce OpenRouter Free mode when applicable."""
    from fapi.ai_prep.clients.llm_client import (
        DEFAULT_MODELS,
        detect_provider_from_key,
        enforce_llm_config,
    )

    raw = (provider_name or "").strip().lower()
    alias_map = {
        "openai": "openai",
        "gpt": "openai",
        "gemini": "gemini",
        "google": "gemini",
        "claude": "anthropic",
        "anthropic": "anthropic",
        "openrouter": "openrouter",
        "openrouter (free)": "openrouter",
        "groq": "groq",
        "deepseek": "deepseek",
        "mistral": "mistral",
        "grok": "xai",
        "xai": "xai",
        "together": "together",
        "perplexity": "perplexity",
    }
    if raw in alias_map:
        resolved_provider = alias_map[raw]
    elif raw in DEFAULT_MODELS:
        resolved_provider = raw
    else:
        resolved_provider = detect_provider_from_key(api_key)

    cleaned_model = (model_name or "").strip() or None
    enforced = enforce_llm_config(
        {
            "provider": resolved_provider,
            "model": cleaned_model,
            "api_key": api_key,
        }
    ) or {}
    return enforced.get("provider") or resolved_provider, enforced.get("model") or cleaned_model


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


def _run_async_coro(coro_factory):
    """Run an async coroutine safely from synchronous code whether or not an event loop is active."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro_factory()).result()


def extract_latest_company_bg(
    user_id: str,
    resume_json: dict,
    api_key: str,
    provider: str = "openai",
    model: Optional[str] = None,
):
    from fapi.ai_prep.clients.llm_client import call_llm
    from fapi.db.database import engine
    from fapi.db.models import AiPrepToolProjectContextORM
    from sqlalchemy.orm import Session

    prompt = f"""
    Extract the candidate's latest project details from the following resume JSON to populate an 18-field project explanation form.
    Return ONLY a JSON object with the following keys, populated with information if found in the resume, otherwise leave them as empty strings:
    - company_name
    - domain
    - background (1-2 sentences summarizing their experience)
    - skills (a list of strings)
    - product
    - architecture
    - business_value
    - role
    - business_problem
    - previous_system
    - key_problems
    - ai_techniques
    - agent_usage (must be exactly 'Agent', 'Hybrid', or 'None')
    - impact
    - evaluation_approach
    - challenges_learnings
    - learnings
    - future_roadmap

    Resume:
    {json.dumps(resume_json)[:5000]}
    """

    try:
        resolved_provider, resolved_model = _resolve_llm_provider_and_model(provider, model, api_key)

        res_str = _run_async_coro(
            lambda: call_llm(
                api_key=api_key,
                provider=resolved_provider,
                model=resolved_model,
                system_prompt="You are an expert resume parser.",
                user_prompt=prompt,
                response_format="json_object",
            )
        )

        data = json.loads(_strip_json_fences(res_str))
        company_name     = data.get("company_name", "")
        domain           = data.get("domain", "")
        background       = data.get("background", "")
        skills           = data.get("skills", [])
        product          = data.get("product", "")
        architecture     = data.get("architecture", "")
        business_value   = data.get("business_value", "")
        role             = data.get("role", "")
        business_problem = data.get("business_problem", "")
        previous_system  = data.get("previous_system", "")
        key_problems     = data.get("key_problems", "")
        ai_techniques    = data.get("ai_techniques", "")
        agent_usage      = data.get("agent_usage", "None")
        impact           = data.get("impact", "")
        evaluation_approach   = data.get("evaluation_approach", "")
        challenges_learnings  = data.get("challenges_learnings", "")
        learnings        = data.get("learnings", "")
        future_roadmap   = data.get("future_roadmap", "")

        if company_name or domain or product:
            try:
                with Session(engine) as session:
                    marketing_id = int(user_id)
                    marketing_id_str = str(marketing_id)
                    existing = session.query(AiPrepToolProjectContextORM).filter(AiPrepToolProjectContextORM.user_id == marketing_id_str).first()
                    fields = {
                        "company_name": company_name, "domain": domain, "product": product,
                        "business_problem": business_problem, "previous_system": previous_system,
                        "key_problems": key_problems, "ai_techniques": ai_techniques,
                        "agent_usage": agent_usage, "impact": impact,
                        "evaluation_approach": evaluation_approach, "challenges_learnings": challenges_learnings,
                        "learnings": learnings, "future_roadmap": future_roadmap,
                        "background": background, "skills": json.dumps(skills),
                        "architecture": architecture, "business_value": business_value, "role": role
                    }
                    if existing:
                        for k, v in fields.items(): setattr(existing, k, v)
                    else:
                        new_ctx = AiPrepToolProjectContextORM(user_id=marketing_id_str, **fields)
                        session.add(new_ctx)
                    session.commit()
            except Exception as e:
                logger.error(f"Failed to update project context DB: {e}")
    except Exception as e:
        logger.error(f"Background extraction failed: {str(e)}")

def process_resume_parsing(content: bytes, filename: str, candidate_id: int, marketing_id: int, db) -> dict:
    import tempfile
    from fapi.utils.encryption_utils import decrypt_api_key
    from fapi.ai_prep.clients.llm_client import (
        LLMAuthenticationError,
        LLMClientError,
        LLMRateLimitError,
        LLMTimeoutError,
        call_llm,
    )
    from fapi.db.models import CandidateLlmApiKeyORM

    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(filename)[1]) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        extracted_text = parse_resume(tmp_path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to extract text from binary resume: {str(e)}")
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass

    if not extracted_text.strip():
        raise HTTPException(status_code=400, detail="The uploaded file contains no readable text content.")

    keys = (
        db.query(CandidateLlmApiKeyORM)
        .filter(CandidateLlmApiKeyORM.candidate_id == candidate_id)
        .order_by(
            CandidateLlmApiKeyORM.is_default.desc(),
            CandidateLlmApiKeyORM.updated_at.desc(),
            CandidateLlmApiKeyORM.id.desc(),
        )
        .all()
    )

    if not keys:
        raise HTTPException(
            status_code=400,
            detail="No active LLM API key configured. Please set up your LLM key in 'My LLM Setup' first.",
        )

    status_priority = {"active": 0, "inactive": 1}
    keys = sorted(
        keys,
        key=lambda k: status_priority.get((getattr(k, "status", None) or "inactive").lower(), 2),
    )

    system_prompt = RESUME_PARSER_SYSTEM_PROMPT
    used_provider = None
    used_model = None
    used_api_key = None
    use_fallback = True

    last_error = None
    last_exc: Optional[Exception] = None
    for idx, key_obj in enumerate(keys):
        decrypted_key = decrypt_api_key(key_obj.api_key)
        if not decrypted_key or decrypted_key == "DECRYPTION_FAILED":
            continue

        provider, model = _resolve_llm_provider_and_model(
            key_obj.provider_name,
            getattr(key_obj, "model_name", None),
            decrypted_key,
        )

        try:
            logger.info(f"Attempting parse with key {idx+1}/{len(keys)} (Provider: {provider}, Model: {model})...")
            parsed_json_str = _run_async_coro(
                lambda: call_llm(
                    api_key=decrypted_key,
                    provider=provider,
                    model=model,
                    system_prompt=system_prompt,
                    user_prompt=extracted_text,
                    response_format="json_object",
                )
            )
            used_api_key = decrypted_key
            used_provider = provider
            used_model = model
            use_fallback = False
            logger.info(f"Successfully parsed resume using candidate key {idx+1}!")
            break
        except Exception as e:
            import traceback
            traceback.print_exc()
            last_error = str(e)
            last_exc = e
            logger.warning(f"Candidate key {idx+1} failed: {e}")
            continue

    if use_fallback:
        if last_error is None:
            raise HTTPException(
                status_code=400,
                detail="Configured LLM API keys could not be decrypted. Please re-save your API key.",
            )
        detail = f"All candidate LLM API keys failed. Last error: {last_error}"
        if isinstance(last_exc, LLMAuthenticationError):
            raise HTTPException(status_code=400, detail=detail)
        if isinstance(last_exc, LLMRateLimitError):
            raise HTTPException(status_code=429, detail=detail)
        if isinstance(last_exc, LLMTimeoutError):
            raise HTTPException(status_code=504, detail=detail)
        if isinstance(last_exc, LLMClientError):
            raise HTTPException(status_code=502, detail=detail)
        raise HTTPException(status_code=400, detail=detail)
    else:
        try:
            parsed_json = json.loads(_strip_json_fences(parsed_json_str))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"LLM returned invalid JSON: {str(e)}")

    parsed_json["_meta_filename"] = filename

    # Fire off bg task for context extraction if a valid key was used
    if not use_fallback and used_api_key:
        def run_bg():
            extract_latest_company_bg(
                str(marketing_id),
                parsed_json,
                used_api_key,
                used_provider,
                used_model,
            )

        try:
            import threading
            t = threading.Thread(target=run_bg)
            t.start()
        except Exception as e:
            logger.error(f"Failed to start bg thread: {e}")

    return parsed_json

def _get_candidate_id(db, user_email: str) -> int:
    from sqlalchemy import text
    from fapi.db.models import CandidateORM, AuthUserORM
    row = (
        db.query(CandidateORM.id)
        .execution_options(include_guests=True)
        .join(AuthUserORM, CandidateORM.email == AuthUserORM.uname)
        .filter(AuthUserORM.uname == user_email)
        .first()
    )
    
    if not row:
        row = db.query(CandidateORM.id).execution_options(include_guests=True).filter(CandidateORM.email == user_email).first()
        
    if not row:
        raise ValueError(f"Candidate profile not found for email: {user_email}")
    return row[0]

def _mask_key(raw: str) -> str:
    if len(raw) > 4:
        return "*" * (len(raw) - 4) + raw[-4:]
    return "****"

def _validate_api_key(provider: str, api_key: str) -> tuple[bool, bool]:
    import requests
    is_valid = False
    supports_voice = False
    try:
        if provider == "openai":
            res = requests.get(
                "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=5,
            )
            if res.status_code == 200:
                is_valid = True
                models = res.json().get("data", [])
                supports_voice = any(m["id"] == "whisper-1" for m in models)
        elif provider in ("claude", "anthropic"):
            res = requests.get(
                "https://api.anthropic.com/v1/models",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                timeout=5,
            )
            if res.status_code == 200:
                is_valid = True
                supports_voice = True
        elif provider in ("gemini", "google"):
            res = requests.get(
                f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
                timeout=5,
            )
            if res.status_code == 200:
                is_valid = True
                models = res.json().get("models", [])
                supports_voice = any("gemini-1.5" in m["name"] for m in models)
        else:
            is_valid = True
            supports_voice = True
    except Exception as e:
        logger.error(f"Error validating API key for {provider}: {e}")
    return is_valid, supports_voice

import typing

from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Dict, Any, Optional, Union

class ResumeBasics(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    url: Optional[str] = None
    location: Optional[Dict[str, str]] = None
    summary: Optional[str] = None

class ResumeWork(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    company: Optional[str] = None
    name: Optional[str] = None
    employer: Optional[str] = None
    organization: Optional[str] = None
    position: Optional[str] = None
    title: Optional[str] = None
    role: Optional[str] = None
    location: Optional[str] = None
    city: Optional[str] = None
    place: Optional[str] = None
    startDate: Optional[str] = None
    start_date: Optional[str] = None
    endDate: Optional[str] = None
    end_date: Optional[str] = None
    current: Optional[bool] = None
    summary: Optional[str] = None
    highlights: Optional[List[str]] = None
    bullets: Optional[List[str]] = None

class ResumeEducation(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    institution: Optional[str] = None
    school: Optional[str] = None
    university: Optional[str] = None
    college: Optional[str] = None
    name: Optional[str] = None
    studyType: Optional[str] = None
    degree: Optional[str] = None
    qualification: Optional[str] = None
    certificate: Optional[str] = None
    award: Optional[str] = None
    area: Optional[str] = None
    field: Optional[str] = None
    major: Optional[str] = None
    specialization: Optional[str] = None
    subject: Optional[str] = None
    study: Optional[str] = None
    fieldOfStudy: Optional[str] = None
    startDate: Optional[str] = None
    start_date: Optional[str] = None
    from_date: Optional[str] = Field(None, alias="from")
    endDate: Optional[str] = None
    end_date: Optional[str] = None
    year: Optional[str] = None
    graduationYear: Optional[str] = None
    to_date: Optional[str] = Field(None, alias="to")
    gpa: Optional[str] = None
    grade: Optional[str] = None
    cgpa: Optional[str] = None

class ResumeSkill(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    name: Optional[str] = None
    level: Optional[str] = None
    keywords: Optional[List[str]] = None

class ResumeProject(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    name: Optional[str] = None
    description: Optional[str] = None
    startDate: Optional[str] = None
    start_date: Optional[str] = None
    endDate: Optional[str] = None
    end_date: Optional[str] = None
    url: Optional[str] = None
    highlights: Optional[List[str]] = None

class ResumeAward(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    title: Optional[str] = None
    date: Optional[str] = None
    awarder: Optional[str] = None
    summary: Optional[str] = None

class ResumeDataSchema(BaseModel):
    model_config = ConfigDict(extra='ignore', populate_by_name=True)
    basics: Optional[ResumeBasics] = None
    work: Optional[List[ResumeWork]] = None
    education: Optional[List[ResumeEducation]] = None
    skills: Optional[List[ResumeSkill]] = None
    projects: Optional[List[ResumeProject]] = None
    awards: Optional[List[ResumeAward]] = None
    headings: Optional[Dict[str, str]] = None
    sections: Optional[List[str]] = None
    selectedTemplate: Optional[int] = None
    meta_filename: Optional[str] = Field(None, alias='_meta_filename')

    @field_validator('skills', mode='before')
    @classmethod
    def convert_strings_to_skills(cls, v):
        if not v:
            return v
        cleaned_skills = []
        for skill in v:
            if isinstance(skill, str):
                cleaned_skills.append({"name": skill})
            elif isinstance(skill, dict):
                cleaned_skills.append(skill)
        return cleaned_skills

def clean_resume_data(data):
    if isinstance(data, dict):
        cleaned = {}
        for k, v in data.items():
            if v is not None:
                cleaned[k] = clean_resume_data(v)
        return cleaned
    elif isinstance(data, list):
        cleaned = []
        for item in data:
            if item is not None:
                cleaned.append(clean_resume_data(item))
        return cleaned
    else:
        return data

def _validate_and_sanitize_resume(resume_data: dict) -> dict:
    from fastapi import HTTPException
    import json

    try:
        if isinstance(resume_data, str):
            try:
                resume_data = json.loads(resume_data)
            except json.JSONDecodeError:
                raise HTTPException(status_code=400, detail="Invalid JSON format in resume data")

        resume_data = clean_resume_data(resume_data)

        validated_resume = ResumeDataSchema.model_validate(resume_data)
        return validated_resume.model_dump(
            by_alias=True,
            exclude_none=True,
            include={
                'basics', 'work', 'education', 'skills',
                'projects', 'awards', 'headings', 'sections',
                'selectedTemplate', 'meta_filename'
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Pydantic validation failed for resume data: {e}")
        error_detail = "Invalid resume data format"
        from pydantic import ValidationError
        if isinstance(e, ValidationError):
            error_msg = "; ".join([f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in e.errors()])
            error_detail = f"Invalid resume data format: {error_msg}"
        raise HTTPException(status_code=400, detail=error_detail)


def _save_candidate_resume_json(db, candidate_id: int, resume_data: dict) -> dict:
    from fastapi import HTTPException
    sanitized_data = _validate_and_sanitize_resume(resume_data)
    cand = (
        db.query(CandidateORM)
        .execution_options(include_guests=True)
        .filter(CandidateORM.id == candidate_id)
        .first()
    )
    if not cand:
        raise HTTPException(status_code=404, detail="Candidate not found")
    cand.resume_json = sanitized_data
    db.commit()
    return sanitized_data


def _parse_raw_resume_value(raw):
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            import json
            parsed = json.loads(raw)
            if isinstance(parsed, str):
                try:
                    parsed = json.loads(parsed)
                except Exception:
                    pass
            return parsed
        except Exception:
            return None
    return raw


def save_resume_for_session(db, session_id: typing.Union[str, int], resume_data: dict, candidate_id: typing.Optional[int] = None) -> dict:
    from fastapi import HTTPException
    sanitized_data = _validate_and_sanitize_resume(resume_data)
    
    try:
        session_id_int = int(session_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid session ID format")
        
    if candidate_id is None:
        raise HTTPException(status_code=403, detail="candidate_id is required to update session")
        
    query = db.query(CandidateMarketingORM).filter(
        CandidateMarketingORM.id == session_id_int,
        CandidateMarketingORM.candidate_id == candidate_id
    )
    cm = query.first()
    
    if not cm:
        raise HTTPException(status_code=403, detail="Not authorized to edit this session or session not found")
        
    cm.candidate_json = sanitized_data
    cand = (
        db.query(CandidateORM)
        .execution_options(include_guests=True)
        .filter(CandidateORM.id == candidate_id)
        .first()
    )
    if cand:
        cand.resume_json = sanitized_data
    db.commit()
    return sanitized_data

from fastapi import HTTPException
from sqlalchemy import text
from fapi.db.schemas import SetupInit, SyncFromWblRequest, ResumeCreate, APIKeyCreate
from fapi.utils.encryption_utils import encrypt_api_key, decrypt_api_key

def fetch_resume_raw(db, session_id: str):
    if not session_id or session_id == "null": return None
    try:
        from fapi.db.models import CandidateMarketingORM, CandidateORM
        sid_int = int(session_id)
        cand = (
            db.query(CandidateORM.resume_json)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id == sid_int)
            .first()
        )
        if cand and cand[0]:
            parsed = _parse_raw_resume_value(cand[0])
            if parsed is not None:
                return parsed

        mktg_by_cand = (
            db.query(CandidateMarketingORM.candidate_json)
            .filter(CandidateMarketingORM.candidate_id == sid_int)
            .order_by(CandidateMarketingORM.id.desc())
            .first()
        )
        if mktg_by_cand and mktg_by_cand[0]:
            parsed = _parse_raw_resume_value(mktg_by_cand[0])
            if parsed is not None:
                return parsed

        result = db.query(CandidateMarketingORM.candidate_json).filter(CandidateMarketingORM.id == sid_int).first()
        if not result or not result[0]:
            return None
        return _parse_raw_resume_value(result[0])
    except Exception:
        return None

def _resolve_session(db, data: SetupInit) -> int:
    from fapi.db.models import CandidateMarketingORM, CandidateORM
    candidate_id = None
    if data.candidate_id:
        result = db.query(CandidateORM.id).execution_options(include_guests=True).filter(CandidateORM.id == int(data.candidate_id)).first()
        if result: candidate_id = result[0]
    if not candidate_id and data.candidate_email:
        result = db.query(CandidateORM.id).execution_options(include_guests=True).filter(CandidateORM.email == data.candidate_email).first()
        if result: candidate_id = result[0]
    if candidate_id:
        return candidate_id
    if data.prep_token:
        result = db.query(CandidateORM.id).execution_options(include_guests=True).filter(CandidateORM.id == int(data.prep_token)).first()
        if result: return result[0]
        result = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.id == int(data.prep_token)).first()
        if result: return result[0]
    if data.marketing_id:
        result = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.id == int(data.marketing_id)).first()
        if result: return result[0]
    raise HTTPException(status_code=400, detail="Cannot resolve session from provided tokens")

def _upsert_eval_login(db, marketing_id: int):
    pass

def get_resume_summary_logic(session_id: str, db):
    try:
        if session_id == "null" or not session_id:
            raise HTTPException(status_code=404, detail="Invalid session ID")
        sid_int = int(session_id)
        from fapi.db.models import CandidateMarketingORM, CandidateORM
        cand = (
            db.query(CandidateORM)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id == sid_int)
            .first()
        )
        if cand:
            cid = cand.id
            candidate_name = cand.full_name or ""
            candidate_email = cand.email or ""
            raw_resume = _parse_raw_resume_value(cand.resume_json)
            if raw_resume is None:
                mktg = (
                    db.query(CandidateMarketingORM.candidate_json)
                    .filter(CandidateMarketingORM.candidate_id == cid)
                    .order_by(CandidateMarketingORM.id.desc())
                    .first()
                )
                if mktg and mktg[0]:
                    raw_resume = _parse_raw_resume_value(mktg[0])
            has_binary_resume = raw_resume is not None
        else:
            cand_result = db.query(
                CandidateORM.full_name.label("name"),
                CandidateORM.email.label("cand_email"),
                CandidateMarketingORM.email,
                CandidateMarketingORM.candidate_id,
                CandidateMarketingORM.candidate_json.isnot(None).label("has_binary_resume")
            ).join(CandidateORM, CandidateORM.id == CandidateMarketingORM.candidate_id).execution_options(include_guests=True).filter(
                CandidateMarketingORM.id == sid_int
            ).first()
            cand_row = cand_result._mapping if cand_result else None
            if not cand_row:
                raise HTTPException(status_code=404, detail="Session/Candidate not found")
            candidate_name = cand_row["name"] if cand_row and cand_row.get("name") else ""
            candidate_email = (cand_row.get("email") or cand_row.get("cand_email") or "") if cand_row else ""
            cid = cand_row["candidate_id"] if cand_row else None
            has_binary_resume = bool(cand_row["has_binary_resume"]) if cand_row and "has_binary_resume" in cand_row else False
            raw_resume = fetch_resume_raw(db, session_id)
        has_resume = raw_resume is not None
        llm_keys = []
        has_api_key = False
        if cid:
            from fapi.db.models import CandidateLlmApiKeyORM
            keys = db.query(
                CandidateLlmApiKeyORM.id,
                CandidateLlmApiKeyORM.provider_name,
                CandidateLlmApiKeyORM.model_name,
                CandidateLlmApiKeyORM.voice_enabled,
                CandidateLlmApiKeyORM.created_at
            ).filter(CandidateLlmApiKeyORM.candidate_id == cid).order_by(CandidateLlmApiKeyORM.id.asc()).all()
            llm_keys = [dict(k._mapping) for k in keys]
            has_api_key = len(llm_keys) > 0
        resume_json_out = raw_resume
        resume_filename = ""
        if isinstance(resume_json_out, dict):
            resume_filename = resume_json_out.get("_meta_filename", "")
        if has_resume and not candidate_name and isinstance(resume_json_out, dict):
            basics = resume_json_out.get("basics") or {}
            candidate_name = basics.get("name") or resume_json_out.get("name") or ""
        return {
            "resume_text": "Exists" if has_resume else None,
            "candidate_name": candidate_name,
            "candidate_email": candidate_email,
            "has_api_key": has_api_key,
            "resume_json": resume_json_out,
            "resume_filename": resume_filename,
            "llm_keys": llm_keys,
            "has_binary_resume": has_binary_resume,
        }
    except Exception as e:
        logger.error("ERROR in get_resume_summary: " + str(e))
        raise HTTPException(status_code=500, detail=str(e))

def init_session_logic(data: SetupInit, db):
    try:
        marketing_id = _resolve_session(db, data)
        _upsert_eval_login(db, marketing_id)
        db.commit()
        return {"session_id": str(marketing_id)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("ERROR in init_session: " + str(e))
        raise HTTPException(status_code=500, detail=str(e))

def init_and_summary_logic(data: SetupInit, db):
    try:
        marketing_id = _resolve_session(db, data)
        _upsert_eval_login(db, marketing_id)
        db.commit()
        session_id = str(marketing_id)
        summary = get_resume_summary_logic(session_id, db)
        return {
            "session_id": session_id,
            "summary": summary
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("ERROR in init_and_summary: " + str(e))
        raise HTTPException(status_code=500, detail=str(e))

async def sync_from_wbl_logic(data: SyncFromWblRequest, db):
    session_id = data.prep_token
    resume = fetch_resume_raw(db, session_id)
    if not resume:
        raise HTTPException(status_code=400, detail="Setup not completed yet")
    needs_extraction = False
    name = "Candidate"
    email = ""
    try:
        candidate_id = int(session_id)
        result = db.query(AiPrepToolProjectContextORM.id).filter(AiPrepToolProjectContextORM.user_id == str(candidate_id)).first()
        needs_extraction = not result
        from fapi.db.models import CandidateMarketingORM, CandidateORM
        cand = (
            db.query(CandidateORM)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id == candidate_id)
            .first()
        )
        if cand:
            if cand.full_name:
                name = cand.full_name
            email = cand.email or ""
        else:
            res = db.query(
                CandidateORM.full_name.label("name"),
                CandidateORM.email
            ).join(CandidateMarketingORM, CandidateORM.id == CandidateMarketingORM.candidate_id).execution_options(include_guests=True).filter(
                CandidateMarketingORM.id == candidate_id
            ).first()
            row = res._mapping if res else None
            if row:
                if row.get("name"):
                    name = row["name"]
                email = row.get("email") or ""
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    if needs_extraction:
        try:
            extract_latest_company_bg(session_id, resume, "dummy_key", "openai")
        except Exception as e:
            logger.error(f"Extraction failed during sync: {e}")
    return {"session_id": session_id, "candidate_name": name, "candidate_email": email}

def get_current_user_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        row = db.query(CandidateORM.full_name).execution_options(include_guests=True).filter(CandidateORM.id == candidate_id).first()
        name = row[0] if row and row[0] else "Candidate"
        return {
            "session_id": str(candidate_id),
            "candidate_name": name,
            "candidate_email": user_email
        }
    except Exception as e:
        logger.error(f"get_current_user error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch candidate profile")

def get_setup_status_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        cand_resume_exists = (
            db.query(CandidateORM.id)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id == candidate_id, CandidateORM.resume_json.isnot(None))
            .first()
            is not None
        )
        mktg_resume_exists = (
            db.query(CandidateMarketingORM.id)
            .filter(CandidateMarketingORM.candidate_id == candidate_id, CandidateMarketingORM.candidate_json.isnot(None))
            .first()
            is not None
        )
        resume_exists = cand_resume_exists or mktg_resume_exists
        keys_exist = db.query(CandidateLlmApiKeyORM.id).filter(CandidateLlmApiKeyORM.candidate_id == candidate_id).first() is not None
        from fapi.ai_prep.clients import ollama_browser_bridge as bridge
        if bridge.enabled():
            try:
                model = bridge.configured_model(candidate_id)
                if model:
                    keys_exist = bridge.ready(candidate_id, model)
            except Exception:
                keys_exist = False
        return {
            "resume_uploaded": resume_exists,
            "api_keys_configured": keys_exist,
            "setup_complete": resume_exists and keys_exist,
        }
    except Exception as e:
        logger.error(f"setup-status error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch setup status")

async def upload_resume_file_logic(file, resume_json, user_email: str, db):
    import json
    try:
        candidate_id = _get_candidate_id(db, user_email)
        updated_resume = None
        file_name = file.filename if file else "resume.json"
        if file:
            content = await file.read()
            if file.filename.endswith(".json") or file.content_type == "application/json":
                try:
                    updated_resume = json.loads(content.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as e:
                    raise HTTPException(status_code=400, detail=f"Invalid JSON file: {str(e)}")
                updated_resume = _save_candidate_resume_json(db, candidate_id, updated_resume)
            else:
                updated_resume = process_resume_parsing(content, file.filename, candidate_id, candidate_id, db)
                updated_resume = _save_candidate_resume_json(db, candidate_id, updated_resume)
        elif resume_json:
            try:
                updated_resume = json.loads(resume_json)
            except json.JSONDecodeError as e:
                raise HTTPException(status_code=400, detail=f"Invalid resume_json format: {str(e)}")
            updated_resume = _save_candidate_resume_json(db, candidate_id, updated_resume)
        else:
            raise HTTPException(status_code=400, detail="No file or resume_json provided")
        return {"resume_json": updated_resume, "file_name": file_name}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"upload_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def get_resume_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        cand = (
            db.query(CandidateORM.resume_json)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id == candidate_id)
            .first()
        )
        raw = _parse_raw_resume_value(cand[0]) if cand and cand[0] else None
        if not raw:
            marketing = (
                db.query(CandidateMarketingORM.id)
                .filter(CandidateMarketingORM.candidate_id == candidate_id)
                .order_by(CandidateMarketingORM.id.desc())
                .first()
            )
            if marketing:
                raw = fetch_resume_raw(db, str(marketing[0]))
        if not raw:
            raise HTTPException(status_code=404, detail="Resume not found")
        return {"resume_json": raw}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"get_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch resume")

def update_resume_logic(body: ResumeCreate, user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        if body.session_id:
            try:
                session_id_int = int(body.session_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid session ID format")

            if session_id_int != candidate_id:
                cm = db.query(CandidateMarketingORM).filter(
                    CandidateMarketingORM.id == session_id_int,
                    CandidateMarketingORM.candidate_id == candidate_id
                ).first()
                if not cm:
                    raise HTTPException(status_code=403, detail="Not authorized to edit this session")
                sanitized = save_resume_for_session(db, session_id_int, body.resume_json, candidate_id=candidate_id)
                return {"resume_json": sanitized, "file_name": body.file_name}

        sanitized = _save_candidate_resume_json(db, candidate_id, body.resume_json)
        return {"resume_json": sanitized, "file_name": body.file_name}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"update_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to update resume")


def delete_resume_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        cand = (
            db.query(CandidateORM)
            .execution_options(include_guests=True)
            .filter(CandidateORM.id == candidate_id)
            .first()
        )
        marketing = (
            db.query(CandidateMarketingORM)
            .filter(CandidateMarketingORM.candidate_id == candidate_id)
            .order_by(CandidateMarketingORM.id.desc())
            .first()
        )
        has_cand_resume = bool(cand and cand.resume_json is not None)
        has_mktg_resume = bool(marketing and marketing.candidate_json is not None)
        if not has_cand_resume and not has_mktg_resume:
            raise HTTPException(status_code=404, detail="Resume not found")
        if has_cand_resume:
            cand.resume_json = None
        if has_mktg_resume:
            marketing.candidate_json = None
        db.commit()
        return {"message": "Resume deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"delete_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete resume")


def add_api_key_logic(body: APIKeyCreate, user_email: str, db):
    provider = body.provider_name.lower()
    is_valid, supports_voice = _validate_api_key(provider, body.api_key)
    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid API Key")
    encrypted_key = encrypt_api_key(body.api_key)
    try:
        candidate_id = _get_candidate_id(db, user_email)
        dup = db.query(CandidateLlmApiKeyORM).filter(
            CandidateLlmApiKeyORM.candidate_id == candidate_id,
            CandidateLlmApiKeyORM.provider_name == body.provider_name,
            CandidateLlmApiKeyORM.model_name == (body.model_name or ""),
            CandidateLlmApiKeyORM.api_key == encrypted_key
        ).first()
        if dup:
            dup.voice_enabled = body.voice_enabled
            db.commit()
            db.refresh(dup)
            row = {"id": dup.id, "provider_name": dup.provider_name, "model_name": dup.model_name, "voice_enabled": dup.voice_enabled, "api_key": dup.api_key}
        else:
            new_key = CandidateLlmApiKeyORM(
                candidate_id=candidate_id, provider_name=body.provider_name,
                api_key=encrypted_key, model_name=body.model_name or "",
                voice_enabled=body.voice_enabled
            )
            db.add(new_key)
            db.commit()
            db.refresh(new_key)
            row = {"id": new_key.id, "provider_name": new_key.provider_name, "model_name": new_key.model_name, "voice_enabled": new_key.voice_enabled, "api_key": new_key.api_key}
        row_dict = dict(row)
        try:
            raw = decrypt_api_key(row_dict["api_key"])
            row_dict["masked_key"] = _mask_key(raw)
        except:
            row_dict["masked_key"] = "****"
        row_dict.pop("api_key", None)
        return row_dict
    except Exception as e:
        logger.error(f"add_api_key error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to save API key")

def list_api_keys_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        keys = db.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.candidate_id == candidate_id).all()
        rows = [{"id": k.id, "provider_name": k.provider_name, "model_name": k.model_name, "voice_enabled": k.voice_enabled, "api_key": k.api_key} for k in keys]
        result = []
        for r in rows:
            row_dict = dict(r)
            try:
                raw = decrypt_api_key(row_dict["api_key"])
                row_dict["masked_key"] = _mask_key(raw)
            except:
                row_dict["masked_key"] = "****"
            row_dict.pop("api_key", None)
            result.append(row_dict)
        return result
    except Exception as e:
        logger.error(f"list_api_keys error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to list API keys")

def delete_api_key_logic(key_id: int, user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        existing = db.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.id == key_id, CandidateLlmApiKeyORM.candidate_id == candidate_id).first()
        if not existing:
            raise HTTPException(status_code=404, detail="API key not found")
        db.delete(existing)
        db.commit()
        return {"message": "API key deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"delete_api_key error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete API key")

def _resolve_project_context(db, candidate_id: int):
    ctx = db.query(AiPrepToolProjectContextORM).filter(AiPrepToolProjectContextORM.user_id == str(candidate_id)).first()
    if not ctx:
        marketing = (
            db.query(CandidateMarketingORM.id)
            .filter(CandidateMarketingORM.candidate_id == candidate_id)
            .order_by(CandidateMarketingORM.id.desc())
            .first()
        )
        if marketing:
            ctx = db.query(AiPrepToolProjectContextORM).filter(AiPrepToolProjectContextORM.user_id == str(marketing[0])).first()
    return ctx


def extract_project_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        import json
        ctx = _resolve_project_context(db, candidate_id)
        if ctx:
            res = {c.name: getattr(ctx, c.name) for c in ctx.__table__.columns}
            try: res["skills"] = json.loads(res.get("skills") or "[]")
            except: res["skills"] = []
            return res
        return {}
    except Exception as e:
        logger.error(f"extract-project error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def get_latest_project_logic(user_email: str, db):
    try:
        candidate_id = _get_candidate_id(db, user_email)
        import json
        ctx = _resolve_project_context(db, candidate_id)
        if ctx:
            res = {c.name: getattr(ctx, c.name) for c in ctx.__table__.columns}
            try: res["skills"] = json.loads(res.get("skills") or "[]")
            except: res["skills"] = []
            return res
        return {}
    except Exception as e:
        logger.error(f"latest-project error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
