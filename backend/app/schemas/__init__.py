"""API schemas for Job Readiness Journey (F3)."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class JourneyState(str, Enum):
    REGISTERED = "REGISTERED"
    PSYCHOMETRIC_DONE = "PSYCHOMETRIC_DONE"
    ROLE_SELECTED = "ROLE_SELECTED"
    JD_ASSESSMENT = "JD_ASSESSMENT"
    LEARNING_A = "LEARNING_A"
    INTERVIEW_READY = "INTERVIEW_READY"
    AI_INTERVIEW = "AI_INTERVIEW"
    LEARNING_B = "LEARNING_B"
    ROLE_FIT = "ROLE_FIT"
    JOB_MATCHING = "JOB_MATCHING"
    MENTOR_FLAG = "MENTOR_FLAG"


class GateDecision(str, Enum):
    INTERVIEW = "INTERVIEW"
    LEARNING_A = "LEARNING_A"
    ROLE_FIT = "ROLE_FIT"
    LEARNING_B = "LEARNING_B"


class ReadinessBand(str, Enum):
    JOB_READY = "Job Ready"
    ALMOST_READY = "Almost Ready"
    DEVELOPING = "Developing"
    FOUNDATION = "Foundation"


class PsychometricRequest(BaseModel):
    traits: dict[str, float] = Field(..., description="Trait scores 0-100")
    aptitude: dict[str, float] = Field(..., description="Aptitude scores 0-100")
    interests: dict[str, float] = Field(..., description="Interest scores 0-100")
    education: str
    branch: Optional[str] = None


class RoleRecommendation(BaseModel):
    role_id: UUID
    role_name: str
    fit_pct: float = Field(ge=0, le=100)
    why: str
    strengths: list[str]
    watchouts: list[str]


class PsychometricResponse(BaseModel):
    psychometric_id: UUID
    fit_score: float = Field(ge=0, le=100)
    recommendations: list[RoleRecommendation]


class JdGateRequest(BaseModel):
    a1_score: float = Field(ge=0, le=100)
    a2_score: float = Field(ge=0, le=100)


class JdGateResponse(BaseModel):
    avg_score: float = Field(ge=0, le=100)
    decision: GateDecision
    learning_hours: Optional[int] = None
    threshold_used: float


class InterviewGateRequest(BaseModel):
    i1_score: float = Field(ge=0, le=100)
    i2_score: float = Field(ge=0, le=100)


class InterviewGateResponse(BaseModel):
    avg_score: float = Field(ge=0, le=100)
    decision: GateDecision
    learning_hours: Optional[int] = None
    threshold_used: float


class ReadinessSnapshot(BaseModel):
    id: UUID
    journey_id: UUID
    ri: float = Field(ge=0, le=100)
    band: ReadinessBand
    gap_points: float = Field(ge=0)
    gap_hours: Optional[float] = None
    eta_days: Optional[int] = None
    narrative: str
    provisional: bool
    created_at: datetime


class JourneySummary(BaseModel):
    id: UUID
    candidate_id: UUID
    target_role_id: Optional[UUID] = None
    target_role_name: Optional[str] = None
    state: JourneyState
    current_cycle: int
    ri_latest: Optional[float] = None
    band_latest: Optional[ReadinessBand] = None
    created_at: datetime
    updated_at: datetime


class JourneyCreate(BaseModel):
    candidate_id: UUID
    target_role_id: Optional[UUID] = None


class JourneyStateTransition(BaseModel):
    from_state: JourneyState
    to_state: JourneyState
    reason: str
    actor: str
    payload: dict[str, Any] = {}


class LearningPlanItem(BaseModel):
    id: Optional[UUID] = None
    module_id: UUID
    title: str
    skill_name: str
    hours: Decimal
    week_no: int = 1
    seq: int
    reason: str
    progress_pct: float = 0
    content_url: Optional[str] = None
    lms: bool = False  # LMS V1 module: opened via launch, progress synced from LMS V1


class LearningPlan(BaseModel):
    plan_id: UUID
    journey_id: UUID
    track: Literal["A", "B"]
    target_hours: float
    status: str
    due_date: Optional[datetime | date] = None
    items: list[LearningPlanItem]
    total_hours: float
    expected_gain_points: float
    lms: bool = False


class LearningCompleteRequest(BaseModel):
    plan_id: UUID
    quiz_passed: bool = True


class ConfigThresholds(BaseModel):
    role_id: Optional[UUID] = None
    jd_pass: float = Field(default=90, ge=0, le=100)
    int_pass: float = Field(default=85, ge=0, le=100)
    a_min: int = Field(default=30, ge=0)
    a_max: int = Field(default=60, ge=0)
    b_min: int = Field(default=60, ge=0)
    b_max: int = Field(default=80, ge=0)
    a_factor: float = Field(default=1.0, gt=0)
    b_factor: float = Field(default=0.8, gt=0)
    cooloff_days: int = Field(default=7, ge=0)
    max_cycles: int = Field(default=3, ge=1)
    weekly_hours: int = Field(default=10, ge=1)

    model_config = ConfigDict(from_attributes=True)


class JobMatch(BaseModel):
    job_id: UUID
    title: str
    company: str
    location: str
    match_score: float = Field(ge=0, le=100)
    reason: str
    gaps: list[str]
    url: str


class JobDelivery(BaseModel):
    delivery_id: UUID
    match_id: UUID
    channel: str
    sent_at: Optional[datetime] = None
    opened_at: Optional[datetime] = None
    clicked_at: Optional[datetime] = None
    applied: bool = False


class EventLogEntry(BaseModel):
    id: UUID
    journey_id: UUID
    event_type: str
    actor: str
    payload: dict[str, Any]
    created_at: datetime


class MentorFlag(BaseModel):
    id: UUID
    journey_id: UUID
    reason: str
    raised_at: datetime
    resolved_at: Optional[datetime] = None
    owner: Optional[str] = None


# --- Institution ---


class InstitutionBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)


class InstitutionCreate(InstitutionBase):
    pass


class InstitutionRead(InstitutionBase):
    id: UUID
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


# --- Batch ---


class BatchBase(BaseModel):
    institution_id: UUID
    name: str = Field(..., min_length=1, max_length=255)
    branch: Optional[str] = None
    graduation_year: Optional[int] = None


class BatchCreate(BatchBase):
    pass


class BatchRead(BatchBase):
    id: UUID
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


# --- Candidate ---


class CandidateBase(BaseModel):
    batch_id: UUID
    name: str = Field(..., min_length=1, max_length=255)
    email: str = Field(..., pattern=r"^[^@]+@[^@]+\.[^@]+$")
    phone: Optional[str] = None
    education: Optional[str] = None
    location: Optional[str] = None


class CandidateCreate(CandidateBase):
    pass


class CandidateUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    email: Optional[str] = Field(None, pattern=r"^[^@]+@[^@]+\.[^@]+$")
    phone: Optional[str] = None
    education: Optional[str] = None
    location: Optional[str] = None
    consent_at: Optional[datetime] = None


class CandidateRead(CandidateBase):
    id: UUID
    consent_at: Optional[datetime] = None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


# --- Role ---


class RoleBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    family: Optional[str] = None
    active: bool = True


class RoleCreate(RoleBase):
    pass


class RoleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    family: Optional[str] = None
    active: Optional[bool] = None


class RoleRead(RoleBase):
    id: UUID
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


# --- Skill ---


class SkillBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    category: Optional[str] = None


class SkillCreate(SkillBase):
    pass


class SkillUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    category: Optional[str] = None


class SkillRead(SkillBase):
    id: UUID
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


# --- RoleSkill ---


class RoleSkillCreate(BaseModel):
    role_id: UUID
    skill_id: UUID
    weight: float = Field(default=1.0, gt=0)


class RoleSkillRead(BaseModel):
    role_id: UUID
    skill_id: UUID
    weight: float
    model_config = ConfigDict(from_attributes=True)


# --- Analytics ---


class FunnelMetrics(BaseModel):
    stage: str
    count: int
    conversion_pct: Optional[float] = None
    avg_days_in_stage: Optional[float] = None


class ScoreTrend(BaseModel):
    journey_id: UUID
    candidate_name: str
    assessment_type: str
    cycle_no: int
    score: float
    taken_at: datetime


class SkillGap(BaseModel):
    skill_name: str
    category: Optional[str]
    required_weight: float
    avg_score: float
    gap_pct: float
    cohort_size: int


class ReadinessCohort(BaseModel):
    band: str
    count: int
    avg_ri: float
    pct_of_total: float


class LearningEffectiveness(BaseModel):
    module_id: UUID
    module_title: str
    skill_name: str
    track: str
    completions: int
    avg_progress_pct: float
    avg_score_improvement: Optional[float] = None


class JobEngagement(BaseModel):
    journey_id: UUID
    candidate_name: str
    job_title: str
    company: str
    match_score: float
    channel: str
    sent_at: Optional[datetime]
    opened_at: Optional[datetime]
    clicked_at: Optional[datetime]
    applied: bool
