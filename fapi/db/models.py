from decimal import Decimal
from typing import Optional, List, Literal, Dict, Any
from datetime import time, date, datetime, timedelta
from sqlalchemy import Column, Integer, String, Enum, DateTime, UniqueConstraint, Boolean, Date, Time, DECIMAL, Float, BigInteger, Text, ForeignKey, TIMESTAMP, Enum as SQLAEnum, func, text, JSON, Index, FetchedValue, Computed, LargeBinary
from sqlalchemy.dialects.mysql import BIGINT as MySQL_BIGINT

from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import declarative_base, relationship
import enum
from fapi.db.schemas import PositionTypeEnum, EmploymentModeEnum, PositionStatusEnum, ProcessingStatusEnum, OutreachConnectionStatusEnum, OutreachMessageStatusEnum, JobListingSourceEnum, AuthUserRoleEnum

Base = declarative_base()
BigIntegerUnsigned = BigInteger().with_variant(MySQL_BIGINT(unsigned=True), "mysql")


# -----------------------------------------------------


class AuthUserORM(Base):
    __tablename__ = "authuser"

    id = Column(Integer, primary_key=True, index=True)
    uname = Column(String(50), unique=True, nullable=False, default="")
    passwd = Column(String(32), nullable=False)
    team = Column(String(255))
    status = Column(String(255), default="inactive")
    lastlogin = Column(DateTime)
    logincount = Column(Integer)
    fullname = Column(String(50))
    address = Column(String(50))
    phone = Column(String(20))
    state = Column(String(45))
    zip = Column(String(45))
    city = Column(String(45))
    country = Column(String(45))
    message = Column(Text)
    registereddate = Column(DateTime)
    lastmoddatetime = Column(
        TIMESTAMP, server_default=func.now(), onupdate=func.now())
    enddate = Column(Date, default="1990-01-01")
    googleId = Column(String(255))
    reset_token = Column(String(255))
    token_expiry = Column(DateTime)
    role = Column(
        SQLAEnum(
            AuthUserRoleEnum,
            values_callable=lambda x: [e.value for e in x],
            name='authuser_role_enum'
        ),
        server_default='candidate'
    )
    visa_status = Column(
        SQLAEnum(
            'US_CITIZEN', 'GREEN_CARD', 'GC_EAD', 'I485_EAD', 'I140_APPROVED',
            'F1', 'F1_OPT', 'F1_CPT', 'J1', 'J1_AT', 'H1B', 'H1B_TRANSFER',
            'H1B_CAP_EXEMPT', 'H4', 'H4_EAD', 'L1A', 'L1B', 'L2', 'L2_EAD',
            'O1', 'TN', 'E3', 'E3_EAD', 'E2', 'E2_EAD', 'TPS_EAD', 'ASYLUM_EAD',
            'REFUGEE_EAD', 'DACA_EAD',
            name='visa_status_enum'
        ),
        nullable=True
    )
    notes = Column(Text)
    level3date = Column(DateTime)
    demo = Column(String(1), server_default="N")
    refresh_token = Column(String(255))
    refresh_token_expiry = Column(DateTime)




# ------------------------------------------- Leads----------------------------------------
class LeadORM(Base):
    __tablename__ = "lead"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    full_name = Column(String(255))
    entry_date = Column(DateTime)
    phone = Column(String(20))
    email = Column(String(255), nullable=False)
    workstatus = Column(
        SQLAEnum(
            'US_CITIZEN', 'GREEN_CARD', 'GC_EAD', 'I485_EAD', 'I140_APPROVED',
            'F1', 'F1_OPT', 'F1_CPT', 'J1', 'J1_AT', 'H1B', 'H1B_TRANSFER',
            'H1B_CAP_EXEMPT', 'H4', 'H4_EAD', 'L1A', 'L1B', 'L2', 'L2_EAD',
            'O1', 'TN', 'E3', 'E3_EAD', 'E2', 'E2_EAD', 'TPS_EAD', 'ASYLUM_EAD',
            'REFUGEE_EAD', 'DACA_EAD',
            name='visa_status_enum'
        ),
        nullable=True
    )
    status = Column(String(45), nullable=False, server_default="Open")
    secondary_email = Column(String(255))
    secondary_phone = Column(String(20))
    address = Column(String(255))
    closed_date = Column(Date)
    notes = Column(String(500))
    massemail_unsubscribe = Column(Boolean, nullable=True)
    massemail_email_sent = Column(Boolean, nullable=True)
    moved_to_candidate = Column(Boolean, server_default='0')
    last_modified = Column(
        DateTime,
        default=func.now(),       # set automatically on insert
        onupdate=func.now()       # update automatically when record changes
    )


class PotentialLeadORM(Base):
    __tablename__ = "potential_leads"

    id = Column(Integer, primary_key=True, autoincrement=True)
    full_name = Column(String(150), nullable=False)
    email = Column(String(150), unique=True)
    phone = Column(String(30))
    profession = Column(String(150))
    linkedin_id = Column(String(255), unique=True)
    internal_linkedin_id = Column(String(255))
    entry_date = Column(DateTime, server_default=func.now())
    work_status = Column(String(50))
    location = Column(String(150))
    notes = Column(Text)
    lastmoddatetime = Column(
        TIMESTAMP, server_default=func.now(), onupdate=func.now())
    outreach_connection_status = Column(
        SQLAEnum(OutreachConnectionStatusEnum, values_callable=lambda x: [e.value for e in x]),
        default=OutreachConnectionStatusEnum.not_sent.value,
        server_default="not_sent"
    )
    outreach_message_status = Column(
        SQLAEnum(OutreachMessageStatusEnum, values_callable=lambda x: [e.value for e in x]),
        default=OutreachMessageStatusEnum.not_sent.value,
        server_default="not_sent"
    )

# -------------------------------------------------------------------------------


# .......................................NEW INNOVAPATH..............................


class TalentSearch(Base):
    __tablename__ = "talent_search"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String(100))
    email = Column(String(100))
    phone = Column(String(20))
    role = Column(String(50))
    experience = Column(Integer)
    location = Column(String(100))
    availability = Column(String(50))
    skills = Column(Text)


class VendorTypeEnum(str, enum.Enum):
    client = "client"
    third_party_vendor = "third-party-vendor"
    implementation_partner = "implementation-partner"
    sourcer = "sourcer"
    contact_from_ip = "contact-from-ip"


class Vendor(Base):
    __tablename__ = "vendor"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String(255), nullable=True)
    phone_number = Column(String(50))
    secondary_phone = Column(String(50))
    email = Column(String(255), unique=True, index=True)
    type = Column(
        SQLAEnum(
            VendorTypeEnum,
            values_callable=lambda x: [e.value for e in x]
        ),
        nullable=False,
        server_default=VendorTypeEnum.client.value
    )
    notes = Column(Text)
    linkedin_id = Column(String(255))
    company_name = Column(String(255))
    location = Column(String(255))
    city = Column(String(50))
    postal_code = Column(String(20))
    address = Column(Text)
    country = Column(String(50))

    status = Column(
        SQLAEnum(
            "active",
            "working",
            "not_useful",
            "do_not_contact",
            "inactive",
            "prospect",
            name="vendorstatusenum"
        ),
        default="prospect"
    )
    linkedin_connected = Column(
        SQLAEnum("YES", "NO", name="yesnoenum"),
        default="NO"
    )
    intro_email_sent = Column(
        SQLAEnum("YES", "NO", name="yesnoenum2"),
        default="NO"
    )
    intro_call = Column(
        SQLAEnum("YES", "NO", name="yesnoenum3"),
        default="NO"
    )
    created_at = Column(TIMESTAMP, server_default=func.now())
    linkedin_internal_id = Column(String(255))
    last_modified_datetime = Column(TIMESTAMP, nullable=True)

# ------------------------------------------


class UnsubscribeUser(Base):
    __tablename__ = "massemail"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False)
    remove = Column(String(1), default='N')


# ------------------------------------- Candidate --------------------
class CandidateORM(Base):
    __tablename__ = "candidate"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    full_name = Column(String(100), nullable=True)
    enrolled_date = Column(Date, nullable=True)
    email = Column(String(100), nullable=True)
    phone = Column(String(100), nullable=True)
    status = Column(Enum('active', 'inactive', 'discontinued',
                    'break', 'closed', name='status_enum'), nullable=True)
    workstatus = Column(
        SQLAEnum(
            'US_CITIZEN', 'GREEN_CARD', 'GC_EAD', 'I485_EAD', 'I140_APPROVED',
            'F1', 'F1_OPT', 'F1_CPT', 'J1', 'J1_AT', 'H1B', 'H1B_TRANSFER',
            'H1B_CAP_EXEMPT', 'H4', 'H4_EAD', 'L1A', 'L1B', 'L2', 'L2_EAD',
            'O1', 'TN', 'E3', 'E3_EAD', 'E2', 'E2_EAD', 'TPS_EAD', 'ASYLUM_EAD',
            'REFUGEE_EAD', 'DACA_EAD',
            name='visa_status_enum'
        ),
        nullable=True
    )
    education = Column(String(200), nullable=True)
    workexperience = Column(String(200), nullable=True)
    ssn = Column(String(11), nullable=True)
    agreement = Column(String(1), default="N", nullable=True)
    onboarding_doc_submitted_at = Column(DateTime, nullable=True)
    secondaryemail = Column(String(100), nullable=True)    
    secondaryphone = Column(String(45), nullable=True)
    address = Column(String(300), nullable=True)
    zip_code = Column(String(20), nullable=True)
    linkedin_id = Column(String(100), nullable=True)
    dob = Column(Date, nullable=True)
    emergcontactname = Column(String(100), nullable=True)
    emergcontactemail = Column(String(100), nullable=True)
    emergcontactphone = Column(String(100), nullable=True)
    emergcontactaddrs = Column(String(300), nullable=True)
    fee_paid = Column(Integer, nullable=True)
    notes = Column(Text, nullable=True)
    batchid = Column(Integer, ForeignKey("batch.batchid"), nullable=True)
    github_link = Column(String(500), nullable=True)
    candidate_folder = Column(String(500), nullable=True)
    move_to_prep = Column(Boolean, default=False)
    placement_percentage = Column(Integer, default=13, nullable=True)
    enrollment_status = Column(String(50), default="not completed", nullable=True)

    joined_recordings = relationship(
        "Recording",
        secondary="candidate_classes",
        back_populates="joined_candidates"
    )
    joined_sessions = relationship(
        "Session",
        secondary="candidate_session",
        back_populates="joined_candidates"
    )
    interviews = relationship(
        "CandidateInterview", back_populates="candidate", cascade="all, delete-orphan")
    preparations = relationship(
        "CandidatePreparation", back_populates="candidate", cascade="all, delete-orphan")
    placements = relationship(
        "CandidatePlacementORM", back_populates="candidate", cascade="all, delete-orphan")
    marketing_records = relationship(
        "CandidateMarketingORM", back_populates="candidate", cascade="all, delete-orphan")
    preparation_records = relationship(
        "CandidatePreparation", back_populates="candidate")
    # marketing_records = relationship("CandidateMarketingORM", back_populates="candidate")

    interview_records = relationship(
        "CandidateInterview", back_populates="candidate")
    placement_records = relationship(
        "CandidatePlacementORM", back_populates="candidate")
    placement_records = relationship(
        "CandidatePlacementORM", foreign_keys="[CandidatePlacementORM.candidate_id]")

    batch = relationship("Batch", back_populates="candidates")
    preparation_records = relationship(
        "CandidatePreparation", back_populates="candidate", cascade="all, delete-orphan")




# --------------------- Candidate Marketing -----------------


class CandidateMarketingORM(Base):
    __tablename__ = "candidate_marketing"

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("candidate.id"), nullable=False)

    start_date = Column(Date, nullable=False)
    status = Column(Enum("active", "inactive"),
                    nullable=False, default="active")
    last_mod_datetime = Column(
        TIMESTAMP, default=datetime.utcnow, onupdate=datetime.utcnow)

    marketing_manager = Column(
        Integer, ForeignKey("employee.id"), nullable=True)

    imap_password = Column(String(50), nullable=True)
    email = Column(String(100), nullable=True)
    password = Column(String(100), nullable=True)
    priority = Column(Integer, nullable=True)
    google_voice_number = Column(String(100), nullable=True)
    linkedin_username = Column(String(100), nullable=True)
    linkedin_passwd = Column(String(100), nullable=True)
    linkedin_premium_end_date = Column(Date, nullable=True)
    notes = Column(Text, nullable=True)
    resume_url = Column(String(255), nullable=True)
    move_to_placement = Column(Boolean, default=False)
    candidate_intro = Column(Text, nullable=True)

    # Outreach Automation Flags
    run_daily_workflow = Column(Boolean, nullable=False, server_default="0")
    outreach_date = Column(Date, nullable=True, comment='Daily outreach target date')
    run_weekly_workflow = Column(Boolean, nullable=False, server_default="0")
    run_email_extraction = Column(Boolean, nullable=False, server_default="0")
    run_raw_positions_workflow = Column(Boolean, nullable=False, server_default="0")
    run_outreach_emails = Column(Boolean, nullable=False, server_default="0", comment='Flag to trigger weekly vendor outreach emails via Outreach service')
    linkedin_post = Column(Boolean, nullable=False, server_default="0")
    candidate_json = Column(JSON, nullable=True)
    # Outreach Metrics
    total_outreach_count = Column(Integer, nullable=False, default=0, server_default="0")
    daily_outreach_limit = Column(Integer, nullable=False, default=250, server_default="250")
    max_outreach_limit = Column(Integer, nullable=False, default=500, server_default="500")
    fcount = Column(Integer, nullable=False, default=0, server_default="0")
    
    
    # Relationships
    candidate = relationship(
        "CandidateORM", back_populates="marketing_records")
    marketing_manager_obj = relationship(
        "EmployeeORM", foreign_keys=[marketing_manager])
    # email_logs = relationship(
    #     "EmailActivityLogORM", back_populates="marketing", cascade="all, delete-orphan")


class CandidateLlmApiKeyORM(Base):
    """LLM API keys for a candidate — many rows per candidate and per provider."""

    __tablename__ = "candidate_llm_api_keys"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("candidate.id"), nullable=False, index=True)
    provider_name = Column(String(100), nullable=False)
    api_key = Column(Text, nullable=False)
    model_name = Column(String(200), nullable=True)
    created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    voice_enabled = Column(Boolean, nullable=False, default=False)
    is_default = Column(Boolean, nullable=False, default=False)
    status = Column(String(50), nullable=False, server_default="inactive")
    failure_reason = Column(Text, nullable=True)
    failure_code = Column(String(100), nullable=True)
    last_validated_at = Column(DateTime, nullable=True)


class GuestResumeORM(Base):
    """Per-user resume JSON and metadata stored securely for authenticated Guest accounts."""

    __tablename__ = "guest_resumes"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    authuser_id = Column(
        Integer,
        ForeignKey("authuser.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    resume_filename = Column(String(255), nullable=True)
    resume_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class GuestLlmApiKeyORM(Base):
    """LLM API keys stored securely for authenticated Guest accounts (scoped to authuser.id)."""

    __tablename__ = "guest_llm_api_keys"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    authuser_id = Column(
        Integer,
        ForeignKey("authuser.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider_name = Column(String(100), nullable=False)
    api_key = Column(Text, nullable=False)
    model_name = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    voice_enabled = Column(Boolean, nullable=False, default=False)
    is_default = Column(Boolean, nullable=False, default=False)
    status = Column(String(50), nullable=False, server_default="inactive")
    failure_reason = Column(Text, nullable=True)
    failure_code = Column(String(100), nullable=True)
    last_validated_at = Column(DateTime, nullable=True)


# # -------------------------------------- Candidate Interview -------------------------------


class CandidateInterview(Base):
    __tablename__ = "candidate_interview"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("candidate.id"), nullable=False)
    candidate = relationship("CandidateORM", back_populates="interviews")

    company = Column(String(200), nullable=False)
    company_type = Column(
        Enum(
            "client",
            "third-party-vendor",
            "implementation-partner",
            "sourcer",
            name="company_type_enum"
        ),
        nullable=True,
        default="client"
    )

    interviewer_emails = Column(Text, nullable=True)
    interviewer_contact = Column(Text, nullable=True)
    interviewer_linkedin = Column(String(500), nullable=True)
    interview_date = Column(Date, nullable=False)
    interview_time = Column(Time, nullable=True)

    mode_of_interview = Column(
        Enum(
            "Virtual", "In Person", "Phone", "Assessment", "AI Interview",
            name="mode_of_interview_enum"
        ),
        nullable=True,
        default="Virtual"
    )

    type_of_interview = Column(
        Enum(
            "Recruiter Call", "Technical", "HR", "Prep Call",
            name="type_of_interview_enum"
        ),
        nullable=True,
        default="Recruiter Call"
    )

    transcript = Column(String(500), nullable=True)
    recording_link = Column(String(500), nullable=True)
    audio_link = Column(String(500), nullable=True)
    backup_recording_url = Column(String(500), nullable=True)
    job_posting_url = Column(String(500), nullable=True)
    q_a = Column(Text, nullable=True)
    email_text = Column(Text, nullable=True)

    feedback = Column(
        Enum("Pending", "Positive", "Negative", name="feedback_enum"),
        nullable=True,
        default="Pending"
    )

    feedback_text = Column(Text, nullable=True)
    job_description = Column(Text, nullable=True)
    position_title = Column(String(255), nullable=True)
    notes = Column(Text, nullable=True)
    position_id = Column(BigInteger, ForeignKey("job_listing.id", ondelete="SET NULL"), nullable=True)
    gcal_event_id = Column(String(255), nullable=True)  # Google Calendar event ID for auto-sync
    duration_minutes = Column(Integer, nullable=True, default=60)  # Calendar event duration in minutes
    last_mod_datetime = Column(
        TIMESTAMP, server_default=func.now(), onupdate=func.now())

    position = relationship("JobListingORM")


# -------------------------------------- Candidate Placement -------------------------------

class CandidatePlacementORM(Base):
    __tablename__ = "candidate_placement"

    id = Column(Integer, primary_key=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey(
        "candidate.id", ondelete="CASCADE"), nullable=False)

    position = Column(String(255), nullable=True)
    company = Column(String(200), nullable=False)
    placement_date = Column(Date, nullable=False)
    joining_date = Column(Date, nullable=True)
    type = Column(Enum('Company', 'Client', 'Vendor',
                  'Implementation Partner'), nullable=True)

    status = Column(Enum('Active', 'Inactive'), nullable=False)
    no_of_installments = Column(
        Enum('1', '2', '3', '4', '5', name="installment_enum"),
        nullable=True
    )

    base_salary_offered = Column(DECIMAL(10, 2), nullable=True)
    benefits = Column(Text, nullable=True)
    fee_paid = Column(DECIMAL(10, 2), nullable=True)
    notes = Column(Text, nullable=True)
    last_mod_datetime = Column(TIMESTAMP, default=None, onupdate=None)

    candidate = relationship("CandidateORM", back_populates="placements")

# -------------------------------------- Candidate Preparation -------------------------------


class CandidatePreparation(Base):
    __tablename__ = "candidate_preparation"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("candidate.id"), nullable=False)

    candidate = relationship(
        "CandidateORM",
        back_populates="preparation_records",
        overlaps="preparations"
    )

    instructor1_id = Column(Integer, ForeignKey("employee.id"), nullable=True)
    instructor2_id = Column(Integer, ForeignKey("employee.id"), nullable=True)
    instructor3_id = Column(Integer, ForeignKey("employee.id"), nullable=True)

    instructor1 = relationship(
        "EmployeeORM", foreign_keys=[instructor1_id], overlaps="instructor1_employee"
    )
    instructor2 = relationship(
        "EmployeeORM", foreign_keys=[instructor2_id], overlaps="instructor2_employee"
    )
    instructor3 = relationship(
        "EmployeeORM", foreign_keys=[instructor3_id], overlaps="instructor3_employee"
    )

    start_date = Column(Date, nullable=False, server_default="CURRENT_DATE")
    status = Column(Enum("active", "inactive"),
                    nullable=False, default="active")

    rating = Column(Enum("excellent", "very good", "good",
                    "average", "need to improve"), nullable=True)
    communication = Column(Enum("excellent", "very good",
                           "good", "average", "need to improve"), nullable=True)
    years_of_experience = Column(Integer, nullable=True)

    target_date = Column(Date, nullable=True)
    notes = Column(Text, nullable=True)
    # linkedin_id = Column(String(255), nullable=True)
    github_url = Column(String(255), nullable=True)
    resume_url = Column(String(255), nullable=True)
    last_mod_datetime = Column(TIMESTAMP, nullable=True)
    move_to_mrkt = Column(Boolean, default=False, nullable=False)

# ---------------------------------------------------------------

# -----------------------------Placement_Fee_Collection---------------------------------

class AmountCollectedEnum(str, enum.Enum):
    yes = "yes"
    no = "no"

class PlacementFeeCollection(Base):
    __tablename__ = "placement_fee_collection"

    id = Column(Integer, primary_key=True, autoincrement=True)
    placement_id = Column(Integer, ForeignKey("candidate_placement.id"), nullable=False)
    installment_id = Column(Integer, nullable=True)
    deposit_date = Column(Date, nullable=True)
    deposit_amount = Column(DECIMAL(10, 2), nullable=True)
    amount_collected = Column(Enum(AmountCollectedEnum), nullable=False, default=AmountCollectedEnum.no)
    lastmod_user_id = Column(Integer, nullable=True)
    last_mod_date = Column(
        TIMESTAMP,
        nullable=True,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp()
    )

# ----------------------------- Placement Commission --------------------------------

class PlacementCommissionORM(Base):
    __tablename__ = "placement_commission"

    id = Column(Integer, primary_key=True, autoincrement=True)
    placement_id = Column(
        Integer,
        ForeignKey("candidate_placement.id", ondelete="CASCADE"),
        nullable=False,
    )
    employee_id = Column(
        Integer,
        ForeignKey("employee.id", ondelete="CASCADE"),
        nullable=False,
    )
    amount = Column(DECIMAL(10, 2), nullable=False)
    lastmod_user_id = Column(
        Integer,
        ForeignKey("employee.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(TIMESTAMP, nullable=True, server_default=func.current_timestamp())
    lastmod_datetime = Column(
        TIMESTAMP,
        nullable=True,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
    )

    __table_args__ = (
        UniqueConstraint("placement_id", "employee_id", name="unique_placement_employee"),
    )

    placement = relationship("CandidatePlacementORM", foreign_keys=[placement_id])
    employee = relationship("EmployeeORM", foreign_keys=[employee_id])
    lastmod_user = relationship("EmployeeORM", foreign_keys=[lastmod_user_id])
    scheduler_entries = relationship(
        "PlacementCommissionSchedulerORM",
        back_populates="commission",
        cascade="all, delete-orphan",
    )


class PlacementCommissionSchedulerORM(Base):
    __tablename__ = "placement_commission_scheduler"

    id = Column(Integer, primary_key=True, autoincrement=True)
    placement_commission_id = Column(
        Integer,
        ForeignKey("placement_commission.id", ondelete="CASCADE"),
        nullable=False,
    )
    installment_no = Column(Integer, nullable=False)
    installment_amount = Column(DECIMAL(10, 2), nullable=False)
    scheduled_date = Column(Date, nullable=False)
    payment_status = Column(
        Enum("Pending", "Paid", name="commission_payment_status_enum"),
        nullable=True,
        default="Pending",
        server_default="Pending",
    )
    created_at = Column(TIMESTAMP, nullable=True, server_default=func.current_timestamp())

    __table_args__ = (
        UniqueConstraint(
            "placement_commission_id", "installment_no", name="unique_installment"
        ),
    )

    commission = relationship("PlacementCommissionORM", back_populates="scheduler_entries")


class EmployeeORM(Base):
    __tablename__ = "employee"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), nullable=True)
    email = Column(String(150), nullable=True, unique=True)
    phone = Column(String(150), nullable=True)
    address = Column(String(250), nullable=True)
    state = Column(String(150), nullable=True)
    dob = Column(Date, nullable=True)
    startdate = Column(Date, nullable=True)
    instructor = Column(Integer, nullable=True)
    enddate = Column(Date, nullable=True)
    notes = Column(Text, nullable=True)
    # status = Column(Integer, nullable=True)
    status = Column(Integer)
    aadhaar = Column(String(20), nullable=True, unique=True)
    tasks = relationship("EmployeeTaskORM", back_populates="employee")

    tasks = relationship("EmployeeTaskORM", back_populates="employee")

# Class EmployeeTaskORM moved to below ProjectORM to support relationship


class CandidateStatus(str, enum.Enum):
    active = "active"
    break_ = "break"
    not_responding = "not responding"
    inactive = "inactive"


# -------------------- Enums --------------------


class VendorContactExtractsORM(Base):
    __tablename__ = "vendor_contact_extracts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    full_name = Column(String(255), nullable=True)
    email = Column(String(255), nullable=True, unique=True)
    phone = Column(String(50), nullable=True)
    linkedin_id = Column(String(255), nullable=True)
    company_name = Column(String(255), nullable=True)
    location = Column(String(255), nullable=True)
    extraction_date = Column(Date, nullable=True)
    moved_to_vendor = Column(Boolean, default=False)
    moved_at = Column(DateTime, nullable=True)
    vendor_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    linkedin_internal_id = Column(String(255), nullable=True)
    notes = Column(String(100), nullable=True)
    job_source = Column(String(40), nullable=True)
    source_email = Column(String(255), nullable=True)
    last_modified_datetime = Column(DateTime, server_default=func.now(), onupdate=func.now())

# -------------------- ORM: vendor-daily-activity --------------------


class YesNoEnum(str, enum.Enum):
    YES = "YES"
    NO = "NO"

class CourseContent(Base):
    __tablename__ = "course_content"

    id = Column(Integer, primary_key=True, index=True)
    Fundamentals = Column(String(255), nullable=True)
    AIML = Column(String(255), nullable=False)
    UI = Column(String(255), nullable=True)
    QE = Column(String(255), nullable=True)


class CourseMaterial(Base):
    __tablename__ = "course_material"

    id = Column(Integer, primary_key=True, index=True)
    subjectid = Column(Integer, nullable=False, default=0)
    courseid = Column(Integer, nullable=False)
    name = Column(String(250), nullable=False)
    description = Column(String(500))
    type = Column(String(1), nullable=False, default='P')
    link = Column(String(500), nullable=False)
    sortorder = Column(Integer, nullable=False, default=9999)


# ----------------------Resources--------------------


class Course(Base):
    __tablename__ = "course"
    id = Column(Integer, primary_key=True, autoincrement=True, index=True)
    name = Column(String(255))
    alias = Column(String(100), unique=True)
    description = Column(Text, nullable=True)
    syllabus = Column(Text, nullable=True)
    lastmoddatetime = Column(
        DateTime, default=datetime.now, onupdate=datetime.now)
    subjects = relationship("CourseSubject", back_populates="course")
    batches = relationship("Batch", back_populates="course")


class Subject(Base):
    __tablename__ = "subject"
    id = Column(Integer, primary_key=True, autoincrement=True, index=True)
    name = Column(String(255))
    description = Column(String(300), nullable=False)
    lastmoddatetime = Column(
        DateTime, default=datetime.now, onupdate=datetime.now)
    course_subjects = relationship("CourseSubject", back_populates="subject")
    recordings = relationship("Recording", back_populates="subject")
    recordings = relationship("Recording", back_populates="subject_rel")


class CourseSubject(Base):
    __tablename__ = "course_subject"
    subject_id = Column(Integer, ForeignKey("subject.id"), primary_key=True)
    course_id = Column(Integer, ForeignKey("course.id"), primary_key=True)
    lastmoddatetime = Column(
        DateTime, default=datetime.now, onupdate=datetime.now)

    course = relationship("Course", back_populates="subjects")
    subject = relationship("Subject", back_populates="course_subjects")

    # --------------------------------------------------------


class Batch(Base):
    __tablename__ = "batch"

    batchid = Column(Integer, primary_key=True, index=True, autoincrement=True)
    batchname = Column(String(100), nullable=False)
    orientationdate = Column(Date, nullable=True)
    subject = Column(String(45), nullable=False, default="ML")
    startdate = Column(Date, nullable=True)
    enddate = Column(Date, nullable=True)
    courseid = Column(Integer, ForeignKey("course.id"), nullable=True)

    course = relationship("Course", back_populates="batches")
    recording_batches = relationship("RecordingBatch", back_populates="batch")

    candidates = relationship("CandidateORM", back_populates="batch")

class CandidateClass(Base):
    __tablename__ = "candidate_classes"
    candidate_id = Column(Integer, ForeignKey("candidate.id", ondelete="CASCADE"),primary_key=True)
    recording_id = Column(Integer, ForeignKey("recording.id", ondelete="CASCADE"), primary_key=True)

class CandidateSession(Base):
    __tablename__ = "candidate_session"
    candidate_id = Column(Integer, ForeignKey("candidate.id", ondelete="CASCADE"), primary_key=True)
    session_id = Column(Integer, ForeignKey("session.sessionid", ondelete="CASCADE"), primary_key=True)

class Recording(Base):
    __tablename__ = "recording"
    id = Column(Integer, primary_key=True, index=True)
    # batchname = Column(String(255))
    description = Column(Text)
    type = Column(String(50))
    classdate = Column(DateTime, nullable=True)
    link = Column(String(1024))
    videoid = Column(String(255))
    subject = Column(String(255))
    filename = Column(String(255))
    lastmoddatetime = Column(DateTime)
    backup_url = Column(String(400))
    new_subject_id = Column(Integer, ForeignKey("subject.id"))

    subject_rel = relationship("Subject", back_populates="recordings")
    recording_batches = relationship(
        "RecordingBatch", back_populates="recording", cascade="all, delete-orphan")
    
    joined_candidates = relationship(
        "CandidateORM",
        secondary = "candidate_classes",
        back_populates="joined_recordings",
    )

    @property
    def joined_candidate_ids(self):
        return [c.id for c in self.joined_candidates]

class RecordingBatch(Base):
    __tablename__ = "recording_batch"
    recording_id = Column(Integer, ForeignKey(
        "recording.id"), primary_key=True)
    batch_id = Column(Integer, ForeignKey("batch.batchid"), primary_key=True)

    recording = relationship("Recording", back_populates="recording_batches")
    batch = relationship("Batch", back_populates="recording_batches")


# ----------------Sessions ---------------------
class Session(Base):
    __tablename__ = "session"
    sessionid = Column(Integer, primary_key=True, index=True)
    title = Column(String(500))
    status = Column(String(45), nullable=False)
    link = Column(String(1024))
    videoid = Column(String(255))
    backup_url = Column(String(200))
    type = Column(String(50))
    sessiondate = Column(DateTime)
    lastmoddatetime = Column(DateTime)
    # subject_id = Column(Integer, ForeignKey("subject.id"))
    subject_id = Column(Integer, nullable=False, default=0)
    # subject = relationship("Subject", back_populates="sessions")
    subject = Column(String(45))
    notes = Column(String(100))
  # -------------------Internal documents--------------------
    joined_candidates = relationship(
        "CandidateORM",
        secondary="candidate_session",
        back_populates="joined_sessions"
    )

    @property
    def joined_candidate_ids(self):
        return [c.id for c in self.joined_candidates]


class InternalDocument(Base):
    __tablename__ = "internal_documents"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(150), nullable=False)
    description = Column(String(500), nullable=True)
    # filename = Column(String(300), nullable=False)
    file = Column(String(1024), nullable=True)


# -------------------- Job Types --------------------
class JobTypeORM(Base):
    __tablename__ = "job_types"


    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    unique_id = Column(String(100), nullable=False, unique=True)
    name = Column(String(255), nullable=False)
    job_owner_1 = Column(Integer, ForeignKey("employee.id"), nullable=True)
    job_owner_2 = Column(Integer, ForeignKey("employee.id"), nullable=True)
    job_owner_3 = Column(Integer, ForeignKey("employee.id"), nullable=True)
    category = Column(Enum("manual", "automation", name="job_type_category"), nullable=False, server_default="manual")
    description = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    lastmod_date_time = Column(TIMESTAMP, server_default=func.current_timestamp(
    ), onupdate=func.current_timestamp())
    lastmod_user_id = Column(Integer, ForeignKey("employee.id"), nullable=True)


# -------------------- Job Activity Log --------------------
class JobActivityLogORM(Base):
    __tablename__ = "job_activity_log"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    job_type_id = Column(Integer, ForeignKey("job_types.id"), nullable=False)
    candidate_id = Column(Integer, ForeignKey("candidate.id"), nullable=True)
    employee_id = Column(Integer, ForeignKey("employee.id"), nullable=True)
    activity_date = Column(Date, nullable=False)
    activity_count = Column(Integer, default=0)
    notes = Column(Text, nullable=True)
    lastmod_user_id = Column(Integer, ForeignKey("employee.id"), nullable=True)
    lastmod_date_time = Column(
        TIMESTAMP,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp()
    )

    # Relationships
    job_type = relationship("JobTypeORM")
    candidate = relationship("CandidateORM")
    employee = relationship("EmployeeORM", foreign_keys=[employee_id])
    lastmod_user = relationship("EmployeeORM", foreign_keys=[lastmod_user_id])


# -------------------- Job Automation Keywords --------------------
class JobAutomationKeywordORM(Base):
    __tablename__ = "job_automation_keywords"

    id = Column(BigInteger, primary_key=True, index=True, autoincrement=True)
    category = Column(String(50), nullable=False, comment="blocked_personal_domain, allowed_staffing_domain, etc.")
    source = Column(String(50), nullable=False, server_default="email_extractor", comment="Which extractor uses this")
    keywords = Column(Text, nullable=False, comment="Comma-separated: gmail.com,yahoo.com,outlook.com")
    match_type = Column(
        Enum("exact", "contains", "regex", name="match_type_enum"),
        nullable=False,
        server_default="contains",
        comment="How to match"
    )
    action = Column(
        Enum("allow", "block", name="action_enum"),
        server_default="block",
        comment="allow or block"
    )
    priority = Column(Integer, server_default="100", comment="Lower = higher priority. Allowlist=1, Blocklist=100")
    context = Column(Text, nullable=True, comment="Why this filter exists")
    is_active = Column(Boolean, server_default="1")
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp())
    updated_at = Column(
        TIMESTAMP,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp()
    )



class CompanyHRContact(Base):
    __tablename__ = "company_hr_contacts"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String(255))
    email = Column(String(255), unique=True, index=True)
    phone = Column(String(50))
    company_name = Column(String(255))
    location = Column(String(500))
    job_title = Column(String(255))
    is_immigration_team = Column(Boolean, default=False)
    extraction_date = Column(TIMESTAMP, server_default=func.now())




# -------------------- Projects --------------------
class EmailSMTPCredentialsORM(Base):
    __tablename__ = "email_smtp_credentials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    email = Column(String(150), nullable=False, unique=True)
    password = Column(String(255), nullable=False)
    app_password = Column(String(255), nullable=True)
    daily_limit = Column(Integer, nullable=False)
    note = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime, 
        nullable=False, 
        server_default=func.now(), 
        onupdate=func.now()
    )
    current_day_sent = Column(Integer, nullable=False, server_default="0")
    last_reset_date = Column(Date, nullable=False, server_default=func.current_date())
    is_warming_up = Column(Boolean, nullable=False, server_default="0")
    warmup_started_at = Column(DateTime, nullable=True)
    warmup_daily_limit = Column(Integer, nullable=True, server_default="5")
    last_used_at = Column(DateTime, nullable=True)
    is_healthy = Column(Boolean, nullable=False, server_default="1")


# -------------------- Personal Domain Contact --------------------
class PersonalDomainContact(Base):
    __tablename__ = "personal_domain_contact"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(310), nullable=True)
    job_title = Column(String(255), nullable=True)
    address1 = Column(String(255), nullable=True)
    address2 = Column(String(255), nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(50), nullable=True)
    postal_code = Column(String(20), nullable=True)
    country = Column(String(50), nullable=True)
    phone = Column(String(50), nullable=True)
    phone_ext = Column(String(20), nullable=True)
    linkedin_id = Column(String(255), nullable=True)
    linkedin_internal_id = Column(String(255), nullable=True)
    email = Column(String(255), nullable=False, unique=True)
    notes = Column(Text, nullable=True)
    created_datetime = Column(DateTime(6), nullable=False, server_default=func.now())
    created_userid = Column(String(128), nullable=False, server_default='system')
    lastmod_datetime = Column(DateTime(6), nullable=False, server_default=func.now(), onupdate=func.now())
    lastmod_userid = Column(String(128), nullable=False, server_default='system')


# -------------------- Outreach Email Recipients --------------------
class OutreachEmailRecipient(Base):
    __tablename__ = "outreach_email_recipients"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    email = Column(String(255), nullable=False)
    email_invalid = Column(Boolean, nullable=False, default=False)
    domain_invalid = Column(Boolean, nullable=False, default=False)
    email_lc = Column(String(255), Computed("lower(email)"), unique=True)
    source_type = Column(String(50), nullable=False)
    source_id = Column(BigInteger, nullable=True)
    status = Column(String(50), nullable=False, default='ACTIVE')
    unsubscribe_flag = Column(Boolean, nullable=False, default=False)
    unsubscribe_at = Column(TIMESTAMP, nullable=True)
    unsubscribe_reason = Column(String(255), nullable=True)
    bounce_flag = Column(Boolean, nullable=False, default=False)
    bounce_type = Column(String(20), nullable=True)
    bounce_reason = Column(String(255), nullable=True)
    bounce_code = Column(String(100), nullable=True)
    bounced_at = Column(TIMESTAMP, nullable=True)
    complaint_flag = Column(Boolean, nullable=False, default=False)
    complained_at = Column(TIMESTAMP, nullable=True)
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP, nullable=True, onupdate=func.now())


class ProjectORM(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    owner = Column(String(150), nullable=False)
    start_date = Column(Date, nullable=False)
    target_end_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)
    priority = Column(Enum('Low', 'Medium', 'High', 'Critical'), default='Medium')
    status = Column(Enum('Planned', 'In Progress', 'Completed', 'On Hold', 'Cancelled'), default='Planned')
    created_at = Column(TIMESTAMP, server_default=func.now())
    updated_at = Column(TIMESTAMP, server_default=func.now(), onupdate=func.now())

    tasks = relationship("EmployeeTaskORM", back_populates="project")


class EmployeeTaskORM(Base):
    __tablename__ = "employee_task"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employee.id", ondelete="CASCADE"), nullable=False)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    task = Column(String(255), nullable=False)
    assigned_date = Column(Date, nullable=False)
    due_date = Column(Date, nullable=True)
    status = Column(Enum("pending", "in_progress", "completed", "blocked"), default="pending")
    priority = Column(Enum("low", "medium", "high", "urgent"), default="medium")
    notes = Column(Text, nullable=True)
    
    employee = relationship("EmployeeORM", back_populates="tasks")
    project = relationship("ProjectORM", back_populates="tasks")


class EmailPositionORM(Base):
    __tablename__ = "email_positions"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    candidate_id = Column(Integer, ForeignKey("candidate_marketing.id"), nullable=True,
                         comment='ID from candidate_marketing table - tracks which candidate inbox this came from')
    source = Column(String(50), nullable=False,
                    comment='linkedin, email, job_board, scraper')
    source_uid = Column(String(255), nullable=True,
                        comment='external job id or message id')
    extracted_at = Column(
        TIMESTAMP, nullable=False, server_default=func.now())
    extractor_version = Column(String(50), nullable=True)
    title = Column(String(500), nullable=True)
    company = Column(String(255), nullable=True)
    location = Column(String(255), nullable=True)
    zip = Column(String(20), nullable=True)
    description = Column(Text, nullable=True)  # mediumtext maps to Text in SQLAlchemy
    contact_info = Column(
        Text, nullable=True, comment='emails, phones, linkedin, free text')
    notes = Column(Text, nullable=True,
                   comment='any additional extractor notes')
    payload = Column(
        JSON, nullable=True, comment='full extractor payload if available')
    error_message = Column(Text, nullable=True)
    processed_at = Column(TIMESTAMP, nullable=True)
    created_at = Column(TIMESTAMP, nullable=False,
                        server_default=func.now())

    __table_args__ = (
        Index('idx_email_source_uid', 'source', 'source_uid'),
        Index('idx_email_extracted_at', 'extracted_at'),
        Index('idx_email_candidate_id', 'candidate_id'),
    )



class AutomationContactExtractORM(Base):
    __tablename__ = "automation_contact_extracts"
    id = Column(BigInteger, primary_key=True, autoincrement=True)

    # Identity
    full_name = Column(String(255), nullable=True)
    email = Column(String(255), nullable=True)
    email_lc = Column(String(255), FetchedValue())
    email_key = Column(String(255), FetchedValue())
    phone = Column(String(50), nullable=True)

    # Company Information
    company_name = Column(String(255), nullable=True)
    job_title = Column(String(255), nullable=True)

    # Location
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    country = Column(String(100), nullable=True)
    postal_code = Column(String(20), nullable=True)

    # LinkedIn
    linkedin_id = Column(String(255), nullable=True)
    linkedin_internal_id = Column(String(255), nullable=True)
    linkedin_key = Column(String(255), FetchedValue())

    # Source metadata
    source_type = Column(String(50), nullable=False, comment='email_extractor, linkedin_scraper, job_scraper')
    source_reference = Column(String(255), nullable=True, comment='message_id, job_id, etc')
    raw_payload = Column(JSON, nullable=True)

    # Routing control
    classification = Column(
        SQLAEnum(
            'company_contact',
            'personal_domain_contact',
            'linkedin_only_contact',
            'company_only',
            'unknown',
            name='contact_classification_enum'
        ),
        server_default='unknown'
    )

    processing_status = Column(
        SQLAEnum(
            'new',
            'classified',
            'moved',
            'duplicate',
            'error',
            name='contact_processing_status_enum'
        ),
        nullable=False,
        server_default='new'
    )

    target_table = Column(String(50), nullable=True, comment='where it was moved')
    target_id = Column(BigInteger, nullable=True, comment='id in target table')

    error_message = Column(Text, nullable=True)

    # Email Validation
    email_invalid = Column(Boolean, nullable=False, server_default='0')
    domain_invalid = Column(Boolean, nullable=False, server_default='0')
    mailbox_invalid = Column(Boolean, nullable=False, server_default='0')

    last_email_sent_at = Column(DateTime, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.now(), onupdate=func.now())
    updated_at = Column(TIMESTAMP, server_default=func.now(), onupdate=func.now())

    bounced_flag = Column(Boolean, nullable=False, server_default='0')
    unsubscribed_flag = Column(Boolean, nullable=False, server_default='0')
    complained_flag = Column(Boolean, nullable=False, server_default='0')

    bounced_at = Column(DateTime, nullable=True)
    unsubscribed_at = Column(DateTime, nullable=True)
    complained_at = Column(DateTime, nullable=True)

    # Timestamps

    processed_at = Column(TIMESTAMP, nullable=True)
    
    __table_args__ = (
        UniqueConstraint('email_key', 'linkedin_key', name='uq_email_linkedin'),
        Index('idx_status', 'processing_status'),
        Index('idx_classification', 'classification'),
        Index('idx_company', 'company_name'),
    )


class JobListingORM(Base):
    __tablename__ = "job_listing"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    title = Column(String(255), nullable=False)
    normalized_title = Column(
        String(255), nullable=True, comment='standardized role name')
    company_name = Column(String(255), nullable=False)
    company_id = Column(Integer, nullable=True,
                        comment='future reference to company table')
    position_type = Column(SQLAEnum(PositionTypeEnum), nullable=False, server_default=PositionTypeEnum.full_time.value)
    employment_mode = Column(SQLAEnum(EmploymentModeEnum), nullable=False, server_default=EmploymentModeEnum.hybrid.value)
    source = Column(
        SQLAEnum(
            'bot_linkedin_post_contact_extractor',
            'bot_linkedin_message_extraction',
            'email',
            'linkedin',
            'job_board',
            'scraper',
            'hiring.cafe',
            'trueup.io',
            'interview_modal',
            'email_bot_llm_local',
            'jobright',
            name='job_listing_source_enum'
        ),
        nullable=False,
        server_default='linkedin',
        comment='source of job extraction'
    )
    source_uid = Column(String(255), nullable=True)
    source_job_id = Column(String(255), nullable=True)
    location = Column(String(255), nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    zip = Column(String(20), nullable=True)
    country = Column(String(100), nullable=True)
    contact_email = Column(String(255), nullable=True)
    contact_phone = Column(String(50), nullable=True)
    contact_linkedin = Column(String(255), nullable=True)
    job_url = Column(String(500), nullable=True)
    job_url_type = Column(String(50), nullable=True)
    description = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    status = Column(SQLAEnum(PositionStatusEnum),
                    nullable=False, server_default='open')
    confidence_score = Column(DECIMAL(
        5, 2), nullable=True, comment='extraction or matching confidence')
    created_at = Column(TIMESTAMP, server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP, server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint('source', 'source_uid', name='uniq_source_job'),
    )


class JobLinkClicksORM(Base):
    __tablename__ = "job_link_clicks"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    authuser_id = Column(Integer, ForeignKey("authuser.id"), nullable=False)
    job_listing_id = Column(BigInteger, ForeignKey("job_listing.id"), nullable=False)
    click_count = Column(Integer, default=1)
    first_clicked_at = Column(DateTime, server_default=func.now())
    last_clicked_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint('authuser_id', 'job_listing_id', name='unique_candidate_job'),
    )



# -------------------- Delivery Engines --------------------
class DeliveryEngineORM(Base):
    __tablename__ = "delivery_engines"

    id = Column(BigIntegerUnsigned, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    engine_type = Column(SQLAEnum("smtp", "mailgun", "sendgrid", "aws_ses", "outlook_api"), nullable=False)
    host = Column(String(255), nullable=True)
    port = Column(Integer, nullable=True)
    api_key = Column(String(255), nullable=True)
    username = Column(String(255), nullable=True)
    password = Column(String(255), nullable=True)
    from_email = Column(String(255), nullable=False)
    from_name = Column(String(255), nullable=True)
    max_recipients_per_run = Column(Integer, nullable=True)
    batch_size = Column(Integer, nullable=True, server_default="50")
    rate_limit_per_minute = Column(Integer, nullable=True, server_default="60")
    dedupe_window_minutes = Column(Integer, nullable=True)
    retry_policy = Column(JSON, nullable=True)
    max_retries = Column(Integer, nullable=False, server_default="3")
    timeout_seconds = Column(Integer, nullable=False, server_default="600")
    status = Column(SQLAEnum("active", "inactive", "deprecated"), server_default="active")
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp(), onupdate=func.current_timestamp())


# -------------------- Email Templates --------------------
class EmailTemplateORM(Base):
    __tablename__ = "email_templates"

    id = Column(BigIntegerUnsigned, primary_key=True, autoincrement=True)
    template_key = Column(String(100), nullable=False)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    subject = Column(String(255), nullable=False)
    content_html = Column(Text, nullable=False)
    content_text = Column(Text, nullable=True)
    parameters = Column(JSON, nullable=True)
    status = Column(SQLAEnum("draft", "active", "inactive"), server_default="draft")
    version = Column(Integer, server_default="1")
    created_time = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp())
    last_mod_time = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp(), onupdate=func.current_timestamp())
    last_mod_user_id = Column(BigIntegerUnsigned, nullable=True)


# -------------------- Automation Workflows --------------------
class AutomationWorkflowORM(Base):
    __tablename__ = "automation_workflows"

    id = Column(BigIntegerUnsigned, primary_key=True, autoincrement=True)
    workflow_key = Column(String(128), nullable=False, unique=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    workflow_type = Column(SQLAEnum("email_sender", "extractor", "transformer", "webhook", "sync"), nullable=False)
    owner_id = Column(Integer, ForeignKey("employee.id"), nullable=True)
    status = Column(SQLAEnum("draft", "active", "paused", "inactive", "archived"), nullable=False, server_default="draft")
    email_template_id = Column(BigIntegerUnsigned, ForeignKey("email_templates.id"), nullable=True)
    delivery_engine_id = Column(BigIntegerUnsigned, ForeignKey("delivery_engines.id"), nullable=True)
    credentials_list_sql = Column(Text, nullable=True)
    recipient_list_sql = Column(Text, nullable=True)
    parameters_config = Column(JSON, nullable=True)
    version = Column(Integer, nullable=False, server_default="1")
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp(), onupdate=func.current_timestamp())
    last_mod_user_id = Column(BigIntegerUnsigned, nullable=True)

    # Relationships
    owner = relationship("EmployeeORM")
    template = relationship("EmailTemplateORM")
    delivery_engine = relationship("DeliveryEngineORM")


# -------------------- Automation Workflows Schedule --------------------
class AutomationWorkflowScheduleORM(Base):
    __tablename__ = "automation_workflows_schedule"

    id = Column(BigIntegerUnsigned, primary_key=True, autoincrement=True)
    automation_workflow_id = Column(BigIntegerUnsigned, ForeignKey("automation_workflows.id"), nullable=False)
    timezone = Column(String(64), nullable=False, server_default="America/Los_Angeles")
    cron_expression = Column(String(64), nullable=True)
    frequency = Column(SQLAEnum("once", "daily", "weekly", "monthly", "custom"), nullable=False)
    interval_value = Column(Integer, nullable=False, server_default="1")
    next_run_at = Column(TIMESTAMP, nullable=True)
    last_run_at = Column(TIMESTAMP, nullable=True)
    run_parameters = Column(JSON, nullable=True)
    enabled = Column(Boolean, nullable=False, server_default="1")
    is_running = Column(Boolean, nullable=False, server_default="0")
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp(), onupdate=func.current_timestamp())

    # Relationships
    workflow = relationship("AutomationWorkflowORM")


# -------------------- Automation Workflow Logs --------------------
class AutomationWorkflowLogORM(Base):
    __tablename__ = "automation_workflow_logs"

    id = Column(BigIntegerUnsigned, primary_key=True, autoincrement=True)
    workflow_id = Column(BigIntegerUnsigned, ForeignKey("automation_workflows.id"), nullable=False)
    schedule_id = Column(BigIntegerUnsigned, ForeignKey("automation_workflows_schedule.id"), nullable=True)
    run_id = Column(String(64), nullable=False)
    status = Column(SQLAEnum("queued", "running", "success", "failed", "partial_success", "timed_out"), nullable=False, server_default="queued")
    parameters_used = Column(JSON, nullable=True)
    execution_metadata = Column(JSON, nullable=True)
    records_processed = Column(Integer, server_default="0")
    records_failed = Column(Integer, server_default="0")
    error_summary = Column(String(255), nullable=True)
    error_details = Column(Text, nullable=True)
    started_at = Column(TIMESTAMP, nullable=True)
    finished_at = Column(TIMESTAMP, nullable=True)
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp())
    updated_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp(), onupdate=func.current_timestamp())

    # Relationships
    workflow = relationship("AutomationWorkflowORM")
    schedule = relationship("AutomationWorkflowScheduleORM")


# -------------------- Campaign Emails --------------------
class CampaignEmailORM(Base):
    __tablename__ = "campaign_emails"

    id = Column(BigIntegerUnsigned, primary_key=True, autoincrement=True)
    workflow_id = Column(
        BigIntegerUnsigned,
        ForeignKey("automation_workflows.id", ondelete="CASCADE"),
        nullable=False,
    )
    candidate_id = Column(Integer, nullable=False)
    vendor_email = Column(String(150), nullable=False)
    scheduler_id = Column(
        BigIntegerUnsigned,
        ForeignKey("automation_workflows_schedule.id", ondelete="CASCADE"),
        nullable=True,
    )

    # State Tracking
    status = Column(
        SQLAEnum("pending", "processing", "sent", "failed", "bounced",
                 name="campaign_email_status_enum"),
        nullable=False, server_default="pending"
    )
    bounce_type = Column(
        SQLAEnum("none", "soft", "hard", "invalid",
                 name="bounce_type_enum"),
        nullable=False, server_default="none"
    )
    retry_count = Column(Integer, nullable=False, server_default="0")
    last_attempt_at = Column(DateTime, nullable=True)

    run_log_id = Column(
        BigIntegerUnsigned,
        ForeignKey("automation_workflow_logs.id", ondelete="SET NULL"),
        nullable=True,
    )
    credential_id = Column(
        Integer,
        ForeignKey("email_smtp_credentials.id", ondelete="SET NULL"),
        nullable=True,
    )
    message_id = Column(String(255), nullable=True)
    error_message = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime, nullable=False,
        server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    workflow = relationship("AutomationWorkflowORM")
    scheduler = relationship("AutomationWorkflowScheduleORM")
    run_log = relationship("AutomationWorkflowLogORM")
    credential = relationship("EmailSMTPCredentialsORM")

    __table_args__ = (
        UniqueConstraint("scheduler_id", "candidate_id", "vendor_email", name="uniq_scheduler_candidate_email"),
        Index("idx_status", "status", "retry_count"),
        Index("idx_lookup", "workflow_id", "candidate_id", "status"),
        Index("idx_retry", "retry_count", "status"),
        Index("idx_scheduler", "scheduler_id"),
    )


# -------------------- Outreach Contacts --------------------
class OutreachContactORM(Base):
    __tablename__ = "outreach_contacts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    email = Column(String(255), nullable=False)
    # email_lc is generated at DB level, we can map it but exclude from inserts
    email_lc = Column(String(255), FetchedValue())

    source_type = Column(String(50), nullable=False)
    source_id = Column(BigInteger, nullable=True)

    status = Column(String(50), nullable=False, server_default="ACTIVE")

    unsubscribe_flag = Column(Boolean, nullable=False, server_default="0")
    unsubscribe_at = Column(TIMESTAMP, nullable=True)
    unsubscribe_reason = Column(String(255), nullable=True)

    bounce_flag = Column(Boolean, nullable=False, server_default="0")
    bounce_type = Column(
        SQLAEnum("none", "soft", "hard", "invalid",
                 name="outreach_bounce_type_enum"),
        nullable=False, server_default="none"
    )

    bounce_reason = Column(String(255), nullable=True)
    bounce_code = Column(String(100), nullable=True)
    bounced_at = Column(TIMESTAMP, nullable=True)

    complaint_flag = Column(Boolean, nullable=False, server_default="0")
    complained_at = Column(TIMESTAMP, nullable=True)

    created_at = Column(TIMESTAMP, nullable=False, server_default=func.current_timestamp())
    updated_at = Column(TIMESTAMP, nullable=True, onupdate=func.current_timestamp())

    __table_args__ = (
        UniqueConstraint('email_lc', name='uq_outreach_email'),
        Index('idx_outreach_status', 'status'),
        Index('idx_outreach_unsub', 'unsubscribe_flag'),
        Index('idx_outreach_bounce', 'bounce_flag'),
        Index('idx_outreach_complaint', 'complaint_flag'),
    )


class Company(Base):
    __tablename__ = "company"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(255))
    address1 = Column(String(255))
    address2 = Column(String(255))
    city = Column(String(100))
    state = Column(String(50))
    postal_code = Column(String(20))
    country = Column(String(100))
    phone = Column(String(50))
    phone_ext = Column(String(20))
    domain = Column(String(255))
    notes = Column(Text)
    created_datetime = Column(DateTime(6), nullable=False, server_default=func.now())
    created_userid = Column(String(128), nullable=False, server_default='system')
    lastmod_datetime = Column(DateTime(6), server_default=func.now(), onupdate=func.now(), nullable=False)
    lastmod_userid = Column(String(128), nullable=False, server_default='system')

    contacts = relationship("CompanyContact", back_populates="company", cascade="all, delete-orphan")


class CompanyContact(Base):
    __tablename__ = "company_contact"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("company.id"), nullable=False)
    name = Column(String(310))
    job_title = Column(String(255))
    address1 = Column(String(255))
    address2 = Column(String(255))
    city = Column(String(100))
    state = Column(String(50))
    postal_code = Column(String(20))
    country = Column(String(50))
    phone = Column(String(50))
    phone_ext = Column(String(20))
    email = Column(String(255), unique=True)
    notes = Column(Text)
    created_datetime = Column(DateTime(6), nullable=False, server_default=func.now())
    created_userid = Column(String(128), nullable=False, server_default='system')
    lastmod_datetime = Column(DateTime(6), server_default=func.now(), onupdate=func.now(), nullable=False)
    lastmod_userid = Column(String(128), nullable=False, server_default='system')
    linkedin_id = Column(String(255))
    linkedin_internal_id = Column(String(255))

    company = relationship("Company", back_populates="contacts")

    __table_args__ = (
        Index('idx_company_contact_linkedin_id', 'linkedin_id'),
        Index('idx_company_contact_linkedin_internal_id', 'linkedin_internal_id'),
    )


# -------------------- Linkedin Only Contact --------------------
class LinkedinOnlyContact(Base):
    __tablename__ = "linkedin_only_contact"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    name = Column(String(310), nullable=True)
    job_title = Column(String(255), nullable=True)
    city = Column(String(100), nullable=True)
    postal_code = Column(String(20), nullable=True)
    country = Column(String(50), nullable=True)
    phone = Column(String(50), nullable=True)
    linkedin_id = Column(String(255), nullable=True)
    linkedin_internal_id = Column(String(255), nullable=True)
    notes = Column(Text, nullable=True)
    created_datetime = Column(DateTime(6), nullable=False, server_default=func.now())
    created_userid = Column(String(128), nullable=False, server_default='system')
    lastmod_datetime = Column(DateTime(6), nullable=False, server_default=func.now(), onupdate=func.now())
    lastmod_userid = Column(String(128), nullable=False, server_default='system')

    __table_args__ = (
        UniqueConstraint('linkedin_id', 'linkedin_internal_id', name='uq_linkedin_pair'),
        Index('idx_linkedin_id', 'linkedin_id'),
        Index('idx_linkedin_internal_id', 'linkedin_internal_id'),
    )


# -------------------- CoderPad Models --------------------

class CodeSnippetORM(Base):
    __tablename__ = "code_snippet"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    authuser_id = Column(Integer, ForeignKey("authuser.id", ondelete="CASCADE"), nullable=False)
    title = Column(String(255), nullable=False, default="Untitled")
    description = Column(Text, nullable=True)
    language = Column(String(50), nullable=False, default="python")
    code = Column(Text, nullable=False, default="")
    test_cases = Column(JSON, nullable=True)
    execution_timeout = Column(Integer, nullable=False, default=5)
    is_shared = Column(Boolean, nullable=False, default=False)
    shared_with = Column(JSON, nullable=True)  # list of authuser IDs
    created_at = Column(TIMESTAMP, server_default=func.now())
    updated_at = Column(TIMESTAMP, server_default=func.now(), onupdate=func.now())
    last_executed_at = Column(TIMESTAMP, nullable=True)

    authuser = relationship("AuthUserORM", foreign_keys=[authuser_id])
    execution_logs = relationship(
        "CodeExecutionLogORM",
        back_populates="snippet",
        cascade="all, delete-orphan",
    )


class CodeExecutionLogORM(Base):
    __tablename__ = "code_execution_log"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    code_snippet_id = Column(
        Integer,
        ForeignKey("code_snippet.id", ondelete="SET NULL"),
        nullable=True,
    )
    authuser_id = Column(Integer, ForeignKey("authuser.id", ondelete="CASCADE"), nullable=False)
    language = Column(String(50), nullable=False)
    code_executed = Column(Text, nullable=False)
    input_data = Column(Text, nullable=True)
    output = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    execution_time_ms = Column(Integer, nullable=True)
    status = Column(String(20), nullable=False, default="error")
    created_at = Column(TIMESTAMP, server_default=func.now())

    snippet = relationship("CodeSnippetORM", back_populates="execution_logs", foreign_keys=[code_snippet_id])
    authuser = relationship("AuthUserORM", foreign_keys=[authuser_id])


class CoderpadQuestionORM(Base):
    """Coding problems assigned by admins; learners solve in the editor."""

    __tablename__ = "coderpad_question"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    sno = Column(Integer, nullable=False, default=0)
    question = Column(Text, nullable=False)
    title = Column(String(255), nullable=False)
    problem_statement = Column(Text, nullable=False)
    test_case_1 = Column(Text, nullable=True)
    test_case_2 = Column(Text, nullable=True)
    test_case_3 = Column(Text, nullable=True)
    test_case_4 = Column(Text, nullable=True)
    test_case_5 = Column(Text, nullable=True)
    test_case_6 = Column(Text, nullable=True)
    test_case_7 = Column(Text, nullable=True)
    test_case_8 = Column(Text, nullable=True)
    test_case_9 = Column(Text, nullable=True)
    test_case_10 = Column(Text, nullable=True)
    language = Column(String(50), nullable=False, default="python")
    starter_code = Column(Text, nullable=False, default="")
    test_cases = Column(JSON, nullable=True)
    assigned_candidate_ids = Column(JSON, nullable=True)
    execution_timeout = Column(Integer, nullable=False, default=10)
    is_active = Column(Boolean, nullable=False, default=True)
    sort_order = Column(Integer, nullable=False, default=0)
    created_by_user_id = Column(Integer, ForeignKey("authuser.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.now())
    updated_at = Column(TIMESTAMP, server_default=func.now(), onupdate=func.now())

    created_by = relationship("AuthUserORM", foreign_keys=[created_by_user_id])


class CoderpadSecurityEventORM(Base):
    __tablename__ = "coderpad_security_event"
    __table_args__ = {"extend_existing": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    authuser_id = Column(Integer, ForeignKey("authuser.id", ondelete="CASCADE"), nullable=False)
    question_id = Column(Integer, ForeignKey("coderpad_question.id", ondelete="SET NULL"), nullable=True)
    type = Column(String(50), nullable=False)
    message = Column(Text, nullable=False)
    severity = Column(String(20), nullable=False)
    created_at = Column(TIMESTAMP, server_default=func.now())

    authuser = relationship("AuthUserORM")
    question = relationship("CoderpadQuestionORM")

#--------------------------------------extension keys--------------------------------------
class ExtensionKeyORM(Base):
    __tablename__ = "extension_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("authuser.id"), nullable=False)
    uname = Column(String(50), nullable=False)
    api_key = Column(String(64), nullable=False, unique=True)
    device_name = Column(String(100), nullable=True, default=None)
    is_active = Column(Boolean, nullable=True, default=True)
    created_at = Column(TIMESTAMP, server_default=func.now())
    last_used = Column(TIMESTAMP, nullable=True, default=None)
    expires_at = Column(TIMESTAMP, nullable=True, default=None)

    authuser = relationship("AuthUserORM")



# ---------------------------------------------
# JobCLI Sync Models (Phase 2)
# ---------------------------------------------

class FieldAnswerSync(Base):
    __tablename__ = "jobcli_field_answers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ats_type = Column(String(100), nullable=False)
    normalized_label = Column(String(255), nullable=False)
    value = Column(String(500), nullable=False)
    total_success = Column(Integer, nullable=False, default=0)
    total_failure = Column(Integer, nullable=False, default=0)
    confidence = Column(DECIMAL(5, 4), nullable=False, default=0.0)
    version = Column(String(50), nullable=True, server_default='v1.0.0')
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp())

    __table_args__ = (
        UniqueConstraint('ats_type', 'normalized_label', 'value', name='uk_ats_label'),
    )

class LocatorSync(Base):
    __tablename__ = "jobcli_locators"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ats_type = Column(String(100), nullable=False)
    purpose = Column(String(100), nullable=False)
    selector = Column(Text, nullable=False)
    selector_type = Column(String(50), default='css')
    domain_pattern = Column(String(255), nullable=True)
    total_success = Column(Integer, nullable=False, default=0)
    total_failure = Column(Integer, nullable=False, default=0)
    confidence = Column(Float, nullable=False, default=0.0)
    version = Column(String(50), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp())

    __table_args__ = (
        UniqueConstraint('ats_type', 'purpose', 'selector', name='uk_ats_purpose_selector'),
        Index('idx_ats_purpose', 'ats_type', 'purpose'),
    )

class SyncVersion(Base):
    __tablename__ = "jobcli_sync_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    version = Column(String(50), nullable=False, unique=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp())
    notes = Column(Text, nullable=True)



# -------------------- Outreach Emails --------------------
class OutreachEmailORM(Base):
    __tablename__ = "outreach_emails"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    email = Column(String(255), nullable=False, unique=True)
    status = Column(
        SQLAEnum(
            'ACTIVE', 'PAUSED', 'SUPPRESSED', 'UNSUBSCRIBED', 'INVALID', 'BOUNCED', 'COMPLAINED',
            name="outreach_email_status_enum"
        ),
        nullable=False,
        server_default="ACTIVE"
    )
    validation_status = Column(
        SQLAEnum(
            'VALID', 'EMAIL_INVALID', 'DOMAIN_INVALID', 'MAILBOX_INVALID', 'UNKNOWN',
            name="outreach_email_validation_status_enum"
        ),
        nullable=True,
        server_default="VALID"
    )
    bounce_type = Column(
        SQLAEnum(
            'HARD', 'SOFT', 'TRANSIENT', 'BLOCKED', 'POLICY', 'SPAM', 'UNKNOWN',
            name="outreach_email_bounce_type_enum"
        ),
        nullable=True
    )
    failure_type = Column(
        SQLAEnum(
            'EMAIL_INVALID', 'DOMAIN_INVALID', 'MAILBOX_INVALID', 'DNS_FAILURE', 'SMTP_REJECTED',
            'SPAM_BLOCKED', 'RATE_LIMITED', 'TIMEOUT', 'PROVIDER_ERROR', 'TEMPLATE_ERROR',
            'SUPPRESSION_LIST', 'UNKNOWN',
            name="outreach_email_failure_type_enum"
        ),
        nullable=True
    )
    suppression_source = Column(String(50), nullable=True)
    send_attempt_count = Column(Integer, nullable=False, server_default="0")
    provider_name = Column(String(50), nullable=True)
    provider_message_id = Column(String(255), nullable=True)
    last_email_sent_at = Column(DateTime, nullable=True)
    last_attempted_at = Column(DateTime, nullable=True)
    unsubscribed_at = Column(TIMESTAMP, nullable=True)
    bounced_at = Column(TIMESTAMP, nullable=True)
    complained_at = Column(TIMESTAMP, nullable=True)
    failed_at = Column(TIMESTAMP, nullable=True)
    created_at = Column(TIMESTAMP, nullable=False, server_default=func.now())
    updated_at = Column(
        TIMESTAMP, nullable=True,
        onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("email", name="uq_outreach_email"),
        Index("idx_status", "status"),
        Index("idx_status_sent", "status", "last_email_sent_at"),
        Index("idx_status_attempt", "status", "send_attempt_count"),
    )
# -------------------- WboxCLI usage analytics --------------------
class CliUsageEventORM(Base):
    """Telemetry events from the WboxCLI desktop client."""

    __tablename__ = "cli_usage_events"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    user_id = Column(String(255), nullable=False, index=True)
    event_name = Column(String(100), nullable=False, index=True)
    command = Column(String(100), nullable=True)
    result = Column(String(50), nullable=True)
    event_ts = Column(DateTime, nullable=False, index=True)
    duration_ms = Column(Integer, nullable=True)
    jobs_attempted_count = Column(Integer, nullable=True)
    jobs_submitted_count = Column(Integer, nullable=True)
    jobs_failed_count = Column(Integer, nullable=True)
    event_metadata = Column(JSON, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp())

    __table_args__ = (
        Index("idx_cli_usage_user_ts", "user_id", "event_ts"),
    )

class WboxcliApplyAnalyticsORM(Base):
    """One row per user — latest apply run (matches analytics AG Grid columns)."""

    __tablename__ = "wboxcli_apply_analytics"

    user_id = Column(String(255), primary_key=True)
    jobs_attempted = Column(Integer, nullable=False, default=0)
    jobs_submitted = Column(Integer, nullable=False, default=0)
    jobs_failed = Column(Integer, nullable=False, default=0)
    last_activity = Column(DateTime, nullable=False)
    usage_event_id = Column(Integer, nullable=True)
    result = Column(String(50), nullable=True)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp())

    __table_args__ = (Index("idx_wboxcli_apply_analytics_activity", "last_activity"),)

# -------------------- Application Report (ATS CLI) --------------------
class ApplicationReportORM(Base):
    __tablename__ = "application_report"

    id              = Column(Integer, primary_key=True, autoincrement=True, index=True)
    user_id         = Column(Integer, ForeignKey("authuser.id"), index=True, nullable=True)
    candidate_name  = Column(String(150), index=True)
    company_name    = Column(String(200))
    ats_platform    = Column(String(100))
    total_fields    = Column(Integer)
    autofill_fields = Column(Integer)
    llm_fields      = Column(Integer)
    human_fields    = Column(Integer)
    automation_rate = Column(DECIMAL(5, 2))
    submitted_at    = Column(DateTime, server_default=func.now(), index=True)


class AiPrepToolProjectContextORM(Base):
    __tablename__ = "aiprep_tool_project_context"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(255), nullable=False, unique=True, index=True)
    company_name = Column(Text, nullable=True)
    domain = Column(Text, nullable=True)
    product = Column(Text, nullable=True)
    business_problem = Column(Text, nullable=True)
    previous_system = Column(Text, nullable=True)
    key_problems = Column(Text, nullable=True)
    ai_techniques = Column(Text, nullable=True)
    agent_usage = Column(Text, nullable=True)
    impact = Column(Text, nullable=True)
    evaluation_approach = Column(Text, nullable=True)
    challenges_learnings = Column(Text, nullable=True)
    learnings = Column(Text, nullable=True)
    future_roadmap = Column(Text, nullable=True)
    background = Column(Text, nullable=True)
    skills = Column(Text, nullable=True)
    architecture = Column(Text, nullable=True)
    business_value = Column(Text, nullable=True)
    role = Column(Text, nullable=True)


class EvalLoginORM(Base):
    __tablename__ = "eval_logins"

    id = Column(Integer, primary_key=True, autoincrement=True)
    marketing_id = Column(Integer, nullable=False, unique=True, index=True)
    login_password = Column(String(255), nullable=False)
