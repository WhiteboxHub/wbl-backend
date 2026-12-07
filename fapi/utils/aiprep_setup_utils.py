import os
import json
from pathlib import Path
from typing import Any, Optional, List
import logging

with open(os.path.join(os.path.dirname(__file__), "resume_parser_prompt.txt"), "r") as f:
    RESUME_PARSER_SYSTEM_PROMPT = f.read()

from fapi.db.database import get_db
from fapi.utils.llm_service import call_llm_with_context
from fastapi import HTTPException
from fapi.db.models import (
    AuthUserORM,
    CandidateORM,
    CandidateMarketingORM,
    CandidateLlmApiKeyORM,
    GuestResumeORM,
    GuestLlmApiKeyORM,
)

logger = logging.getLogger(__name__)

def parse_pdf(file_path: str) -> str:
    try:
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
    except ImportError:
        from pypdf import PdfReader
        reader = PdfReader(file_path)
        text = []
        for page in reader.pages:
            page_text = page.extract_text() or ""
            annots = page.get("/Annots") or []
            for annot_ref in annots:
                try:
                    annot = annot_ref.get_object()
                    uri = annot.get("/A", {}).get("/URI")
                    if uri:
                        page_text += f"\n[Link found in document: {uri}]"
                except Exception:
                    pass
            if page_text.strip():
                text.append(page_text)
        return "\n".join(text).strip()

def parse_docx(file_path: str) -> str:
    from docx import Document
    doc = Document(file_path)
    parts = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts).strip()

def parse_doc(file_path: str) -> str:
    import zipfile
    import subprocess
    if zipfile.is_zipfile(file_path):
        return parse_docx(file_path)
    with open(file_path, "rb") as f:
        header = f.read(16)
    if header.lstrip().startswith(b"{\\rtf"):
        import re
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            raw_rtf = f.read()
        plain = re.sub(r"\\[a-zA-Z]+-?\d*\s?", " ", raw_rtf)
        plain = re.sub(r"[{}]", " ", plain)
        plain = re.sub(r"\s+", " ", plain).strip()
        if plain:
            return plain
    # Only pass valid OLE2 Compound Binary (.doc) files to textutil when available
    if header[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        import shutil
        if shutil.which("textutil"):
            proc = subprocess.run(
                ["textutil", "-convert", "txt", "-stdout", file_path],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        raise ValueError(
            "Legacy binary .doc files are not supported on this server. "
            "Please convert your resume to .pdf or .docx and re-upload."
        )
    raise ValueError(
        "The uploaded .doc file is invalid or uses an unsupported legacy format. "
        "Please upload a valid .pdf or .docx resume."
    )

def parse_json(file_path: str) -> str:
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return json.dumps(data, indent=2)

def parse_resume(file_path: str) -> str:
    ext = Path(file_path).suffix.lower()
    if ext == ".pdf":
        return parse_pdf(file_path)
    elif ext == ".docx":
        return parse_docx(file_path)
    elif ext == ".doc":
        return parse_doc(file_path)
    elif ext == ".json":
        return parse_json(file_path)
    else:
        raise ValueError(f"Unsupported file format: {ext}. Please upload a PDF, DOC, DOCX, or JSON.")

def build_resume_json_from_text(
    extracted_text: str,
    filename: str,
    fallback_name: str = "",
    fallback_email: str = "",
    fallback_phone: str = "",
) -> dict:
    """Build structured JSON strictly from actual extracted resume text (no sample data)."""
    import re
    raw_lines = [ln.strip() for ln in (extracted_text or "").splitlines() if ln.strip()]
    lines = [ln for ln in raw_lines if not ln.startswith("[Link found in document:")]
    link_matches = re.findall(r"https?://[^\s\]\)]+", extracted_text or "")

    email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", extracted_text or "")
    phone_match = re.search(r"(\+?\d[\d\-\.\s\(\)]{7,}\d)", extracted_text or "")
    linkedin_url = next((u for u in link_matches if "linkedin.com" in u.lower()), None)
    github_url = next((u for u in link_matches if "github.com" in u.lower()), None)
    website_url = next((u for u in link_matches if u not in (linkedin_url, github_url)), None)

    name = fallback_name.strip() if fallback_name else ""
    if lines:
        first_candidate = re.sub(r"^[\W_]+|[\W_]+$", "", lines[0]).strip()
        if first_candidate and "@" not in first_candidate and len(first_candidate.split()) <= 6:
            name = first_candidate

    email = email_match.group(0) if email_match else (fallback_email or "")
    phone = phone_match.group(1).strip() if phone_match else (fallback_phone or "")

    section_headers = {
        "summary": ("summary", "profile", "objective", "professional summary", "about"),
        "experience": ("experience", "work experience", "employment", "work history", "career history"),
        "education": ("education", "academic", "academics"),
        "skills": ("skills", "technical skills", "core competencies", "technologies"),
        "projects": ("projects", "key projects"),
    }

    sections_data: dict[str, list[str]] = {k: [] for k in section_headers}
    intro_lines: list[str] = []
    current_section: Optional[str] = None

    for idx, line in enumerate(lines):
        normalized = re.sub(r"[:\-\s]+$", "", line.lower()).strip()
        matched_section = None
        if len(line.split()) <= 5:
            for sec_key, aliases in section_headers.items():
                if normalized in aliases:
                    matched_section = sec_key
                    break
        if matched_section:
            current_section = matched_section
            continue
        if current_section:
            sections_data[current_section].append(line)
        elif idx > 0 and email not in line and (not phone or phone not in line):
            intro_lines.append(line)

    summary_lines = sections_data["summary"] or intro_lines[:6]
    summary_text = " ".join(summary_lines).strip()
    if not summary_text:
        summary_text = " ".join(lines[:8]).strip()

    work_entries = []
    if sections_data["experience"]:
        bullets = [re.sub(r"^[•\-\*\u2022]+\s*", "", l) for l in sections_data["experience"]]
        header_line = bullets[0]
        work_entries.append({
            "name": header_line,
            "position": "Experience",
            "highlights": bullets[1:] if len(bullets) > 1 else bullets,
        })

    education_entries = []
    for edu_line in sections_data["education"][:5]:
        education_entries.append({
            "institution": edu_line,
            "studyType": "",
            "area": "",
        })

    skill_keywords: list[str] = []
    for sk_line in sections_data["skills"]:
        cleaned_sk = sk_line.split(":", 1)[-1] if ":" in sk_line else sk_line
        for token in re.split(r"[,|•/]+", cleaned_sk):
            tok = token.strip()
            if tok and tok not in skill_keywords:
                skill_keywords.append(tok)

    skills_entries = [{"name": "Skills", "keywords": skill_keywords[:30]}] if skill_keywords else []

    project_entries = []
    if sections_data["projects"]:
        project_entries.append({
            "name": sections_data["projects"][0],
            "highlights": sections_data["projects"][1:] or sections_data["projects"],
        })

    basics: dict[str, Any] = {
        "name": name or "Uploaded Resume",
        "email": email,
        "phone": phone,
        "summary": summary_text,
    }
    if website_url or linkedin_url or github_url:
        basics["website"] = website_url or linkedin_url or github_url
        basics["url"] = basics["website"]

    result: dict[str, Any] = {
        "basics": basics,
        "work": work_entries,
        "education": education_entries,
        "skills": skills_entries,
        "projects": project_entries,
        "_meta_filename": filename,
    }
    return clean_resume_data(result)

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

def extract_latest_company_bg(user_id: str, resume_json: dict, api_key: str, provider: str = "openai"):
    from fapi.db.database import engine
    from fapi.db.models import AiPrepToolProjectContextORM
    from sqlalchemy.orm import Session
    from sqlalchemy import text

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
        from fapi.utils.llm_service import call_llm_with_context
        res_str = call_llm_with_context(
            api_key=api_key,
            provider=provider,
            prompt=prompt,
            system_prompt="You are an expert resume parser.",
            response_format="json_object",
        )

        res_str = res_str.strip()
        if res_str.startswith("```json"):
            res_str = res_str[7:]
        if res_str.startswith("```"):
            res_str = res_str[3:]
        if res_str.endswith("```"):
            res_str = res_str[:-3]

        data = json.loads(res_str)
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

def process_resume_parsing(
    content: bytes,
    filename: str,
    candidate_id: Optional[int],
    marketing_id: Optional[int],
    db,
    guest_authuser_id: Optional[int] = None,
    fallback_name: str = "",
    fallback_email: str = "",
    fallback_phone: str = "",
) -> dict:
    import tempfile
    from fapi.utils.encryption_utils import decrypt_api_key
    from fapi.utils.llm_service import generate_text

    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(filename)[1]) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        extracted_text = parse_resume(tmp_path)
    except Exception as e:
        raise ValueError(f"Failed to extract text from binary resume: {str(e)}")
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass

    if not extracted_text.strip():
        raise ValueError("The uploaded file contains no readable text content.")

    if guest_authuser_id is not None:
        keys = (
            db.query(GuestLlmApiKeyORM)
            .filter(GuestLlmApiKeyORM.authuser_id == guest_authuser_id)
            .order_by(
                GuestLlmApiKeyORM.is_default.desc(),
                GuestLlmApiKeyORM.updated_at.desc(),
                GuestLlmApiKeyORM.id.desc(),
            )
            .all()
        )
    else:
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
        logger.info("No LLM API key configured for %s; using deterministic text-extraction fallback.", filename)
        return build_resume_json_from_text(
            extracted_text=extracted_text,
            filename=filename,
            fallback_name=fallback_name,
            fallback_email=fallback_email,
            fallback_phone=fallback_phone,
        )

    system_prompt = RESUME_PARSER_SYSTEM_PROMPT
    used_provider = None
    used_api_key = None
    use_fallback = True
    parsed_json_str = ""

    last_error = None
    for idx, key_obj in enumerate(keys):
        decrypted_key = decrypt_api_key(key_obj.api_key)
        if decrypted_key == "DECRYPTION_FAILED":
            decrypted_key = (key_obj.api_key or "").strip()
        if not decrypted_key:
            continue

        provider = (key_obj.provider_name or "").lower()
        if "openai" in provider:
            provider = "openai"
        elif "gemini" in provider or "google" in provider:
            provider = "gemini"
        elif "claude" in provider or "anthropic" in provider:
            provider = "claude"
        else:
            provider = "openai"

        try:
            logger.info(f"Attempting parse with key {idx+1}/{len(keys)} (Provider: {provider})...")
            parsed_json_str = generate_text(
                prompt=extracted_text,
                api_key=decrypted_key,
                provider=provider,
                system_prompt=system_prompt,
                response_format="json_object"
            )
            used_api_key = decrypted_key
            used_provider = provider
            use_fallback = False
            logger.info(f"Successfully parsed resume using key {idx+1}!")
            break
        except Exception as e:
            last_error = str(e)
            logger.warning(f"LLM key {idx+1} failed during resume parsing: {e}")
            continue

    if use_fallback:
        if guest_authuser_id is not None:
            logger.warning("Configured guest LLM keys failed (%s); falling back to text extraction.", last_error)
            return build_resume_json_from_text(
                extracted_text=extracted_text,
                filename=filename,
                fallback_name=fallback_name,
                fallback_email=fallback_email,
                fallback_phone=fallback_phone,
            )
        raise ValueError(f"All candidate LLM API keys failed. Last error: {last_error}")

    parsed_json_str = parsed_json_str.strip()
    if parsed_json_str.startswith("```json"):
        parsed_json_str = parsed_json_str[7:]
    if parsed_json_str.startswith("```"):
        parsed_json_str = parsed_json_str[3:]
    if parsed_json_str.endswith("```"):
        parsed_json_str = parsed_json_str[:-3]

    try:
        parsed_json = json.loads(parsed_json_str)
    except Exception as e:
        raise ValueError(f"LLM returned invalid JSON: {str(e)}")

    parsed_json["_meta_filename"] = filename

    # Fire off bg task for context extraction if a valid key was used for candidate marketing
    if marketing_id is not None and not use_fallback and used_api_key:
        def run_bg():
            extract_latest_company_bg(str(marketing_id), parsed_json, used_api_key, used_provider)

        try:
            import threading
            t = threading.Thread(target=run_bg)
            t.start()
        except Exception as e:
            logger.error(f"Failed to start bg thread: {e}")

    return parsed_json

def _get_candidate_id(db, user_email: str) -> int:
    row = db.query(CandidateORM.id).join(AuthUserORM, CandidateORM.email == AuthUserORM.uname).filter(AuthUserORM.uname == user_email).first()

    if not row:
        row = db.query(CandidateORM.id).filter(CandidateORM.email == user_email).first()

    if not row:
        raise ValueError(f"Candidate profile not found for email: {user_email}")
    return row[0]


def _resolve_setup_actor(db, current_user=None, user_email: Optional[str] = None) -> tuple[str, int, AuthUserORM]:
    """Resolve authenticated actor as ('guest', authuser_id, user) or ('candidate', candidate_id, user)."""
    user = current_user
    if user is None and user_email:
        user = db.query(AuthUserORM).filter(AuthUserORM.uname == user_email).first()
    if user is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    role_val = getattr(user, "role", None)
    if hasattr(role_val, "value"):
        role_val = role_val.value
    role_str = str(role_val or "").lower().strip()

    email = (getattr(user, "uname", None) or user_email or "").strip()
    cand_row = None
    if email and role_str != "guest":
        cand_row = (
            db.query(CandidateORM.id)
            .filter(CandidateORM.email == email)
            .first()
        )
    if cand_row:
        return "candidate", int(cand_row[0]), user

    if role_str == "guest":
        return "guest", int(user.id), user

    raise HTTPException(status_code=404, detail=f"Candidate profile not found for email: {email}")


def _validate_and_sanitize_resume_json(resume_data: Any) -> dict:
    if isinstance(resume_data, str):
        try:
            resume_data = json.loads(resume_data)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid JSON format in resume data")

    resume_data = clean_resume_data(resume_data)
    try:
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
    except Exception as e:
        logger.error(f"Pydantic validation failed for resume data: {e}")
        error_detail = "Invalid resume data format"
        from pydantic import ValidationError
        if isinstance(e, ValidationError):
            error_msg = "; ".join([f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in e.errors()])
            error_detail = f"Invalid resume data format: {error_msg}"
        raise HTTPException(status_code=400, detail=error_detail)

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
    label: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    url: Optional[str] = None
    location: Optional[Union[Dict[str, Any], str]] = None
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

def save_resume_for_session(db, session_id: typing.Union[str, int], resume_data: dict, candidate_id: typing.Optional[int] = None) -> dict:
    from sqlalchemy import text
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
        sanitized_data = validated_resume.model_dump(
            by_alias=True, 
            exclude_none=True,
            include={
                'basics', 'work', 'education', 'skills', 
                'projects', 'awards', 'headings', 'sections', 
                'selectedTemplate', 'meta_filename'
            }
        )
    except Exception as e:
        logger.error(f"Pydantic validation failed for resume data: {e}")
        error_detail = "Invalid resume data format"
        from pydantic import ValidationError
        if isinstance(e, ValidationError):
            error_msg = "; ".join([f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in e.errors()])
            error_detail = f"Invalid resume data format: {error_msg}"
        raise HTTPException(status_code=400, detail=error_detail)
    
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
    db.commit()
    return sanitized_data

from fastapi import HTTPException
from sqlalchemy import text
from fapi.db.schemas import SetupInit, SyncFromWblRequest, ResumeCreate, APIKeyCreate
from fapi.utils.encryption_utils import encrypt_api_key, decrypt_api_key

def fetch_resume_raw(db, session_id: str):
    if not session_id or session_id == "null":
        return None
    try:
        sid_str = str(session_id).strip()
        if sid_str.startswith("guest-"):
            authuser_id = int(sid_str.split("-", 1)[1])
            row = db.query(GuestResumeORM.resume_json).filter(GuestResumeORM.authuser_id == authuser_id).first()
            if not row or not row[0]:
                return None
            raw = row[0]
        else:
            marketing_id = int(sid_str)
            result = db.query(CandidateMarketingORM.candidate_json).filter(CandidateMarketingORM.id == marketing_id).first()
            if not result or not result[0]:
                return None
            raw = result[0]
        if isinstance(raw, str):
            try:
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
    except Exception:
        return None


def _is_privileged_user(current_user) -> bool:
    if not current_user:
        return False
    role = getattr(current_user, "role", None)
    if hasattr(role, "value"):
        role = role.value
    role_str = str(role or "").lower().strip()
    uname = (getattr(current_user, "uname", "") or "").lower().strip()
    return role_str in ("admin", "employee", "staff") or bool(getattr(current_user, "is_employee", False)) or uname == "admin"


def _enforce_guest_request_scope(actor_id: int, requested_session_id: Optional[str] = None, requested_candidate_id: Optional[Any] = None) -> None:
    if requested_candidate_id is not None and str(requested_candidate_id).strip() not in ("", "None", "null"):
        try:
            cid_val = int(requested_candidate_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=403, detail="Guest users can only access their own profile.")
        if cid_val not in (actor_id, -actor_id):
            raise HTTPException(status_code=403, detail="Guest users can only access their own profile.")
    if requested_session_id is not None and str(requested_session_id).strip() not in ("", "null", "None"):
        sid = str(requested_session_id).strip()
        if sid not in (f"guest-{actor_id}", str(actor_id)):
            raise HTTPException(status_code=403, detail="Guest users can only access their own session.")


def _resolve_session(db, data: SetupInit, current_user=None) -> Union[int, str]:
    if current_user is not None:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user)
        if actor_type == "guest":
            _enforce_guest_request_scope(
                actor_id,
                requested_session_id=data.prep_token or data.marketing_id,
                requested_candidate_id=data.candidate_id,
            )
            return f"guest-{actor_id}"
        if not _is_privileged_user(current_user) and data.candidate_id is not None:
            if int(data.candidate_id) != actor_id:
                raise HTTPException(status_code=403, detail="Not authorized to access another candidate's session.")

    if data.prep_token and str(data.prep_token).strip().isdigit():
        result = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.id == int(str(data.prep_token).strip())).first()
        if result:
            return result[0]
    if data.marketing_id and str(data.marketing_id).strip().isdigit():
        result = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.id == int(str(data.marketing_id).strip())).first()
        if result:
            return result[0]
    candidate_id = None
    if data.candidate_id:
        result = db.query(CandidateORM.id).filter(CandidateORM.id == int(data.candidate_id)).first()
        if result:
            candidate_id = result[0]
    if not candidate_id and data.candidate_email:
        result = db.query(CandidateORM.id).filter(CandidateORM.email == data.candidate_email).first()
        if result:
            candidate_id = result[0]
    if candidate_id:
        result = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.candidate_id == candidate_id).order_by(CandidateMarketingORM.id.desc()).first()
        if result:
            return result[0]
        from datetime import datetime
        new_cm = CandidateMarketingORM(candidate_id=candidate_id, start_date=datetime.utcnow().date(), status='active')
        db.add(new_cm)
        db.commit()
        db.refresh(new_cm)
        return new_cm.id
    raise HTTPException(status_code=400, detail="Cannot resolve session from provided tokens")


def _upsert_eval_login(db, marketing_id: Union[int, str]):
    pass


def _resolve_marketing_id_from_session_id(db, session_id: str, current_user=None) -> int:
    """Resolve a setup session_id to CandidateMarketingORM.id, tolerating stale guest-<user.id> tokens after upgrade."""
    sid_str = str(session_id or "").strip()
    if sid_str.isdigit():
        return int(sid_str)
    if current_user is not None and sid_str == f"guest-{getattr(current_user, 'id', None)}":
        cand_id = _get_candidate_id(db, current_user.uname)
        if cand_id:
            own_cm = (
                db.query(CandidateMarketingORM.id)
                .filter(CandidateMarketingORM.candidate_id == cand_id)
                .order_by(CandidateMarketingORM.id.desc())
                .first()
            )
            if own_cm:
                return own_cm.id
        raise HTTPException(status_code=404, detail="Setup session not initialized yet")
    raise HTTPException(status_code=404, detail="Invalid session ID")


def get_resume_summary_logic(session_id: str, db, current_user=None):
    try:
        if session_id == "null" or not session_id:
            raise HTTPException(status_code=404, detail="Invalid session ID")

        if current_user is not None:
            actor_type, actor_id, user_obj = _resolve_setup_actor(db, current_user=current_user)
            if actor_type == "guest":
                _enforce_guest_request_scope(actor_id, requested_session_id=session_id)
                guest_resume = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == actor_id).first()
                raw_resume = fetch_resume_raw(db, f"guest-{actor_id}")
                has_resume = raw_resume is not None
                keys = (
                    db.query(
                        GuestLlmApiKeyORM.id,
                        GuestLlmApiKeyORM.provider_name,
                        GuestLlmApiKeyORM.model_name,
                        GuestLlmApiKeyORM.voice_enabled,
                        GuestLlmApiKeyORM.created_at,
                    )
                    .filter(GuestLlmApiKeyORM.authuser_id == actor_id)
                    .order_by(GuestLlmApiKeyORM.id.asc())
                    .all()
                )
                llm_keys = [dict(k._mapping) for k in keys]
                has_api_key = len(llm_keys) > 0
                resume_filename = ""
                if guest_resume and guest_resume.resume_filename:
                    resume_filename = guest_resume.resume_filename
                elif isinstance(raw_resume, dict):
                    resume_filename = raw_resume.get("_meta_filename", "")
                candidate_name = getattr(user_obj, "fullname", None) or ""
                if has_resume and not candidate_name and isinstance(raw_resume, dict):
                    basics = raw_resume.get("basics") or {}
                    candidate_name = basics.get("name") or raw_resume.get("name") or ""
                return {
                    "resume_text": "Exists" if has_resume else None,
                    "candidate_name": candidate_name,
                    "candidate_email": getattr(user_obj, "uname", "") or "",
                    "has_api_key": has_api_key,
                    "resume_json": raw_resume,
                    "resume_filename": resume_filename,
                    "binary_resume_filename": resume_filename or None,
                    "llm_keys": llm_keys,
                    "has_binary_resume": has_resume,
                }

        marketing_id = _resolve_marketing_id_from_session_id(db, session_id, current_user=current_user)
        if current_user is not None and not _is_privileged_user(current_user):
            cand_id = _get_candidate_id(db, current_user.uname)
            own_row = db.query(CandidateMarketingORM.id).filter(
                CandidateMarketingORM.id == marketing_id,
                CandidateMarketingORM.candidate_id == cand_id,
            ).first()
            if not own_row:
                raise HTTPException(status_code=403, detail="Not authorized to view this session summary")

        cand_result = db.query(
            CandidateORM.full_name.label("name"),
            CandidateMarketingORM.email,
            CandidateMarketingORM.candidate_id,
            CandidateMarketingORM.candidate_json.isnot(None).label("has_binary_resume")
        ).join(CandidateORM, CandidateORM.id == CandidateMarketingORM.candidate_id).filter(
            CandidateMarketingORM.id == marketing_id
        ).first()
        cand_row = cand_result._mapping if cand_result else None
        if not cand_row:
            raise HTTPException(status_code=404, detail="Session/Candidate not found")
        candidate_name = cand_row["name"] if cand_row and cand_row.get("name") else ""
        candidate_email = cand_row["email"] if cand_row and cand_row.get("email") else ""
        cid = cand_row["candidate_id"] if cand_row else None
        has_binary_resume = bool(cand_row["has_binary_resume"]) if cand_row and "has_binary_resume" in cand_row else False
        raw_resume = fetch_resume_raw(db, session_id)
        has_resume = raw_resume is not None
        llm_keys = []
        has_api_key = False
        if cid:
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
            "binary_resume_filename": resume_filename or None,
            "llm_keys": llm_keys,
            "has_binary_resume": has_binary_resume,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("ERROR in get_resume_summary: " + str(e))
        raise HTTPException(status_code=500, detail=str(e))

def init_session_logic(data: SetupInit, db, current_user=None):
    try:
        marketing_id = _resolve_session(db, data, current_user=current_user)
        _upsert_eval_login(db, marketing_id)
        db.commit()
        return {"session_id": str(marketing_id)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("ERROR in init_session: " + str(e))
        raise HTTPException(status_code=500, detail=str(e))

def init_and_summary_logic(data: SetupInit, db, current_user=None):
    try:
        marketing_id = _resolve_session(db, data, current_user=current_user)
        _upsert_eval_login(db, marketing_id)
        db.commit()
        session_id = str(marketing_id)
        summary = get_resume_summary_logic(session_id, db, current_user=current_user)
        return {
            "session_id": session_id,
            "summary": summary
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("ERROR in init_and_summary: " + str(e))
        raise HTTPException(status_code=500, detail=str(e))

async def sync_from_wbl_logic(data: SyncFromWblRequest, db, current_user=None):
    session_id = data.prep_token
    if current_user is not None:
        actor_type, actor_id, user_obj = _resolve_setup_actor(db, current_user=current_user)
        if actor_type == "guest":
            _enforce_guest_request_scope(actor_id, requested_session_id=session_id)
            session_id = f"guest-{actor_id}"
            resume = fetch_resume_raw(db, session_id)
            if not resume:
                raise HTTPException(status_code=400, detail="Setup not completed yet")
            return {
                "session_id": session_id,
                "candidate_name": getattr(user_obj, "fullname", None) or "Guest",
                "candidate_email": getattr(user_obj, "uname", "") or "",
            }

    needs_extraction = False
    name = "Candidate"
    email = ""
    try:
        resolved_marketing_id = _resolve_marketing_id_from_session_id(db, session_id, current_user=current_user)
        session_id = str(resolved_marketing_id)
        resume = fetch_resume_raw(db, session_id)
        if not resume:
            raise HTTPException(status_code=400, detail="Setup not completed yet")
        candidate_id = resolved_marketing_id
        result = db.query(AiPrepToolProjectContextORM.id).filter(AiPrepToolProjectContextORM.user_id == str(candidate_id)).first()
        needs_extraction = not result
        res = db.query(
            CandidateORM.full_name.label("name"),
            CandidateORM.email
        ).join(CandidateMarketingORM, CandidateORM.id == CandidateMarketingORM.candidate_id).filter(
            CandidateMarketingORM.id == candidate_id
        ).first()
        row = res._mapping if res else None
        if row:
            if row.get("name"):
                name = row["name"]
            email = row.get("email") or ""
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    if needs_extraction:
        try:
            extract_latest_company_bg(session_id, resume, "dummy_key", "openai")
        except Exception as e:
            logger.error(f"Extraction failed during sync: {e}")
    return {"session_id": session_id, "candidate_name": name, "candidate_email": email}

def get_current_user_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, user_obj = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            return {
                "session_id": f"guest-{actor_id}",
                "candidate_name": getattr(user_obj, "fullname", None) or "Guest",
                "candidate_email": getattr(user_obj, "uname", None) or user_email,
            }
        row = db.query(CandidateORM.full_name).filter(CandidateORM.id == actor_id).first()
        name = row[0] if row and row[0] else "Candidate"
        return {
            "session_id": str(actor_id),
            "candidate_name": name,
            "candidate_email": user_email
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"get_current_user error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch candidate profile")

def get_setup_status_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            guest_resume = db.query(GuestResumeORM).filter(
                GuestResumeORM.authuser_id == actor_id,
                GuestResumeORM.resume_json.isnot(None),
            ).first()
            resume_exists = guest_resume is not None
            keys_exist = db.query(GuestLlmApiKeyORM.id).filter(GuestLlmApiKeyORM.authuser_id == actor_id).first() is not None
            return {
                "resume_uploaded": resume_exists,
                "has_binary_resume": resume_exists,
                "binary_resume_filename": guest_resume.resume_filename if guest_resume else None,
                "api_keys_configured": keys_exist,
                "setup_complete": resume_exists and keys_exist,
            }
        resume_exists = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.candidate_id == actor_id, CandidateMarketingORM.candidate_json.isnot(None)).first() is not None
        keys_exist = db.query(CandidateLlmApiKeyORM.id).filter(CandidateLlmApiKeyORM.candidate_id == actor_id).first() is not None
        return {
            "resume_uploaded": resume_exists,
            "api_keys_configured": keys_exist,
            "setup_complete": resume_exists and keys_exist,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"setup-status error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch setup status")

async def upload_resume_file_logic(file, resume_json, user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, user_obj = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        file_name = file.filename if file else "resume.json"
        if file:
            ext = os.path.splitext(file_name or "")[1].lower()
            if ext not in (".pdf", ".doc", ".docx", ".json"):
                raise HTTPException(status_code=400, detail="Only PDF, DOC, DOCX, or JSON formats are accepted.")
            content = await file.read()
        else:
            content = None

        if actor_type == "guest":
            guest_row = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == actor_id).first()
            parsed_raw = None
            if file:
                if file_name.lower().endswith(".json") or file.content_type == "application/json":
                    try:
                        parsed_raw = json.loads(content.decode("utf-8"))
                    except Exception as exc:
                        raise HTTPException(status_code=400, detail=f"Invalid JSON file: {exc}")
                else:
                    try:
                        parsed_raw = process_resume_parsing(
                            content=content,
                            filename=file_name,
                            candidate_id=None,
                            marketing_id=None,
                            db=db,
                            guest_authuser_id=actor_id,
                            fallback_name=getattr(user_obj, "fullname", None) or "",
                            fallback_email=getattr(user_obj, "uname", None) or "",
                            fallback_phone=getattr(user_obj, "phone", None) or "",
                        )
                    except ValueError as val_err:
                        raise HTTPException(status_code=400, detail=str(val_err))
            elif resume_json:
                parsed_raw = json.loads(resume_json)
            else:
                raise HTTPException(status_code=400, detail="No file or resume_json provided")

            sanitized = _validate_and_sanitize_resume_json(parsed_raw)
            if not sanitized.get("_meta_filename") and file_name != "resume.json":
                sanitized["_meta_filename"] = file_name
            stored_filename = (
                file_name if (file and not file_name.lower().endswith(".json"))
                else (sanitized.get("_meta_filename") or (guest_row.resume_filename if guest_row else "resume.json"))
            )
            if guest_row:
                guest_row.resume_json = sanitized
                guest_row.resume_filename = stored_filename
            else:
                guest_row = GuestResumeORM(
                    authuser_id=actor_id,
                    resume_filename=stored_filename,
                    resume_json=sanitized,
                )
                db.add(guest_row)
            db.commit()
            db.refresh(guest_row)
            try:
                from fapi.core.cache import invalidate_cache
                invalidate_cache("aiprep")
            except Exception:
                pass
            return {
                "resume_json": sanitized,
                "file_name": stored_filename,
                "has_binary_resume": True,
                "binary_resume_filename": stored_filename,
            }

        from datetime import datetime
        candidate_id = actor_id
        marketing = db.query(CandidateMarketingORM).filter(CandidateMarketingORM.candidate_id == candidate_id).order_by(CandidateMarketingORM.id.desc()).first()
        if not marketing:
            marketing = CandidateMarketingORM(candidate_id=candidate_id, status='active', start_date=datetime.utcnow().date())
            db.add(marketing)
            db.commit()
            db.refresh(marketing)
        marketing_id = marketing.id
        updated_resume = None
        if file:
            if file.filename.endswith(".json") or file.content_type == "application/json":
                updated_resume = json.loads(content.decode("utf-8"))
                updated_resume = save_resume_for_session(db, marketing_id, updated_resume, candidate_id=candidate_id)
            else:
                try:
                    updated_resume = process_resume_parsing(
                        content,
                        file.filename,
                        candidate_id,
                        marketing_id,
                        db,
                        fallback_name=getattr(user_obj, "fullname", None) or "",
                        fallback_email=getattr(user_obj, "uname", None) or "",
                        fallback_phone=getattr(user_obj, "phone", None) or "",
                    )
                except ValueError as val_err:
                    raise HTTPException(status_code=400, detail=str(val_err))
                updated_resume = save_resume_for_session(db, marketing_id, updated_resume, candidate_id=candidate_id)
        elif resume_json:
            updated_resume = json.loads(resume_json)
            updated_resume = save_resume_for_session(db, marketing_id, updated_resume, candidate_id=candidate_id)
        else:
            raise HTTPException(status_code=400, detail="No file or resume_json provided")
        return {"resume_json": updated_resume, "file_name": file_name}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"upload_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def get_resume_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            guest_row = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == actor_id).first()
            if not guest_row or not guest_row.resume_json:
                raise HTTPException(status_code=404, detail="Resume not found")
            return {"resume_json": guest_row.resume_json, "file_name": guest_row.resume_filename}

        marketing = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.candidate_id == actor_id).order_by(CandidateMarketingORM.id.desc()).first()
        marketing_id_row = [marketing[0]] if marketing else None
        if not marketing_id_row:
            raise HTTPException(status_code=404, detail="Resume not found")
        raw = fetch_resume_raw(db, str(marketing_id_row[0]))
        if not raw:
            raise HTTPException(status_code=404, detail="Resume not found")
        return {"resume_json": raw}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"get_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to fetch resume")

def update_resume_logic(body: ResumeCreate, user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            _enforce_guest_request_scope(actor_id, requested_session_id=body.session_id)
            sanitized = _validate_and_sanitize_resume_json(body.resume_json)
            guest_row = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == actor_id).first()
            if guest_row:
                if guest_row.resume_filename and "_meta_filename" not in sanitized:
                    sanitized["_meta_filename"] = guest_row.resume_filename
                guest_row.resume_json = sanitized
                if body.file_name:
                    guest_row.resume_filename = body.file_name
            else:
                guest_row = GuestResumeORM(
                    authuser_id=actor_id,
                    resume_filename=body.file_name or "resume.json",
                    resume_json=sanitized,
                )
                db.add(guest_row)
            db.commit()
            return {"resume_json": sanitized, "file_name": guest_row.resume_filename}

        candidate_id = actor_id
        if body.session_id:
            try:
                session_id_int = int(body.session_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid session ID format")

            cm = db.query(CandidateMarketingORM).filter(
                CandidateMarketingORM.id == session_id_int,
                CandidateMarketingORM.candidate_id == candidate_id
            ).first()
            if not cm:
                raise HTTPException(status_code=403, detail="Not authorized to edit this session")
            sanitized = save_resume_for_session(db, session_id_int, body.resume_json, candidate_id=candidate_id)
        else:
            marketing = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.candidate_id == candidate_id).order_by(CandidateMarketingORM.id.desc()).first()
            marketing_id_row = [marketing[0]] if marketing else None
            if not marketing_id_row:
                raise HTTPException(status_code=404, detail="Candidate marketing not found")
            sanitized = save_resume_for_session(db, marketing_id_row[0], body.resume_json, candidate_id=candidate_id)
        return {"resume_json": sanitized, "file_name": body.file_name}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"update_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to update resume")

def delete_resume_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            guest_row = db.query(GuestResumeORM).filter(GuestResumeORM.authuser_id == actor_id).first()
            if not guest_row:
                return {"message": "No resume found to delete", "deleted": False}
            db.delete(guest_row)
            db.commit()
            try:
                from fapi.core.cache import invalidate_cache
                invalidate_cache("aiprep")
            except Exception:
                pass
            return {"message": "Resume deleted successfully", "deleted": True}

        marketing = (
            db.query(CandidateMarketingORM)
            .filter(CandidateMarketingORM.candidate_id == actor_id)
            .order_by(CandidateMarketingORM.id.desc())
            .first()
        )
        if not marketing:
            return {"message": "No resume found to delete", "deleted": False}
        marketing.candidate_json = None
        marketing.resume_url = None
        db.commit()
        return {"message": "Resume deleted successfully", "deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"delete_resume error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete resume")

def add_api_key_logic(body: APIKeyCreate, user_email: str, db, current_user=None):
    provider = body.provider_name.lower()
    is_valid, supports_voice = _validate_api_key(provider, body.api_key)
    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid API Key")
    encrypted_key = encrypt_api_key(body.api_key)
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            dup = db.query(GuestLlmApiKeyORM).filter(
                GuestLlmApiKeyORM.authuser_id == actor_id,
                GuestLlmApiKeyORM.provider_name == body.provider_name,
                GuestLlmApiKeyORM.model_name == (body.model_name or ""),
                GuestLlmApiKeyORM.api_key == encrypted_key,
            ).first()
            if dup:
                dup.voice_enabled = body.voice_enabled
                dup.status = "active"
                db.commit()
                db.refresh(dup)
                target = dup
            else:
                target = GuestLlmApiKeyORM(
                    authuser_id=actor_id,
                    provider_name=body.provider_name,
                    api_key=encrypted_key,
                    model_name=body.model_name or "",
                    voice_enabled=body.voice_enabled,
                    status="active",
                )
                db.add(target)
                db.commit()
                db.refresh(target)
            row_dict = {
                "id": target.id,
                "provider_name": target.provider_name,
                "model_name": target.model_name,
                "voice_enabled": target.voice_enabled,
                "masked_key": _mask_key(body.api_key),
            }
            return row_dict

        candidate_id = actor_id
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
        except Exception:
            row_dict["masked_key"] = "****"
        row_dict.pop("api_key", None)
        return row_dict
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"add_api_key error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to save API key")

def list_api_keys_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            keys = db.query(GuestLlmApiKeyORM).filter(GuestLlmApiKeyORM.authuser_id == actor_id).all()
        else:
            keys = db.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.candidate_id == actor_id).all()
        rows = [{"id": k.id, "provider_name": k.provider_name, "model_name": k.model_name, "voice_enabled": k.voice_enabled, "api_key": k.api_key} for k in keys]
        result = []
        for r in rows:
            row_dict = dict(r)
            try:
                raw = decrypt_api_key(row_dict["api_key"])
                row_dict["masked_key"] = _mask_key(raw)
            except Exception:
                row_dict["masked_key"] = "****"
            row_dict.pop("api_key", None)
            result.append(row_dict)
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"list_api_keys error for {user_email}: {e}")
        raise HTTPException(status_code=500, detail="Failed to list API keys")

def delete_api_key_logic(key_id: int, user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            existing = db.query(GuestLlmApiKeyORM).filter(GuestLlmApiKeyORM.id == key_id, GuestLlmApiKeyORM.authuser_id == actor_id).first()
        else:
            existing = db.query(CandidateLlmApiKeyORM).filter(CandidateLlmApiKeyORM.id == key_id, CandidateLlmApiKeyORM.candidate_id == actor_id).first()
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

def extract_project_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            return {}
        candidate_id = actor_id
        marketing = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.candidate_id == candidate_id).order_by(CandidateMarketingORM.id.desc()).first()
        marketing_id_row = [marketing[0]] if marketing else None
        if not marketing_id_row:
            raise HTTPException(status_code=404, detail="Setup not completed yet")
        marketing_id = str(marketing_id_row[0])
        ctx = db.query(AiPrepToolProjectContextORM).filter(AiPrepToolProjectContextORM.user_id == str(marketing_id)).first()
        if ctx:
            res = {c.name: getattr(ctx, c.name) for c in ctx.__table__.columns}
            try: res["skills"] = json.loads(res.get("skills") or "[]")
            except: res["skills"] = []
            return res
        return {}
    except Exception as e:
        logger.error(f"extract-project error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def get_latest_project_logic(user_email: str, db, current_user=None):
    try:
        actor_type, actor_id, _ = _resolve_setup_actor(db, current_user=current_user, user_email=user_email)
        if actor_type == "guest":
            return {}
        candidate_id = actor_id
        marketing = db.query(CandidateMarketingORM.id).filter(CandidateMarketingORM.candidate_id == candidate_id).order_by(CandidateMarketingORM.id.desc()).first()
        marketing_id_row = [marketing[0]] if marketing else None
        if not marketing_id_row:
            return {}
        marketing_id = str(marketing_id_row[0])
        ctx = db.query(AiPrepToolProjectContextORM).filter(AiPrepToolProjectContextORM.user_id == str(marketing_id)).first()
        if ctx:
            res = {c.name: getattr(ctx, c.name) for c in ctx.__table__.columns}
            try: res["skills"] = json.loads(res.get("skills") or "[]")
            except: res["skills"] = []
            return res
        return {}
    except Exception as e:
        logger.error(f"latest-project error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
