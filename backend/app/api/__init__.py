"""API routes for Job Readiness Journey (F3)."""

from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from backend.app.core import get_db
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
    RoleRecommendation,
)
from backend.app.services import get_journey_service, JourneyService


router = APIRouter(prefix="/api/v1", tags=["journey"])


# --- Journey CRUD ---

@router.post("/journeys", response_model=JourneySummary, status_code=status.HTTP_201_CREATED)
def create_journey(data: JourneyCreate, svc: JourneyService = Depends(get_journey_service)):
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
    return svc.list_journeys(candidate_id=candidate_id, state=state, limit=limit, offset=offset)


# --- Psychometric ---

@router.post("/journeys/{journey_id}/psychometric", response_model=PsychometricResponse, status_code=status.HTTP_201_CREATED)
def submit_psychometric(
    journey_id: UUID, data: PsychometricRequest, svc: JourneyService = Depends(get_journey_service)
):
    """Submit psychometric assessment and transition to PSYCHOMETRIC_DONE."""
    try:
        return svc.submit_psychometric(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/journeys/{journey_id}/psychometric", response_model=Optional[PsychometricResponse])
def get_psychometric(journey_id: UUID, svc: JourneyService = Depends(get_journey_service)):
    """Get latest psychometric assessment for journey."""
    try:
        return svc.get_psychometric(journey_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- Role Selection ---

@router.post("/journeys/{journey_id}/role/{role_id}", response_model=JourneySummary)
def select_role(journey_id: UUID, role_id: UUID, svc: JourneyService = Depends(get_journey_service)):
    """Select target role and transition to ROLE_SELECTED."""
    try:
        return svc.select_role(journey_id, role_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- JD Gate ---

@router.post("/journeys/{journey_id}/jd-gate", response_model=JdGateResponse)
def submit_jd_gate(journey_id: UUID, data: JdGateRequest, svc: JourneyService = Depends(get_journey_service)):
    """Submit JD assessment scores and get gate decision."""
    try:
        return svc.submit_jd_gate(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Interview Gate ---

@router.post("/journeys/{journey_id}/interview-gate", response_model=InterviewGateResponse)
def submit_interview_gate(
    journey_id: UUID, data: InterviewGateRequest, svc: JourneyService = Depends(get_journey_service)
):
    """Submit interview scores and get gate decision."""
    try:
        return svc.submit_interview_gate(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Learning ---

@router.get("/journeys/{journey_id}/learning-plan", response_model=Optional[LearningPlan])
def get_learning_plan(
    journey_id: UUID, track: Optional[str] = Query(None, pattern="^[AB]$"), svc: JourneyService = Depends(get_journey_service)
):
    """Get active learning plan for journey."""
    try:
        return svc.get_learning_plan(journey_id, track)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/journeys/{journey_id}/learning-complete", response_model=JourneySummary)
def complete_learning(journey_id: UUID, data: LearningCompleteRequest, svc: JourneyService = Depends(get_journey_service)):
    """Mark learning plan as completed and transition state."""
    try:
        return svc.complete_learning(journey_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Readiness ---

@router.post("/journeys/{journey_id}/readiness", response_model=ReadinessSnapshot)
def compute_readiness(journey_id: UUID, svc: JourneyService = Depends(get_journey_service)):
    """Compute and store readiness snapshot."""
    try:
        return svc.compute_readiness(journey_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/journeys/{journey_id}/readiness-history", response_model=list[ReadinessSnapshot])
def get_readiness_history(
    journey_id: UUID, limit: int = Query(10, ge=1, le=100), svc: JourneyService = Depends(get_journey_service)
):
    """Get readiness snapshot history."""
    try:
        return svc.get_readiness_history(journey_id, limit)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- Job Matching ---

@router.get("/journeys/{journey_id}/job-matches", response_model=list[JobMatch])
def match_jobs(
    journey_id: UUID, limit: int = Query(10, ge=1, le=50), svc: JourneyService = Depends(get_journey_service)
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
    journey_id: UUID, limit: int = Query(50, ge=1, le=200), svc: JourneyService = Depends(get_journey_service)
):
    """Get event log for journey."""
    try:
        return svc.get_event_log(journey_id, limit)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# --- Mentor Flags ---

@router.post("/journeys/{journey_id}/mentor-flag", response_model=MentorFlag, status_code=status.HTTP_201_CREATED)
def raise_mentor_flag(
    journey_id: UUID, reason: str, owner: Optional[str] = None, svc: JourneyService = Depends(get_journey_service)
):
    """Raise a mentor flag for the journey."""
    try:
        return svc.raise_mentor_flag(journey_id, reason, owner)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/mentor-flags/{flag_id}/resolve", response_model=MentorFlag)
def resolve_mentor_flag(flag_id: UUID, owner: str, svc: JourneyService = Depends(get_journey_service)):
    """Resolve a mentor flag."""
    try:
        return svc.resolve_mentor_flag(flag_id, owner)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --- Configuration ---

@router.get("/config/thresholds", response_model=ConfigThresholds)
def get_thresholds():
    """Get current configuration thresholds."""
    from backend.app.rules import RulesConfig
    cfg = RulesConfig()
    return ConfigThresholds(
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
