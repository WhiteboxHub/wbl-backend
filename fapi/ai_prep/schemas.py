"""Pydantic Schemas and Master JSON Contracts for AI Prep Tool.
Fully compatible with Master Contracts and aiprep-backend branch.
"""
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field, ConfigDict, model_validator, field_validator


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

AssessmentCategoryEnum = Enum(
    "AssessmentCategoryEnum",
    {
        "INTRO": "INTRO",
        "JD_INTRO": "JD_INTRO",
        "RECRUITER": "RECRUITER",
        "HIRING_MANAGER": "HIRING_MANAGER",
        "SYSTEM_DESIGN": "SYSTEM_DESIGN",
        "TECHNICAL": "TECHNICAL",
    },
    type=str,
)

AssessmentTypeEnum = AssessmentCategoryEnum

MediaTypeEnum = Enum(
    "MediaTypeEnum",
    {
        "VIDEO": "VIDEO",
        "AUDIO": "AUDIO",
    },
    type=str,
)

AssessmentMediaTypeEnum = MediaTypeEnum

AssessmentStatusEnum = Enum(
    "AssessmentStatusEnum",
    {
        "IN_PROGRESS": "IN_PROGRESS",
        "EVALUATING": "EVALUATING",
        "COMPLETED": "COMPLETED",
        "FAILED": "FAILED",
        "CANCELLED": "CANCELLED",
    },
    type=str,
)

DifficultyLevelEnum = Enum(
    "DifficultyLevelEnum",
    {
        "EASY": "EASY",
        "MEDIUM": "MEDIUM",
        "HARD": "HARD",
    },
    type=str,
)

SubjectEnum = Enum(
    "SubjectEnum",
    {
        "AI_ENGINEERING": "AI Engineering",
        "SOFTWARE_ENGINEERING": "Software Engineering",
        "DEVOPS_AND_CLOUD": "DevOps and Cloud",
    },
    type=str,
)

ConceptEnum = Enum(
    "ConceptEnum",
    {
        # AI Engineering
        "PYTHON_DATA_MANIPULATION": "Python & Data Manipulation",
        "ML_DL_FUNDAMENTALS": "ML & Deep Learning Fundamentals",
        "ML_FRAMEWORKS_TOOLING": "ML Frameworks & Tooling",
        "NLP": "NLP",
        "GENERATIVE_AI_LLMS": "Generative AI & LLMs",
        "RAG_RETRIEVAL": "RAG & Retrieval",
        "AGENTIC_AI_MULTI_AGENT": "Agentic AI & Multi-Agent Systems",
        "MODELS_CONTEXT_ENGINEERING": "Models & Context Engineering",
        "AI_SYSTEMS_OPS": "AI Systems Ops: Evaluation, Guardrails & Observability",
        # Software Engineering
        "SYSTEM_ARCHITECTURE_DESIGN": "System Architecture & Design",
        "API_DESIGN_MICROSERVICES": "API Design & Microservices",
        "DATABASES_CACHING": "Databases & Caching",
        "CONCURRENCY_ASYNC_SYSTEMS": "Concurrency & Async Systems",
        "DATA_STRUCTURES_ALGORITHMS": "Data Structures & Algorithms",
        # DevOps and Cloud
        "CONTAINERS_ORCHESTRATION": "Containers & Orchestration",
        "CICD_GITOPS": "CI/CD & GitOps",
        "CLOUD_ARCHITECTURE_SERVICES": "Cloud Architecture & Services",
        "IAC_SECURITY": "Infrastructure as Code & Security",
    },
    type=str,
)

ScopeEnum = Enum(
    "ScopeEnum",
    {
        "BROAD": "BROAD",
        "SPECIFIC": "SPECIFIC",
    },
    type=str,
)

EngineOperationEnum = Enum(
    "EngineOperationEnum",
    {
        "START": "START",
        "SUBMIT": "SUBMIT",
        "CANCEL": "CANCEL",
    },
    type=str,
)


# ---------------------------------------------------------------------------
# Assessment Types Schemas (Category 1)
# ---------------------------------------------------------------------------

class AssessmentTypeBase(BaseModel):
    code: str = Field(..., description="Unique assessment type code identifier (e.g. INTRO, SYSTEM_DESIGN)")
    title: str = Field(..., description="Display title for the assessment type")
    description: Optional[str] = Field(None, description="Detailed overview of what the assessment covers")
    category: str = Field(default="GENERAL", description="Category grouping")
    time_estimate_mins: int = Field(default=15, description="Estimated duration in minutes")
    is_active: bool = Field(default=True, description="Whether this assessment type is enabled")


class AssessmentTypeCreate(AssessmentTypeBase):
    pass


class AssessmentTypeUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    time_estimate_mins: Optional[int] = None
    is_active: Optional[bool] = None


class AssessmentTypeResponse(AssessmentTypeBase):
    id: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AssessmentTypeListResponse(BaseModel):
    items: List[AssessmentTypeResponse]
    total: int


# ---------------------------------------------------------------------------
# Pre-Flight Readiness Schemas (Category 2)
# ---------------------------------------------------------------------------

class LLMKeyStatusResponse(BaseModel):
    status: str = Field(..., description="'valid' or 'failure'")
    is_configured: bool = Field(..., description="True if a valid LLM key is ready")
    has_credits: Optional[bool] = Field(default=None, description="True if the key has available quota/tokens; False if quota is 0/exhausted")
    provider: Optional[str] = None
    model: Optional[str] = None
    voice_enabled: bool = False
    message: Optional[str] = None
    available_models: List[str] = Field(default_factory=list)


class ResumeStatusResponse(BaseModel):
    status: str = Field(..., description="'valid' or 'failure'")
    has_resume: bool = Field(..., description="Whether candidate has a resume on file")
    has_parsed_json: bool = Field(..., description="Whether structured JSON is parsed")
    candidate_name: Optional[str] = None
    current_title: Optional[str] = None
    skills: List[str] = Field(default_factory=list)
    message: Optional[str] = None

    @field_validator("skills", mode="before")
    @classmethod
    def validate_skills(cls, v):
        if not v:
            return []
        extracted = []

        def _add(val):
            if val is None:
                return
            if isinstance(val, str):
                s = val.strip()
                if s and s not in extracted:
                    extracted.append(s)
            elif isinstance(val, (int, float)):
                s = str(val).strip()
                if s and s not in extracted:
                    extracted.append(s)

        if isinstance(v, str):
            for part in v.replace("\n", ",").split(","):
                _add(part)
        elif isinstance(v, dict):
            for k, val in v.items():
                if isinstance(val, list):
                    for sub in val:
                        if isinstance(sub, str):
                            _add(sub)
                        elif isinstance(sub, dict):
                            _add(sub.get("name") or sub.get("skill"))
                            if isinstance(sub.get("keywords"), list):
                                for kw in sub["keywords"]:
                                    _add(kw)
                elif isinstance(val, str):
                    _add(val)
                else:
                    _add(k)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    _add(item)
                elif isinstance(item, dict):
                    name = item.get("name") or item.get("skill") or item.get("title")
                    keywords = item.get("keywords")
                    if isinstance(keywords, list) and keywords:
                        if name:
                            _add(name)
                        for kw in keywords:
                            _add(kw)
                    elif name:
                        _add(name)
                    else:
                        for sub_val in item.values():
                            if isinstance(sub_val, str):
                                _add(sub_val)
                            elif isinstance(sub_val, list):
                                for sub in sub_val:
                                    _add(sub)
                else:
                    _add(str(item))
        return extracted


class PreAssessmentCheckResponse(BaseModel):
    eligible: bool = Field(..., description="True if candidate meets all prerequisites to start assessment")
    candidate_id: int
    llm_check: LLMKeyStatusResponse
    resume_check: ResumeStatusResponse
    message: Optional[str] = None
    allowed_to_proceed: Optional[bool] = Field(default=None, description="True if candidate is permitted to proceed with assessment")
    action_required: Optional[str] = Field(default=None, description="Required setup action: 'my-llm-setup', 'my-resume', 'both', or None")


# ---------------------------------------------------------------------------
# Assessment Execution Schemas (Category 3)
# ---------------------------------------------------------------------------

class CreateAssessmentRequest(BaseModel):
    candidate_id: Optional[int] = Field(None, description="Candidate ID (auto-resolved from path if not provided)")
    assessment_type: AssessmentCategoryEnum = Field(default=AssessmentCategoryEnum.INTRO, description="Assessment type code")
    media_type: MediaTypeEnum = Field(default=MediaTypeEnum.AUDIO, description="Recording media mode")
    job_description: Optional[str] = Field(None, description="Optional job description for tailored assessments")
    consent: Optional[Dict[str, Any]] = Field(None, description="User consent flags and metadata")


class CreateAssessmentData(BaseModel):
    assessment_id: int = Field(..., description="Unique assessment primary key ID")
    assessment_uuid: Optional[str] = Field(None, description="Assessment persistent UUID")
    candidate_id: int = Field(..., description="ID of candidate")
    assessment_type: str = Field(..., description="Assessment category")
    media_type: str = Field(..., description="Assessment media mode (AUDIO or VIDEO)")
    status: str = Field(default="IN_PROGRESS", description="Assessment state")
    started_at: Optional[datetime] = Field(None, description="Timestamp when assessment session started")
    questions: Optional[List[Dict[str, Any]]] = Field(default_factory=list, description="List of questions assigned")

    class Config:
        from_attributes = True


class CreateAssessmentResponse(BaseModel):
    status: str = Field(default="success", description="Status code string")
    data: CreateAssessmentData

    @property
    def id(self) -> int:
        return self.data.assessment_id

    @property
    def assessment_uuid(self) -> Optional[str]:
        return self.data.assessment_uuid


AssessmentResponse = CreateAssessmentResponse


class SubmitAssessmentRequest(BaseModel):
    transcript: Optional[Dict[str, Any]] = None
    audio_telemetry: Optional[Dict[str, Any]] = None
    video_telemetry: Optional[Dict[str, Any]] = None
    questions: Optional[List[Dict[str, Any]]] = None


class CandidateSubmitAssessmentRequest(BaseModel):
    total_chunks_uploaded: Optional[int] = Field(None, description="Total chunks uploaded from client")
    is_final: bool = Field(default=True, description="Whether this is the final submission")
    client_duration_seconds: Optional[float] = Field(None, description="Total duration of recording in seconds from client")
    video_telemetry: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Client-side video telemetry")
    status: Optional[str] = Field(None, description="Status override (e.g. 'cancelled')")
    transcript: Optional[Union[str, Dict[str, Any]]] = Field(None, description="Optional direct transcript text for testing without audio")
    transcript_text: Optional[str] = Field(None, description="Client-side captured transcript text fallback")
    attempted_question_ids: Optional[List[int]] = Field(default=None, description="List of question IDs attempted by candidate")
    consent: Optional[Dict[str, Any]] = Field(default=None, description="Optional consent settings override")

class AssessmentMetaResponse(BaseModel):
    id: int
    assessment_uuid: Optional[str] = None
    candidate_id: int
    assessment_type: str
    media_type: str
    status: str
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    youtube_url: Optional[str] = None
    consent: Optional[Dict[str, Any]] = None
    job_description: Optional[str] = None
    questions: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    class Config:
        from_attributes = True


class AssessmentTranscriptData(BaseModel):
    full_text: str = ""
    word_count: int = 0
    segments: List[Dict[str, Any]] = Field(default_factory=list)


class AssessmentTelemetryData(BaseModel):
    """Holds only transcript data. audio_telemetry and video_telemetry are top-level response fields."""
    transcript: AssessmentTranscriptData


class AssessmentSubmitReportData(BaseModel):
    insufficient_content: bool
    message: Optional[str] = None
    llm_evaluation: Optional[Dict[str, Any]] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Candidate Assessment Unified Response Schemas (GET & PUT)
# ---------------------------------------------------------------------------

class AssessmentEvalData(BaseModel):
    model_config = ConfigDict(extra="allow", from_attributes=True)
    insufficient_content: bool = False
    readiness: Optional[str] = None
    summary: Optional[str] = None
    strongest_signal: Optional[str] = None
    biggest_gap: Optional[str] = None
    audio: Optional[Dict[str, Any]] = None
    language: Optional[Dict[str, Any]] = None
    video: Optional[Dict[str, Any]] = None
    general: Optional[Dict[str, Any]] = None


class CandidateAssessmentUnifiedData(BaseModel):
    model_config = ConfigDict(extra="allow", from_attributes=True)
    questions: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    transcript: Dict[str, Any] = Field(default_factory=dict)
    audio_telemetry: Dict[str, Any] = Field(default_factory=dict)
    video_telemetry: Dict[str, Any] = Field(default_factory=dict)
    assessment_eval: AssessmentEvalData


AssessmentTelemetryContainer = CandidateAssessmentUnifiedData


class CandidateAssessmentUnifiedResponse(AssessmentMetaResponse):
    model_config = ConfigDict(extra="allow", from_attributes=True)
    questions: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    data: CandidateAssessmentUnifiedData


CandidateSubmitAssessmentResponse = CandidateAssessmentUnifiedResponse
CandidateSubmitAssessmentData = CandidateAssessmentUnifiedResponse


class SubmitAssessmentDataRequest(BaseModel):
    questions: List[Dict[str, Any]] = Field(default_factory=list, description="List of questions answered")
    transcript: Dict[str, Any] = Field(default_factory=dict, description="Transcript payload with full_text and segments")
    audio_telemetry: Dict[str, Any] = Field(default_factory=dict, description="Audio metrics: words_per_minute, silence_ratio_pct, etc.")
    video_telemetry: Dict[str, Any] = Field(default_factory=dict, description="Video metrics: face_visible_pct, head_nods_count, etc.")


class SubmitAssessmentDataResponse(BaseModel):
    message: str = "Data saved successfully"


class UpdateMediaURLRequest(BaseModel):
    youtube_url: str = Field(..., description="Public/unlisted video or audio streaming URL")

    @field_validator("youtube_url")
    @classmethod
    def validate_youtube_url(cls, v: str) -> str:
        clean = (v or "").strip()
        if not (clean.startswith("https://") or clean.startswith("http://")):
            raise ValueError("Invalid media URL: must start with https:// or http://")
        return clean


UpdateMediaUrlRequest = UpdateMediaURLRequest


class UpdateMediaURLResponse(BaseModel):
    id: int
    assessment_uuid: Optional[str] = None
    youtube_url: str


class TriggerEvaluationResponse(BaseModel):
    id: int
    assessment_uuid: Optional[str] = None
    status: str = Field(default="EVALUATING")


class AssessmentListItem(BaseModel):
    id: int
    assessment_uuid: Optional[str] = None
    candidate_id: Optional[int] = None
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    is_guest: Optional[bool] = None
    score: Optional[float] = None
    assessment_type: str
    media_type: str
    status: str
    job_description: Optional[str] = None
    youtube_url: Optional[str] = None
    consent: Optional[Dict[str, Any]] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AssessmentListResponse(BaseModel):
    items: List[AssessmentListItem] = Field(default_factory=list)
    total: int


class AssessmentDetailResponse(BaseModel):
    id: int
    assessment_uuid: Optional[str] = None
    candidate_id: int
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    is_guest: Optional[bool] = None
    score: Optional[float] = None
    assessment_type: str
    media_type: str
    status: str
    job_description: Optional[str] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    youtube_url: Optional[str] = None
    consent: Optional[Dict[str, Any]] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    questions: Optional[List[Dict[str, Any]]] = None
    data: Optional[Dict[str, Any]] = None
    report: Optional[Dict[str, Any]] = None

    class Config:
        from_attributes = True


class AssessmentDataResponse(BaseModel):
    id: Optional[int] = None
    assessment_id: int
    assessment_uuid: Optional[str] = None
    questions: Optional[List[Dict[str, Any]]] = None
    transcript: Optional[Dict[str, Any]] = None
    audio_telemetry: Optional[Dict[str, Any]] = None
    video_telemetry: Optional[Dict[str, Any]] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AssessmentReportResponse(BaseModel):
    id: Optional[int] = None
    assessment_id: int
    assessment_uuid: Optional[str] = None
    audio_evaluation: Optional[Dict[str, Any]] = None
    video_evaluation: Optional[Dict[str, Any]] = None
    transcript_evaluation: Optional[Dict[str, Any]] = None
    overall_score: Optional[float] = None
    report_data: Optional[Dict[str, Any]] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# ---------------------------------------------------------------------------
# Candidate Assessment Detail Response Schemas (Category 3b)
# GET /candidates/{id}/assessments/{assessment_id}
# The response JSON contract is fixed — do not alter field names or structure.
# ---------------------------------------------------------------------------

class CandidateAssessmentDetailTranscript(BaseModel):
    full_text: str = ""
    word_count: int = 0
    segments: List[Dict[str, Any]] = Field(default_factory=list)


class CandidateAssessmentDataDetail(BaseModel):
    transcript: CandidateAssessmentDetailTranscript
    audio_telemetry: Dict[str, Any] = Field(default_factory=dict)
    video_telemetry: Dict[str, Any] = Field(default_factory=dict)


class CandidateAssessmentReportDetail(BaseModel):
    insufficient_content: bool
    message: Optional[str] = None
    llm_evaluation: Optional[Dict[str, Any]] = None


CandidateAssessmentDetailResponse = CandidateAssessmentUnifiedResponse
CandidateAssessmentDetailData = CandidateAssessmentUnifiedResponse


# ---------------------------------------------------------------------------
# Media Ingestion & BE2 Chunk Upload Schemas (Category 4)
# ---------------------------------------------------------------------------

class MediaChunkUploadData(BaseModel):
    assessment_uuid: str
    chunk_index: int
    bytes_received: int
    saved: bool = True


class MediaChunkUploadResponse(BaseModel):
    status: str = "success"
    data: MediaChunkUploadData


class ChunkUploadResponse(BaseModel):
    chunk_number: int
    status: str = "uploaded"
    storage_path: Optional[str] = None
    bytes_written: Optional[int] = None
    total_uploaded: Optional[int] = None
    total_chunks: Optional[int] = None
    is_ready_for_assembly: Optional[bool] = False
    message: Optional[str] = None



class ChunkStatusResponse(BaseModel):
    assessment_id: int
    total_chunks: Optional[int] = None
    total_chunks_expected: Optional[int] = None
    uploaded_chunks: List[int] = Field(default_factory=list)
    uploaded_chunks_count: int = 0
    uploaded_chunk_numbers: List[int] = Field(default_factory=list)
    missing_chunks: List[int] = Field(default_factory=list)
    missing_chunk_numbers: List[int] = Field(default_factory=list)
    is_complete: bool = False
    is_ready_for_assembly: bool = False


class AssembleMediaRequest(BaseModel):
    total_chunks: int = Field(default=1, ge=1, description="Total number of chunks to assemble")


class AssembleMediaResponse(BaseModel):
    assessment_id: int
    status: str
    assembled_video_path: Optional[str] = None
    extracted_audio_path: Optional[str] = None
    file_size_bytes: Optional[int] = 0
    dispatched_tasks: List[str] = Field(default_factory=list)
    media_path: Optional[str] = None
    audio_path: Optional[str] = None
    message: Optional[str] = None


class LocalMediaUploadResponse(BaseModel):
    success: bool
    assessment_id: int
    file_path: str
    media_type: str
    message: str


class StorageInfoResponse(BaseModel):
    storage_dir: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    assessment_count: int


# ---------------------------------------------------------------------------
# Progress & SSE Streaming Schemas (Category 5)
# ---------------------------------------------------------------------------

class ProcessingStatusResponse(BaseModel):
    assessment_id: int
    status: str
    progress_percentage: Optional[int] = 0
    active_step: Optional[str] = None
    tasks: Dict[str, str] = Field(default_factory=dict)
    youtube_url: Optional[str] = None
    error_message: Optional[str] = None
    step: Optional[str] = None
    progress_pct: Optional[float] = 0.0
    message: Optional[str] = None


# ---------------------------------------------------------------------------
# Admin / Question Bank Schemas (Category 6)
# ---------------------------------------------------------------------------

class QuestionCreateRequest(BaseModel):
    category: AssessmentCategoryEnum = Field(..., description="Target assessment category")
    subject: Optional[SubjectEnum] = Field(None, description="Subject or discipline associated with the question")
    concept: Optional[ConceptEnum] = Field(None, description="Specific concept or topic associated with the question")
    scope: Optional[ScopeEnum] = Field(default=ScopeEnum.SPECIFIC, description="Answer scope: BROAD or SPECIFIC")
    difficulty_level: DifficultyLevelEnum = Field(default=DifficultyLevelEnum.MEDIUM, description="Difficulty rating")
    time_limit_seconds: int = Field(default=120, description="Allocated time budget for the question in seconds")
    question_text: str = Field(..., description="Question prompt text")
    ground_truth: Optional[Union[Dict[str, Any], str]] = Field(None, description="Expected answer concepts and rubric (admin-only)")
    is_active: bool = Field(default=True, description="Whether question is active")

    @model_validator(mode="after")
    def enforce_technical_fields_constraint(self):
        cat_val = self.category.value if hasattr(self.category, "value") else str(self.category)
        if cat_val == "TECHNICAL":
            if not self.subject:
                raise ValueError(
                    "subject is required for TECHNICAL questions and must be one of: "
                    "'AI Engineering', 'Software Engineering', 'DevOps and Cloud'"
                )
        # Preserve optional subject, concept, and scope for every category.
        # Only TECHNICAL questions require a subject.
        return self


QuestionBankCreateRequest = QuestionCreateRequest


class QuestionUpdateRequest(BaseModel):
    category: Optional[AssessmentCategoryEnum] = None
    subject: Optional[SubjectEnum] = None
    concept: Optional[ConceptEnum] = None
    scope: Optional[ScopeEnum] = None
    difficulty_level: Optional[DifficultyLevelEnum] = None
    time_limit_seconds: Optional[int] = None
    question_text: Optional[str] = None
    ground_truth: Optional[Union[Dict[str, Any], str]] = None
    is_active: Optional[bool] = None


QuestionBankUpdateRequest = QuestionUpdateRequest


class QuestionResponse(BaseModel):
    id: int
    category: str
    subject: Optional[str] = None
    concept: Optional[str] = None
    scope: Optional[str] = None
    difficulty_level: Optional[str] = None
    time_limit_seconds: int = 120
    question_text: str
    ground_truth: Optional[Union[Dict[str, Any], str]] = None
    is_active: bool
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


QuestionBankResponse = QuestionResponse


class QuestionListResponse(BaseModel):
    items: List[QuestionResponse] = Field(default_factory=list)
    total: int


# ---------------------------------------------------------------------------
# Assessment Engine & Core Sub-Engine Domain Contracts
# ---------------------------------------------------------------------------

class QuestionItemContract(BaseModel):
    question_id: int
    question_text: str
    category: Optional[str] = None
    subject: Optional[str] = None
    concept: Optional[str] = None
    scope: Optional[str] = None
    difficulty_level: Optional[str] = None
    time_limit_seconds: int = 120
    # ground_truth is intentionally excluded — never sent to the candidate


class TranscriptDataContract(BaseModel):
    full_text: str = ""
    segments: List[Dict[str, Any]] = Field(default_factory=list)


class AudioEnginePayload(BaseModel):
    audio_telemetry: Dict[str, Any]


class AudioEngineOutput(BaseModel):
    audio_context: str


class VideoEnginePayload(BaseModel):
    video_telemetry: Dict[str, Any]


class VideoEngineOutput(BaseModel):
    video_context: str


class EvalEnginePayload(BaseModel):
    audio_context: Optional[str] = ""
    video_context: Optional[str] = ""
    qa_context: str


class EvalEnginePromptOutput(BaseModel):
    system_prompt: str
    user_prompt: str
    response_format: str = "json_object"


class ScoresEnginePayload(BaseModel):
    raw_llm_json_string: str


class ParsedReportOutput(BaseModel):
    audio_evaluation: Dict[str, Any] = Field(default_factory=dict)
    video_evaluation: Dict[str, Any] = Field(default_factory=dict)
    transcript_evaluation: Dict[str, Any] = Field(default_factory=dict)


class ScoresEngineOutput(BaseModel):
    is_valid: bool
    parsed_report: Optional[ParsedReportOutput] = None
    error: Optional[str] = None


class AudioUploadResponse(BaseModel):
    success: bool
    assessment_id: int
    message: str
    size_bytes: int
    mime_type: Optional[str] = None
    file_path: Optional[str] = None

