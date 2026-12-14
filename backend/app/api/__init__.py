"""API routes for Job Readiness Journey (F3)."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from backend.app.core import get_db
from backend.ai.admin import admin_identity
from backend.app.schemas import (
    JourneyState,
    JourneySummary,
    JourneyCreate,
    PsychometricRequest,
    PsychometricResponse,
    JdGateRequest,
    JdGateResponse,
    InterviewGateRequest,
    InterviewGateResponse,
    ReadinessSnapshot,
    LearningPlan,
    LearningCompleteRequest,
    ConfigThresholds,
    JobMatch,
    JobDelivery,
    EventLogEntry,
    MentorFlag,
    CandidateCreate,
    CandidateRead,
    CandidateUpdate,
    RoleCreate,
    RoleRead,
    RoleUpdate,
    RoleSkillCreate,
    RoleSkillRead,
    SkillCreate,
    SkillRead,
    SkillUpdate,
    InstitutionCreate,
    InstitutionRead,
    BatchCreate,
    BatchRead,
    FunnelMetrics,
    ScoreTrend,
    SkillGap,
    ReadinessCohort,
    LearningEffectiveness,
    JobEngagement,
)
from backend.app.services import get_journey_service, JourneyService


router = APIRouter(
    prefix="/api/v1", tags=["journey"], dependencies=[Depends(admin_identity)]
)


# --- Journey CRUD ---


@router.post(
    "/journeys", response_model=JourneySummary, status_code=status.HTTP_201_CREATED
)
def create_journey(
    data: JourneyCreate, svc: JourneyService = Depends(get_journey_service)
):
    """Create a new journey for a candidate."""
    try:
        return svc.create_journey(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/journeys/{journey_id}", response_model=JourneySummary)
def get_journey(journey_id: UUID, svc: JourneyService = Depends(get_journey_service)):
    """Get journey summary with latest readiness."""
    try:
        return svc.get_journey_summary(journey_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/journeys", response_model=list[JourneySummary])
def list_journeys(
    candidate_id: Optional[UUID] = None,
    state: Optional[JourneyState] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    svc: JourneyService = Depends(get_journey_service),
):
    """List journeys with optional filters."""
    return svc.list_journeys(
        candidate_id=candidate_id, state=state, limit=limit, offset=offset
    )


# --- Psychometric ---


@router.post(
    "/journeys/{journey_id}/psychometric",
    response_model=PsychometricResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_psychometric(
    journey_id: UUID,
    data: PsychometricRequest,
    svc: JourneyService = Depends(get_journey_service),
):
    """Submit psychometric assessment and transition to PSYCHOMETRIC_DONE."""
    try:
        return svc.submit_psychometric(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/journeys/{journey_id}/psychometric", response_model=Optional[PsychometricResponse]
)
def get_psychometric(
    journey_id: UUID, svc: JourneyService = Depends(get_journey_service)
):
    """Get latest psychometric assessment for journey."""
    try:
        return svc.get_psychometric(journey_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- Role Selection ---


@router.post("/journeys/{journey_id}/role/{role_id}", response_model=JourneySummary)
def select_role(
    journey_id: UUID, role_id: UUID, svc: JourneyService = Depends(get_journey_service)
):
    """Select target role and transition to ROLE_SELECTED."""
    try:
        return svc.select_role(journey_id, role_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- JD Gate ---


@router.post("/journeys/{journey_id}/jd-gate", response_model=JdGateResponse)
def submit_jd_gate(
    journey_id: UUID,
    data: JdGateRequest,
    svc: JourneyService = Depends(get_journey_service),
):
    """Submit JD assessment scores and get gate decision."""
    try:
        return svc.submit_jd_gate(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Interview Gate ---


@router.post(
    "/journeys/{journey_id}/interview-gate", response_model=InterviewGateResponse
)
def submit_interview_gate(
    journey_id: UUID,
    data: InterviewGateRequest,
    svc: JourneyService = Depends(get_journey_service),
):
    """Submit interview scores and get gate decision."""
    try:
        return svc.submit_interview_gate(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Learning ---


@router.get(
    "/journeys/{journey_id}/learning-plan", response_model=Optional[LearningPlan]
)
def get_learning_plan(
    journey_id: UUID,
    track: Optional[str] = Query(None, pattern="^[AB]$"),
    svc: JourneyService = Depends(get_journey_service),
):
    """Get active learning plan for journey."""
    try:
        return svc.get_learning_plan(journey_id, track)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/journeys/{journey_id}/learning-complete", response_model=JourneySummary)
def complete_learning(
    journey_id: UUID,
    data: LearningCompleteRequest,
    svc: JourneyService = Depends(get_journey_service),
):
    """Mark learning plan as completed and transition state."""
    try:
        return svc.complete_learning(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Readiness ---


@router.post("/journeys/{journey_id}/readiness", response_model=ReadinessSnapshot)
def compute_readiness(
    journey_id: UUID, svc: JourneyService = Depends(get_journey_service)
):
    """Compute and store readiness snapshot."""
    try:
        return svc.compute_readiness(journey_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/journeys/{journey_id}/readiness-history", response_model=list[ReadinessSnapshot]
)
def get_readiness_history(
    journey_id: UUID,
    limit: int = Query(10, ge=1, le=100),
    svc: JourneyService = Depends(get_journey_service),
):
    """Get readiness snapshot history."""
    try:
        return svc.get_readiness_history(journey_id, limit)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- Job Matching ---


@router.get("/journeys/{journey_id}/job-matches", response_model=list[JobMatch])
def match_jobs(
    journey_id: UUID,
    limit: int = Query(10, ge=1, le=50),
    svc: JourneyService = Depends(get_journey_service),
):
    """Match jobs for a journey in JOB_MATCHING state."""
    try:
        return svc.match_jobs(journey_id, limit)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/journeys/{journey_id}/job-deliveries", response_model=list[JobDelivery])
def deliver_jobs(
    journey_id: UUID,
    matches: list[JobMatch],
    channels: list[str],
    svc: JourneyService = Depends(get_journey_service),
):
    """Deliver job matches via specified channels."""
    try:
        return svc.deliver_jobs(journey_id, matches, channels)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Event Log ---


@router.get("/journeys/{journey_id}/events", response_model=list[EventLogEntry])
def get_event_log(
    journey_id: UUID,
    limit: int = Query(50, ge=1, le=200),
    svc: JourneyService = Depends(get_journey_service),
):
    """Get event log for journey."""
    try:
        return svc.get_event_log(journey_id, limit)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- Mentor Flags ---


@router.post(
    "/journeys/{journey_id}/mentor-flag",
    response_model=MentorFlag,
    status_code=status.HTTP_201_CREATED,
)
def raise_mentor_flag(
    journey_id: UUID,
    reason: str,
    owner: Optional[str] = None,
    svc: JourneyService = Depends(get_journey_service),
):
    """Raise a mentor flag for the journey."""
    try:
        return svc.raise_mentor_flag(journey_id, reason, owner)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/mentor-flags/{flag_id}/resolve", response_model=MentorFlag)
def resolve_mentor_flag(
    flag_id: UUID, owner: str, svc: JourneyService = Depends(get_journey_service)
):
    """Resolve a mentor flag."""
    try:
        return svc.resolve_mentor_flag(flag_id, owner)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Configuration ---


@router.get("/config/thresholds", response_model=ConfigThresholds)
def get_thresholds(role_id: Optional[UUID] = None, db: Session = Depends(get_db)):
    """Get current configuration thresholds."""
    from backend.app.rules import RulesConfig
    from backend.journey.admin import thresholds

    cfg = RulesConfig(**thresholds(role_id, db))
    return ConfigThresholds(
        role_id=role_id,
        jd_pass=float(cfg.jd_pass),
        int_pass=float(cfg.int_pass),
        a_min=int(cfg.a_min),
        a_max=int(cfg.a_max),
        b_min=int(cfg.b_min),
        b_max=int(cfg.b_max),
        a_factor=float(cfg.a_factor),
        b_factor=float(cfg.b_factor),
        cooloff_days=int(cfg.cooloff_days),
        max_cycles=int(cfg.max_cycles),
        weekly_hours=int(cfg.weekly_hours),
    )


# --- Candidates CRUD ---


@router.post(
    "/candidates", response_model=CandidateRead, status_code=status.HTTP_201_CREATED
)
def create_candidate(data: CandidateCreate, db: Session = Depends(get_db)):
    """Create a new candidate."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.create_candidate(data)


@router.get("/candidates/{candidate_id}", response_model=CandidateRead)
def get_candidate(candidate_id: UUID, db: Session = Depends(get_db)):
    """Get candidate by ID."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_candidate(candidate_id)


@router.get("/candidates", response_model=list[CandidateRead])
def list_candidates(
    batch_id: Optional[UUID] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List candidates with optional batch filter."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.list_candidates(batch_id=batch_id, limit=limit, offset=offset)


@router.patch("/candidates/{candidate_id}", response_model=CandidateRead)
def update_candidate(
    candidate_id: UUID, data: CandidateUpdate, db: Session = Depends(get_db)
):
    """Update candidate details."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.update_candidate(candidate_id, data)


@router.delete("/candidates/{candidate_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_candidate(candidate_id: UUID, db: Session = Depends(get_db)):
    """Delete a candidate."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    svc.delete_candidate(candidate_id)


# --- Roles CRUD ---


@router.post("/roles", response_model=RoleRead, status_code=status.HTTP_201_CREATED)
def create_role(data: RoleCreate, db: Session = Depends(get_db)):
    """Create a new role."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.create_role(data)


@router.get("/roles/{role_id}", response_model=RoleRead)
def get_role(role_id: UUID, db: Session = Depends(get_db)):
    """Get role by ID."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_role(role_id)


@router.get("/roles", response_model=list[RoleRead])
def list_roles(
    active_only: bool = True,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List roles."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.list_roles(active_only=active_only, limit=limit, offset=offset)


@router.patch("/roles/{role_id}", response_model=RoleRead)
def update_role(role_id: UUID, data: RoleUpdate, db: Session = Depends(get_db)):
    """Update role details."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.update_role(role_id, data)


# --- Skills CRUD ---


@router.post("/skills", response_model=SkillRead, status_code=status.HTTP_201_CREATED)
def create_skill(data: SkillCreate, db: Session = Depends(get_db)):
    """Create a new skill."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.create_skill(data)


@router.get("/skills/{skill_id}", response_model=SkillRead)
def get_skill(skill_id: UUID, db: Session = Depends(get_db)):
    """Get skill by ID."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_skill(skill_id)


@router.get("/skills", response_model=list[SkillRead])
def list_skills(
    category: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List skills with optional category filter."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.list_skills(category=category, limit=limit, offset=offset)


@router.patch("/skills/{skill_id}", response_model=SkillRead)
def update_skill(skill_id: UUID, data: SkillUpdate, db: Session = Depends(get_db)):
    """Update skill details."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.update_skill(skill_id, data)


# --- Institutions CRUD ---


@router.post(
    "/institutions", response_model=InstitutionRead, status_code=status.HTTP_201_CREATED
)
def create_institution(data: InstitutionCreate, db: Session = Depends(get_db)):
    """Create a new institution."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.create_institution(data)


@router.get("/institutions/{institution_id}", response_model=InstitutionRead)
def get_institution(institution_id: UUID, db: Session = Depends(get_db)):
    """Get institution by ID."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_institution(institution_id)


@router.get("/institutions", response_model=list[InstitutionRead])
def list_institutions(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List institutions."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.list_institutions(limit=limit, offset=offset)


# --- Batches CRUD ---


@router.post("/batches", response_model=BatchRead, status_code=status.HTTP_201_CREATED)
def create_batch(data: BatchCreate, db: Session = Depends(get_db)):
    """Create a new batch."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.create_batch(data)


@router.get("/batches/{batch_id}", response_model=BatchRead)
def get_batch(batch_id: UUID, db: Session = Depends(get_db)):
    """Get batch by ID."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_batch(batch_id)


@router.get("/batches", response_model=list[BatchRead])
def list_batches(
    institution_id: Optional[UUID] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List batches with optional institution filter."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.list_batches(institution_id=institution_id, limit=limit, offset=offset)


# --- Role Skills CRUD ---


@router.post(
    "/roles/{role_id}/skills",
    response_model=RoleSkillRead,
    status_code=status.HTTP_201_CREATED,
)
def add_role_skill(role_id: UUID, data: RoleSkillCreate, db: Session = Depends(get_db)):
    """Add a skill to a role."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.add_role_skill(role_id, data)


@router.get("/roles/{role_id}/skills", response_model=list[RoleSkillRead])
def list_role_skills(role_id: UUID, db: Session = Depends(get_db)):
    """List skills for a role."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.list_role_skills(role_id)


# --- Analytics Endpoints ---


@router.get("/analytics/funnel", response_model=list[FunnelMetrics])
def get_funnel_metrics(
    institution_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    role_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
):
    """Get funnel analytics."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_funnel_metrics(institution_id, batch_id, role_id)


@router.get("/analytics/skill-gaps", response_model=list[SkillGap])
def get_skill_gaps(
    institution_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    role_id: Optional[UUID] = None,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Get top skill gaps."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_skill_gaps(institution_id, batch_id, role_id, limit)


@router.get("/analytics/readiness", response_model=list[ReadinessCohort])
def get_readiness_cohorts(
    institution_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    role_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
):
    """Get readiness cohort distribution."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_readiness_cohorts(institution_id, batch_id, role_id)


@router.get(
    "/analytics/learning-effectiveness", response_model=list[LearningEffectiveness]
)
def get_learning_effectiveness(
    institution_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    role_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
):
    """Get learning effectiveness metrics."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_learning_effectiveness(institution_id, batch_id, role_id)


@router.get("/analytics/job-engagement", response_model=list[JobEngagement])
def get_job_engagement(
    institution_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    role_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
):
    """Get job engagement metrics."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_job_engagement(institution_id, batch_id, role_id)


@router.get("/analytics/score-trends", response_model=list[ScoreTrend])
def get_score_trends(
    institution_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    role_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
):
    """Get score trend analytics."""
    from backend.app.services import JourneyService

    svc = JourneyService(db)
    return svc.get_score_trends(institution_id, batch_id, role_id)
