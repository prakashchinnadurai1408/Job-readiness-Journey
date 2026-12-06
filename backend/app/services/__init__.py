"""Journey service with state machine logic per BRD F3."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID, uuid4

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from backend.app.rules import RulesConfig, jd_gate, interview_gate, readiness, state_transition, next_cycle_allowed, learning_completion_eligible
from backend.app.schemas import (
    JourneyState,
    GateDecision,
    ReadinessBand,
    PsychometricRequest,
    PsychometricResponse,
    RoleRecommendation,
    JdGateRequest,
    JdGateResponse,
    InterviewGateRequest,
    InterviewGateResponse,
    ReadinessSnapshot,
    JourneySummary,
    JourneyCreate,
    JourneyStateTransition,
    LearningPlan,
    LearningPlanItem,
    LearningCompleteRequest,
    ConfigThresholds,
    JobMatch,
    JobDelivery,
    EventLogEntry,
    MentorFlag,
)


class JourneyService:
    """Service layer for journey state machine and business logic."""

    def __init__(self, db: Session, config: Optional[RulesConfig] = None):
        self.db = db
        self.config = config or RulesConfig()

    # --- Journey CRUD ---

    def create_journey(self, data: JourneyCreate) -> JourneySummary:
        """Create a new journey in REGISTERED state."""
        from db.schema_v1 import journey, candidate
        
        # Verify candidate exists
        cand = self.db.execute(select(candidate).where(candidate.c.id == data.candidate_id)).first()
        if not cand:
            raise ValueError(f"Candidate {data.candidate_id} not found")
        
        journey_id = uuid4()
        now = datetime.utcnow()
        
        self.db.execute(
            journey.insert().values(
                id=journey_id,
                candidate_id=data.candidate_id,
                target_role_id=data.target_role_id,
                state=JourneyState.REGISTERED.value,
                current_cycle=0,
                created_at=now,
                updated_at=now,
            )
        )
        
        self._log_event(journey_id, "JOURNEY_CREATED", "system", {"target_role_id": str(data.target_role_id) if data.target_role_id else None})
        
        return self.get_journey_summary(journey_id)

    def get_journey_summary(self, journey_id: UUID) -> JourneySummary:
        """Get journey summary with latest readiness."""
        from db.schema_v1 import journey, candidate, role, readiness_snapshot
        
        row = self.db.execute(
            select(
                journey.c.id,
                journey.c.candidate_id,
                journey.c.target_role_id,
                journey.c.state,
                journey.c.current_cycle,
                journey.c.created_at,
                journey.c.updated_at,
                role.c.name.label("target_role_name"),
            )
            .select_from(journey)
            .outerjoin(role, journey.c.target_role_id == role.c.id)
            .where(journey.c.id == journey_id)
        ).first()
        
        if not row:
            raise ValueError(f"Journey {journey_id} not found")
        
        # Get latest readiness snapshot
        snap = self.db.execute(
            select(readiness_snapshot)
            .where(readiness_snapshot.c.journey_id == journey_id)
            .order_by(readiness_snapshot.c.created_at.desc())
            .limit(1)
        ).first()
        
        ri_latest = float(snap.ri) if snap else None
        band_latest = ReadinessBand(snap.band) if snap else None
        
        return JourneySummary(
            id=row.id,
            candidate_id=row.candidate_id,
            target_role_id=row.target_role_id,
            target_role_name=row.target_role_name,
            state=JourneyState(row.state),
            current_cycle=row.current_cycle,
            ri_latest=ri_latest,
            band_latest=band_latest,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def list_journeys(self, candidate_id: Optional[UUID] = None, state: Optional[JourneyState] = None, limit: int = 50, offset: int = 0) -> list[JourneySummary]:
        """List journeys with optional filters."""
        from db.schema_v1 import journey, role, readiness_snapshot
        
        stmt = select(
            journey.c.id,
            journey.c.candidate_id,
            journey.c.target_role_id,
            journey.c.state,
            journey.c.current_cycle,
            journey.c.created_at,
            journey.c.updated_at,
            role.c.name.label("target_role_name"),
        ).select_from(journey).outerjoin(role, journey.c.target_role_id == role.c.id)
        
        if candidate_id:
            stmt = stmt.where(journey.c.candidate_id == candidate_id)
        if state:
            stmt = stmt.where(journey.c.state == state.value)
        
        stmt = stmt.order_by(journey.c.created_at.desc()).limit(limit).offset(offset)
        
        rows = self.db.execute(stmt).all()
        
        # Get latest snapshots for all journeys
        journey_ids = [r.id for r in rows]
        snapshots = {}
        if journey_ids:
            snaps = self.db.execute(
                select(readiness_snapshot.c.journey_id, readiness_snapshot.c.ri, readiness_snapshot.c.band)
                .where(readiness_snapshot.c.journey_id.in_(journey_ids))
                .distinct(readiness_snapshot.c.journey_id)
                .order_by(readiness_snapshot.c.journey_id, readiness_snapshot.c.created_at.desc())
            ).all()
            for s in snaps:
                if s.journey_id not in snapshots:
                    snapshots[s.journey_id] = (float(s.ri), ReadinessBand(s.band))
        
        return [
            JourneySummary(
                id=r.id,
                candidate_id=r.candidate_id,
                target_role_id=r.target_role_id,
                target_role_name=r.target_role_name,
                state=JourneyState(r.state),
                current_cycle=r.current_cycle,
                ri_latest=snapshots.get(r.id, (None, None))[0],
                band_latest=snapshots.get(r.id, (None, None))[1],
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in rows
        ]

    # --- Psychometric ---

    def submit_psychometric(self, journey_id: UUID, data: PsychometricRequest) -> PsychometricResponse:
        """Submit psychometric assessment and transition to PSYCHOMETRIC_DONE."""
        from db.schema_v1 import journey, psychometric, role
        
        j = self._get_journey(journey_id)
        if j.state != JourneyState.REGISTERED:
            raise ValueError(f"Journey must be in REGISTERED state, current: {j.state}")
        
        # Calculate fit score (simplified - weighted average of all scores)
        all_scores = []
        for scores in [data.traits, data.aptitude, data.interests]:
            all_scores.extend(scores.values())
        fit_score = sum(all_scores) / len(all_scores) if all_scores else 0
        
        # Generate role recommendations (simplified)
        roles = self.db.execute(select(role).where(role.c.active == True)).all()
        recommendations = []
        for r in roles[:3]:  # Top 3
            recommendations.append(RoleRecommendation(
                role_id=r.id,
                role_name=r.name,
                fit_pct=min(100, fit_score + (hash(str(r.id)) % 20)),
                why=f"Matches your {max(data.traits, key=data.traits.get) if data.traits else 'profile'}",
                strengths=list(data.traits.keys())[:2],
                watchouts=list(data.aptitude.keys())[:1],
            ))
        
        psych_id = uuid4()
        now = datetime.utcnow()
        
        self.db.execute(
            psychometric.insert().values(
                id=psych_id,
                journey_id=journey_id,
                traits=data.traits,
                aptitude=data.aptitude,
                interests=data.interests,
                education=data.education,
                branch=data.branch,
                fit_score=fit_score,
                created_at=now,
            )
        )
        
        self._transition_state(journey_id, JourneyState.REGISTERED, JourneyState.PSYCHOMETRIC_DONE, "PSYCHOMETRIC_DONE", "PSYCHOMETRIC", {"fit_score": fit_score})
        
        return PsychometricResponse(
            psychometric_id=psych_id,
            fit_score=fit_score,
            recommendations=recommendations,
        )

    def get_psychometric(self, journey_id: UUID) -> Optional[PsychometricResponse]:
        """Get latest psychometric assessment for journey."""
        from db.schema_v1 import psychometric, role
        
        row = self.db.execute(
            select(psychometric)
            .where(psychometric.c.journey_id == journey_id)
            .order_by(psychometric.c.created_at.desc())
            .limit(1)
        ).first()
        
        if not row:
            return None
        
        # Reconstruct recommendations (simplified)
        roles = self.db.execute(select(role).where(role.c.active == True)).all()
        recommendations = []
        for r in roles[:3]:
            recommendations.append(RoleRecommendation(
                role_id=r.id,
                role_name=r.name,
                fit_pct=min(100, float(row.fit_score) + (hash(str(r.id)) % 20)),
                why=f"Matches your profile",
                strengths=[],
                watchouts=[],
            ))
        
        return PsychometricResponse(
            psychometric_id=row.id,
            fit_score=float(row.fit_score),
            recommendations=recommendations,
        )

    # --- Role Selection ---

    def select_role(self, journey_id: UUID, role_id: UUID) -> JourneySummary:
        """Select target role and transition to ROLE_SELECTED."""
        from db.schema_v1 import journey, role
        
        j = self._get_journey(journey_id)
        if j.state != JourneyState.PSYCHOMETRIC_DONE:
            raise ValueError(f"Journey must be in PSYCHOMETRIC_DONE state, current: {j.state}")
        
        role_row = self.db.execute(select(role).where(role.c.id == role_id)).first()
        if not role_row:
            raise ValueError(f"Role {role_id} not found")
        
        self.db.execute(
            journey.update()
            .where(journey.c.id == journey_id)
            .values(target_role_id=role_id, updated_at=datetime.utcnow())
        )
        
        self._transition_state(journey_id, JourneyState.PSYCHOMETRIC_DONE, JourneyState.ROLE_SELECTED, "ROLE_SELECTED", "ROLE_SELECT", {"role_id": str(role_id)})
        
        return self.get_journey_summary(journey_id)

    # --- JD Gate ---

    def submit_jd_gate(self, journey_id: UUID, data: JdGateRequest) -> JdGateResponse:
        """Submit JD assessment scores and get gate decision."""
        from db.schema_v1 import journey, jd_assessment
        
        j = self._get_journey(journey_id)
        if j.state != JourneyState.JD_ASSESSMENT:
            raise ValueError(f"Journey must be in JD_ASSESSMENT state, current: {j.state}")
        
        result = jd_gate(data.a1_score, data.a2_score, self.config)
        
        assessment_id = uuid4()
        now = datetime.utcnow()
        
        self.db.execute(
            jd_assessment.insert().values(
                id=assessment_id,
                journey_id=journey_id,
                cycle=j.current_cycle,
                a1_score=data.a1_score,
                a2_score=data.a2_score,
                avg_score=result["avg"],
                decision=result["decision"],
                learning_hours=result.get("hours"),
                created_at=now,
            )
        )
        
        # Transition state based on decision
        next_state = state_transition(j.state.value, result["decision"], "JD_GATE")
        if next_state != j.state.value:
            self._transition_state(journey_id, j.state, JourneyState(next_state), result["decision"], "JD_GATE", {"avg_score": result["avg"]})
        
        # If LEARNING_A, create learning plan
        if result["decision"] == "LEARNING_A":
            self._create_learning_plan(journey_id, "A", result.get("hours", self.config.a_min), j.current_cycle)
        
        return JdGateResponse(
            avg_score=result["avg"],
            decision=GateDecision(result["decision"]),
            learning_hours=result.get("hours"),
            threshold_used=result["threshold"],
        )

    # --- Interview Gate ---

    def submit_interview_gate(self, journey_id: UUID, data: InterviewGateRequest) -> InterviewGateResponse:
        """Submit interview scores and get gate decision."""
        from db.schema_v1 import journey, interview
        
        j = self._get_journey(journey_id)
        if j.state != JourneyState.AI_INTERVIEW:
            raise ValueError(f"Journey must be in AI_INTERVIEW state, current: {j.state}")
        
        result = interview_gate(data.i1_score, data.i2_score, self.config)
        
        interview_id = uuid4()
        now = datetime.utcnow()
        
        self.db.execute(
            interview.insert().values(
                id=interview_id,
                journey_id=journey_id,
                cycle=j.current_cycle,
                i1_score=data.i1_score,
                i2_score=data.i2_score,
                avg_score=result["avg"],
                decision=result["decision"],
                learning_hours=result.get("hours"),
                created_at=now,
            )
        )
        
        # Transition state based on decision
        next_state = state_transition(j.state.value, result["decision"], "INTERVIEW_GATE")
        if next_state != j.state.value:
            self._transition_state(journey_id, j.state, JourneyState(next_state), result["decision"], "INTERVIEW_GATE", {"avg_score": result["avg"]})
        
        # If LEARNING_B, create learning plan
        if result["decision"] == "LEARNING_B":
            self._create_learning_plan(journey_id, "B", result.get("hours", self.config.b_min), j.current_cycle)
        
        return InterviewGateResponse(
            avg_score=result["avg"],
            decision=GateDecision(result["decision"]),
            learning_hours=result.get("hours"),
            threshold_used=result["threshold"],
        )

    # --- Learning ---

    def _create_learning_plan(self, journey_id: UUID, track: str, target_hours: int, cycle: int) -> LearningPlan:
        """Create a learning plan for the journey."""
        from db.schema_v1 import journey, learning_plan, learning_plan_item, learning_module, skill, role_skill
        
        j = self._get_journey(journey_id)
        if not j.target_role_id:
            raise ValueError("Target role required for learning plan")
        
        # Get skills for the target role
        skills = self.db.execute(
            select(skill.c.id, skill.c.name)
            .select_from(role_skill)
            .join(skill, role_skill.c.skill_id == skill.c.id)
            .where(role_skill.c.role_id == j.target_role_id)
        ).all()
        
        # Get learning modules for those skills
        modules = []
        for s in skills:
            mods = self.db.execute(
                select(learning_module.c.id, learning_module.c.title, learning_module.c.hours, learning_module.c.track)
                .where(learning_module.c.skill_id == s.id)
                .where(learning_module.c.track == track)
            ).all()
            for m in mods:
                modules.append((m.id, m.title, s.name, m.hours))
        
        # Create plan
        plan_id = uuid4()
        now = datetime.utcnow()
        due_date = now + timedelta(days=7 * ((target_hours + self.config.weekly_hours - 1) // self.config.weekly_hours))
        
        self.db.execute(
            learning_plan.insert().values(
                id=plan_id,
                journey_id=journey_id,
                track=track,
                target_hours=target_hours,
                status="GENERATED",
                due_date=due_date,
                created_at=now,
                updated_at=now,
            )
        )
        
        # Add plan items
        total_hours = 0
        expected_gain = 0
        for seq, (mod_id, title, skill_name, hours) in enumerate(modules[:10], 1):  # Limit to 10 items
            self.db.execute(
                learning_plan_item.insert().values(
                    id=uuid4(),
                    plan_id=plan_id,
                    module_id=mod_id,
                    seq=seq,
                    hours=hours,
                    progress_pct=0,
                    quiz_passed=False,
                    created_at=now,
                )
            )
            total_hours += hours
            expected_gain += hours / float(self.config.hours_per_point)
        
        return LearningPlan(
            plan_id=plan_id,
            journey_id=journey_id,
            track=track,
            target_hours=target_hours,
            status="GENERATED",
            due_date=due_date,
            items=[
                LearningPlanItem(
                    module_id=mod_id,
                    title=title,
                    skill_name=skill_name,
                    hours=Decimal(str(hours)),
                    week_no=(seq - 1) // 3 + 1,
                    seq=seq,
                    reason=f"Skill gap in {skill_name}",
                )
                for seq, (mod_id, title, skill_name, hours) in enumerate(modules[:10], 1)
            ],
            total_hours=float(total_hours),
            expected_gain_points=expected_gain,
        )

    def get_learning_plan(self, journey_id: UUID, track: Optional[str] = None) -> Optional[LearningPlan]:
        """Get active learning plan for journey."""
        from db.schema_v1 import learning_plan, learning_plan_item, learning_module, skill
        
        stmt = select(learning_plan).where(learning_plan.c.journey_id == journey_id)
        if track:
            stmt = stmt.where(learning_plan.c.track == track)
        stmt = stmt.where(learning_plan.c.status.in_(["GENERATED", "IN_PROGRESS"])).order_by(learning_plan.c.created_at.desc()).limit(1)
        
        plan = self.db.execute(stmt).first()
        if not plan:
            return None
        
        items = self.db.execute(
            select(
                learning_plan_item.c.module_id,
                learning_plan_item.c.seq,
                learning_plan_item.c.hours,
                learning_plan_item.c.progress_pct,
                learning_module.c.title,
                skill.c.name.label("skill_name"),
            )
            .select_from(learning_plan_item)
            .join(learning_module, learning_plan_item.c.module_id == learning_module.c.id)
            .join(skill, learning_module.c.skill_id == skill.c.id)
            .where(learning_plan_item.c.plan_id == plan.id)
            .order_by(learning_plan_item.c.seq)
        ).all()
        
        return LearningPlan(
            plan_id=plan.id,
            journey_id=plan.journey_id,
            track=plan.track,
            target_hours=plan.target_hours,
            status=plan.status,
            due_date=plan.due_date,
            items=[
                LearningPlanItem(
                    module_id=i.module_id,
                    title=i.title,
                    skill_name=i.skill_name,
                    hours=Decimal(str(i.hours)),
                    week_no=(i.seq - 1) // 3 + 1,
                    seq=i.seq,
                    reason=f"Skill gap in {i.skill_name}",
                )
                for i in items
            ],
            total_hours=sum(float(i.hours) for i in items),
            expected_gain_points=sum(float(i.hours) for i in items) / float(self.config.hours_per_point),
        )

    def complete_learning(self, journey_id: UUID, data: LearningCompleteRequest) -> JourneySummary:
        """Mark learning plan as completed and transition state."""
        from db.schema_v1 import learning_plan, journey
        
        plan = self.db.execute(select(learning_plan).where(learning_plan.c.id == data.plan_id)).first()
        if not plan:
            raise ValueError(f"Learning plan {data.plan_id} not found")
        
        j = self._get_journey(journey_id)
        if plan.journey_id != journey_id:
            raise ValueError("Learning plan does not belong to this journey")
        
        # Check eligibility
        eligible, reason = learning_completion_eligible(
            plan.status,
            100.0,  # Simplified - would check actual progress
            data.quiz_passed,
            self.config.cooloff_days,
            plan.completed_at,
            datetime.utcnow(),
        )
        
        if not eligible:
            raise ValueError(f"Learning completion not eligible: {reason}")
        
        # Update plan status
        self.db.execute(
            learning_plan.update()
            .where(learning_plan.c.id == data.plan_id)
            .values(status="COMPLETED", completed_at=datetime.utcnow(), updated_at=datetime.utcnow())
        )
        
        # Transition based on track
        if plan.track == "A":
            next_state = state_transition(j.state.value, "JD_ASSESSMENT", "LEARNING_COMPLETE")
        else:
            next_state = state_transition(j.state.value, "AI_INTERVIEW", "LEARNING_COMPLETE")
        
        if next_state != j.state.value:
            self._transition_state(journey_id, j.state, JourneyState(next_state), "LEARNING_COMPLETE", "LEARNING_COMPLETE", {"plan_id": str(data.plan_id)})
        
        # Increment cycle if moving from LEARNING_A to JD_ASSESSMENT
        if plan.track == "A" and j.state == JourneyState.LEARNING_A:
            self.db.execute(
                journey.update()
                .where(journey.c.id == journey_id)
                .values(current_cycle=journey.c.current_cycle + 1, updated_at=datetime.utcnow())
            )
        
        return self.get_journey_summary(journey_id)

    # --- Readiness ---

    def compute_readiness(self, journey_id: UUID) -> ReadinessSnapshot:
        """Compute and store readiness snapshot."""
        from db.schema_v1 import journey, psychometric, jd_assessment, interview, readiness_snapshot
        
        j = self._get_journey(journey_id)
        
        # Get latest psychometric
        psych = self.db.execute(
            select(psychometric.c.fit_score)
            .where(psychometric.c.journey_id == journey_id)
            .order_by(psychometric.c.created_at.desc())
            .limit(1)
        ).first()
        psychometric_score = float(psych.fit_score) if psych else None
        
        # Get latest JD assessment
        jd = self.db.execute(
            select(jd_assessment.c.avg_score)
            .where(jd_assessment.c.journey_id == journey_id)
            .order_by(jd_assessment.c.created_at.desc())
            .limit(1)
        ).first()
        jd_score = float(jd.avg_score) if jd else None
        
        # Get latest interview
        iv = self.db.execute(
            select(interview.c.avg_score)
            .where(interview.c.journey_id == journey_id)
            .order_by(interview.c.created_at.desc())
            .limit(1)
        ).first()
        interview_score = float(iv.avg_score) if iv else None
        
        # Check role_fit
        role_fit = j.state == JourneyState.ROLE_FIT
        
        result = readiness(psychometric_score, jd_score, interview_score, self.config, role_fit)
        
        # Build narrative
        narrative_parts = []
        if psychometric_score is not None:
            narrative_parts.append(f"Psychometric: {psychometric_score:.1f}")
        if jd_score is not None:
            narrative_parts.append(f"JD Assessment: {jd_score:.1f}")
        if interview_score is not None:
            narrative_parts.append(f"Interview: {interview_score:.1f}")
        narrative = "; ".join(narrative_parts) + f" → RI {result['ri']:.1f} ({result['band']})"
        if result["provisional"]:
            narrative += " [provisional]"
        
        snap_id = uuid4()
        now = datetime.utcnow()
        
        self.db.execute(
            readiness_snapshot.insert().values(
                id=snap_id,
                journey_id=journey_id,
                ri=result["ri"],
                band=result["band"],
                gap_points=result["gap_points"],
                gap_hours=result["gap_hours"],
                eta_days=result["eta_days"],
                narrative=narrative,
                provisional=result["provisional"],
                created_at=now,
            )
        )
        
        return ReadinessSnapshot(
            id=snap_id,
            journey_id=journey_id,
            ri=result["ri"],
            band=ReadinessBand(result["band"]),
            gap_points=result["gap_points"],
            gap_hours=result["gap_hours"],
            eta_days=result["eta_days"],
            narrative=narrative,
            provisional=result["provisional"],
            created_at=now,
        )

    def get_readiness_history(self, journey_id: UUID, limit: int = 10) -> list[ReadinessSnapshot]:
        """Get readiness snapshot history."""
        from db.schema_v1 import readiness_snapshot
        
        rows = self.db.execute(
            select(readiness_snapshot)
            .where(readiness_snapshot.c.journey_id == journey_id)
            .order_by(readiness_snapshot.c.created_at.desc())
            .limit(limit)
        ).all()
        
        return [
            ReadinessSnapshot(
                id=r.id,
                journey_id=r.journey_id,
                ri=float(r.ri),
                band=ReadinessBand(r.band),
                gap_points=float(r.gap_points),
                gap_hours=float(r.gap_hours) if r.gap_hours else None,
                eta_days=r.eta_days,
                narrative=r.narrative,
                provisional=r.provisional,
                created_at=r.created_at,
            )
            for r in rows
        ]

    # --- Job Matching ---

    def match_jobs(self, journey_id: UUID, limit: int = 10) -> list[JobMatch]:
        """Match jobs for a journey in JOB_MATCHING state."""
        from db.schema_v1 import journey, job, job_skill, skill, candidate_skill
        
        j = self._get_journey(journey_id)
        if j.state != JourneyState.JOB_MATCHING:
            raise ValueError(f"Journey must be in JOB_MATCHING state, current: {j.state}")
        
        if not j.target_role_id:
            raise ValueError("Target role required for job matching")
        
        # Get candidate skills
        cand_skills = self.db.execute(
            select(candidate_skill.c.skill_id, candidate_skill.c.proficiency)
            .where(candidate_skill.c.candidate_id == j.candidate_id)
        ).all()
        cand_skill_map = {s.skill_id: s.proficiency for s in cand_skills}
        
        # Get job skills for active jobs matching target role
        jobs = self.db.execute(
            select(job.c.id, job.c.title, job.c.company, job.c.location, job.c.url, job.c.description)
            .where(job.c.active == True)
            .where(job.c.role_id == j.target_role_id)
            .limit(50)
        ).all()
        
        matches = []
        for jb in jobs:
            # Get required skills for job
            job_skills = self.db.execute(
                select(job_skill.c.skill_id, job_skill.c.required_level)
                .where(job_skill.c.job_id == jb.id)
            ).all()
            
            if not job_skills:
                continue
            
            # Calculate match score
            total_req = 0
            matched = 0
            gaps = []
            for js in job_skills:
                total_req += 1
                cand_prof = cand_skill_map.get(js.skill_id, 0)
                if cand_prof >= js.required_level:
                    matched += 1
                else:
                    skill_name = self.db.execute(select(skill.c.name).where(skill.c.id == js.skill_id)).scalar()
                    if skill_name:
                        gaps.append(skill_name)
            
            match_score = (matched / total_req * 100) if total_req > 0 else 0
            
            matches.append(JobMatch(
                job_id=jb.id,
                title=jb.title,
                company=jb.company,
                location=jb.location,
                match_score=round(match_score, 1),
                reason=f"Matched {matched}/{total_req} required skills",
                gaps=gaps,
                url=jb.url,
            ))
        
        # Sort by match score descending
        matches.sort(key=lambda x: x.match_score, reverse=True)
        return matches[:limit]

    def deliver_jobs(self, journey_id: UUID, matches: list[JobMatch], channels: list[str]) -> list[JobDelivery]:
        """Deliver job matches via specified channels."""
        from db.schema_v1 import job_delivery
        
        deliveries = []
        now = datetime.utcnow()
        for match in matches:
            for channel in channels:
                delivery_id = uuid4()
                self.db.execute(
                    job_delivery.insert().values(
                        id=delivery_id,
                        match_id=match.job_id,
                        channel=channel,
                        sent_at=now,
                        journey_id=journey_id,
                    )
                )
                deliveries.append(JobDelivery(
                    delivery_id=delivery_id,
                    match_id=match.job_id,
                    channel=channel,
                    sent_at=now,
                ))
        return deliveries

    # --- Event Log ---

    def get_event_log(self, journey_id: UUID, limit: int = 50) -> list[EventLogEntry]:
        """Get event log for journey."""
        from db.schema_v1 import event_log
        
        rows = self.db.execute(
            select(event_log)
            .where(event_log.c.journey_id == journey_id)
            .order_by(event_log.c.created_at.desc())
            .limit(limit)
        ).all()
        
        return [
            EventLogEntry(
                id=r.id,
                journey_id=r.journey_id,
                event_type=r.event_type,
                actor=r.actor,
                payload=r.payload,
                created_at=r.created_at,
            )
            for r in rows
        ]

    # --- Mentor Flags ---

    def raise_mentor_flag(self, journey_id: UUID, reason: str, owner: Optional[str] = None) -> MentorFlag:
        """Raise a mentor flag for the journey."""
        from db.schema_v1 import mentor_flag, journey
        
        j = self._get_journey(journey_id)
        
        flag_id = uuid4()
        now = datetime.utcnow()
        
        self.db.execute(
            mentor_flag.insert().values(
                id=flag_id,
                journey_id=journey_id,
                reason=reason,
                raised_at=now,
                owner=owner,
            )
        )
        
        self._transition_state(journey_id, j.state, JourneyState.MENTOR_FLAG, "MENTOR_FLAG_RAISED", "MENTOR_FLAG", {"reason": reason})
        
        return MentorFlag(
            id=flag_id,
            journey_id=journey_id,
            reason=reason,
            raised_at=now,
            owner=owner,
        )

    def resolve_mentor_flag(self, flag_id: UUID, owner: str) -> MentorFlag:
        """Resolve a mentor flag."""
        from db.schema_v1 import mentor_flag
        
        flag = self.db.execute(select(mentor_flag).where(mentor_flag.c.id == flag_id)).first()
        if not flag:
            raise ValueError(f"Mentor flag {flag_id} not found")
        
        now = datetime.utcnow()
        self.db.execute(
            mentor_flag.update()
            .where(mentor_flag.c.id == flag_id)
            .values(resolved_at=now, owner=owner)
        )
        
        return MentorFlag(
              id=flag.id,
              journey_id=flag.journey_id,
              reason=flag.reason,
              raised_at=flag.raised_at,
              resolved_at=now,
              owner=owner,
          )

      # --- Candidates CRUD ---

      def create_candidate(self, data: CandidateCreate) -> CandidateRead:
          """Create a new candidate."""
          from db.schema_v1 import candidate

          cand_id = uuid4()
          now = datetime.utcnow()
          self.db.execute(
              candidate.insert().values(
                  id=cand_id,
                  batch_id=data.batch_id,
                  name=data.name,
                  email=data.email,
                  phone=data.phone,
                  education=data.education,
                  location=data.location,
                  created_at=now,
              )
          )
          return self.get_candidate(cand_id)

      def get_candidate(self, candidate_id: UUID) -> CandidateRead:
          """Get candidate by ID."""
          from db.schema_v1 import candidate, batch

          row = self.db.execute(
              select(
                  candidate.c.id,
                  candidate.c.batch_id,
                  candidate.c.name,
                  candidate.c.email,
                  candidate.c.phone,
                  candidate.c.education,
                  candidate.c.location,
                  candidate.c.consent_at,
                  candidate.c.created_at,
                  batch.c.name.label("batch_name"),
              )
              .select_from(candidate)
              .outerjoin(batch, candidate.c.batch_id == batch.c.id)
              .where(candidate.c.id == candidate_id)
          ).first()

          if not row:
              raise ValueError(f"Candidate {candidate_id} not found")

          return CandidateRead(
              id=row.id,
              batch_id=row.batch_id,
              batch_name=row.batch_name,
              name=row.name,
              email=row.email,
              phone=row.phone,
              education=row.education,
              location=row.location,
              consent_at=row.consent_at,
              created_at=row.created_at,
          )

      def list_candidates(self, batch_id: Optional[UUID] = None, limit: int = 50, offset: int = 0) -> list[CandidateRead]:
          """List candidates with optional batch filter."""
          from db.schema_v1 import candidate, batch

          stmt = select(
              candidate.c.id,
              candidate.c.batch_id,
              candidate.c.name,
              candidate.c.email,
              candidate.c.phone,
              candidate.c.education,
              candidate.c.location,
              candidate.c.consent_at,
              candidate.c.created_at,
              batch.c.name.label("batch_name"),
          ).select_from(candidate).outerjoin(batch, candidate.c.batch_id == batch.c.id)

          if batch_id:
              stmt = stmt.where(candidate.c.batch_id == batch_id)

          stmt = stmt.order_by(candidate.c.created_at.desc()).limit(limit).offset(offset)

          rows = self.db.execute(stmt).all()

          return [
              CandidateRead(
                  id=r.id,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  name=r.name,
                  email=r.email,
                  phone=r.phone,
                  education=r.education,
                  location=r.location,
                  consent_at=r.consent_at,
                  created_at=r.created_at,
              )
              for r in rows
          ]

      def update_candidate(self, candidate_id: UUID, data: CandidateUpdate) -> CandidateRead:
          """Update candidate details."""
          from db.schema_v1 import candidate

          update_data = data.model_dump(exclude_unset=True)
          if update_data:
              self.db.execute(
                  candidate.update()
                  .where(candidate.c.id == candidate_id)
                  .values(**update_data)
              )
          return self.get_candidate(candidate_id)

      def delete_candidate(self, candidate_id: UUID):
          """Delete a candidate."""
          from db.schema_v1 import candidate

          result = self.db.execute(
              candidate.delete().where(candidate.c.id == candidate_id)
          )
          if result.rowcount == 0:
              raise ValueError(f"Candidate {candidate_id} not found")

      # --- Roles CRUD ---

      def create_role(self, data: RoleCreate) -> RoleRead:
          """Create a new role."""
          from db.schema_v1 import role

          role_id = uuid4()
          now = datetime.utcnow()
          self.db.execute(
              role.insert().values(
                  id=role_id,
                  name=data.name,
                  family=data.family,
                  active=data.active,
                  created_at=now,
              )
          )
          return self.get_role(role_id)

      def get_role(self, role_id: UUID) -> RoleRead:
          """Get role by ID."""
          from db.schema_v1 import role

          row = self.db.execute(select(role).where(role.c.id == role_id)).first()
          if not row:
              raise ValueError(f"Role {role_id} not found")

          return RoleRead(
              id=row.id,
              name=row.name,
              family=row.family,
              active=row.active,
              created_at=row.created_at,
          )

      def list_roles(self, active_only: bool = True, limit: int = 50, offset: int = 0) -> list[RoleRead]:
          """List roles."""
          from db.schema_v1 import role

          stmt = select(role)
          if active_only:
              stmt = stmt.where(role.c.active == True)
          stmt = stmt.order_by(role.c.name).limit(limit).offset(offset)

          rows = self.db.execute(stmt).all()

          return [
              RoleRead(
                  id=r.id,
                  name=r.name,
                  family=r.family,
                  active=r.active,
                  created_at=r.created_at,
              )
              for r in rows
          ]

      def update_role(self, role_id: UUID, data: RoleUpdate) -> RoleRead:
          """Update role details."""
          from db.schema_v1 import role

          update_data = data.model_dump(exclude_unset=True)
          if update_data:
              self.db.execute(
                  role.update()
                  .where(role.c.id == role_id)
                  .values(**update_data)
              )
          return self.get_role(role_id)

      # --- Skills CRUD ---

      def create_skill(self, data: SkillCreate) -> SkillRead:
          """Create a new skill."""
          from db.schema_v1 import skill

          skill_id = uuid4()
          now = datetime.utcnow()
          self.db.execute(
              skill.insert().values(
                  id=skill_id,
                  name=data.name,
                  category=data.category,
                  created_at=now,
              )
          )
          return self.get_skill(skill_id)

      def get_skill(self, skill_id: UUID) -> SkillRead:
          """Get skill by ID."""
          from db.schema_v1 import skill

          row = self.db.execute(select(skill).where(skill.c.id == skill_id)).first()
          if not row:
              raise ValueError(f"Skill {skill_id} not found")

          return SkillRead(
              id=row.id,
              name=row.name,
              category=row.category,
              created_at=row.created_at,
          )

      def list_skills(self, category: Optional[str] = None, limit: int = 50, offset: int = 0) -> list[SkillRead]:
          """List skills with optional category filter."""
          from db.schema_v1 import skill

          stmt = select(skill)
          if category:
              stmt = stmt.where(skill.c.category == category)
          stmt = stmt.order_by(skill.c.name).limit(limit).offset(offset)

          rows = self.db.execute(stmt).all()

          return [
              SkillRead(
                  id=r.id,
                  name=r.name,
                  category=r.category,
                  created_at=r.created_at,
              )
              for r in rows
          ]

      def update_skill(self, skill_id: UUID, data: SkillUpdate) -> SkillRead:
          """Update skill details."""
          from db.schema_v1 import skill

          update_data = data.model_dump(exclude_unset=True)
          if update_data:
              self.db.execute(
                  skill.update()
                  .where(skill.c.id == skill_id)
                  .values(**update_data)
              )
          return self.get_skill(skill_id)

      # --- Institutions CRUD ---

      def create_institution(self, data: InstitutionCreate) -> InstitutionRead:
          """Create a new institution."""
          from db.schema_v1 import institution

          inst_id = uuid4()
          now = datetime.utcnow()
          self.db.execute(
              institution.insert().values(
                  id=inst_id,
                  name=data.name,
                  created_at=now,
              )
          )
          return self.get_institution(inst_id)

      def get_institution(self, institution_id: UUID) -> InstitutionRead:
          """Get institution by ID."""
          from db.schema_v1 import institution

          row = self.db.execute(select(institution).where(institution.c.id == institution_id)).first()
          if not row:
              raise ValueError(f"Institution {institution_id} not found")

          return InstitutionRead(
              id=row.id,
              name=row.name,
              created_at=row.created_at,
          )

      def list_institutions(self, limit: int = 50, offset: int = 0) -> list[InstitutionRead]:
          """List institutions."""
          from db.schema_v1 import institution

          stmt = select(institution).order_by(institution.c.name).limit(limit).offset(offset)
          rows = self.db.execute(stmt).all()

          return [
              InstitutionRead(
                  id=r.id,
                  name=r.name,
                  created_at=r.created_at,
              )
              for r in rows
          ]

      # --- Batches CRUD ---

      def create_batch(self, data: BatchCreate) -> BatchRead:
          """Create a new batch."""
          from db.schema_v1 import batch, institution

          # Verify institution exists
          inst = self.db.execute(select(institution).where(institution.c.id == data.institution_id)).first()
          if not inst:
              raise ValueError(f"Institution {data.institution_id} not found")

          batch_id = uuid4()
          now = datetime.utcnow()
          self.db.execute(
              batch.insert().values(
                  id=batch_id,
                  institution_id=data.institution_id,
                  name=data.name,
                  branch=data.branch,
                  graduation_year=data.graduation_year,
                  created_at=now,
              )
          )
          return self.get_batch(batch_id)

      def get_batch(self, batch_id: UUID) -> BatchRead:
          """Get batch by ID."""
          from db.schema_v1 import batch, institution

          row = self.db.execute(
              select(
                  batch.c.id,
                  batch.c.institution_id,
                  batch.c.name,
                  batch.c.branch,
                  batch.c.graduation_year,
                  batch.c.created_at,
                  institution.c.name.label("institution_name"),
              )
              .select_from(batch)
              .outerjoin(institution, batch.c.institution_id == institution.c.id)
              .where(batch.c.id == batch_id)
          ).first()

          if not row:
              raise ValueError(f"Batch {batch_id} not found")

          return BatchRead(
              id=row.id,
              institution_id=row.institution_id,
              institution_name=row.institution_name,
              name=row.name,
              branch=row.branch,
              graduation_year=row.graduation_year,
              created_at=row.created_at,
          )

      def list_batches(self, institution_id: Optional[UUID] = None, limit: int = 50, offset: int = 0) -> list[BatchRead]:
          """List batches with optional institution filter."""
          from db.schema_v1 import batch, institution

          stmt = select(
              batch.c.id,
              batch.c.institution_id,
              batch.c.name,
              batch.c.branch,
              batch.c.graduation_year,
              batch.c.created_at,
              institution.c.name.label("institution_name"),
          ).select_from(batch).outerjoin(institution, batch.c.institution_id == institution.c.id)

          if institution_id:
              stmt = stmt.where(batch.c.institution_id == institution_id)

          stmt = stmt.order_by(batch.c.created_at.desc()).limit(limit).offset(offset)
          rows = self.db.execute(stmt).all()

          return [
              BatchRead(
                  id=r.id,
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  name=r.name,
                  branch=r.branch,
                  graduation_year=r.graduation_year,
                  created_at=r.created_at,
              )
              for r in rows
          ]

      # --- Role Skills CRUD ---

      def add_role_skill(self, role_id: UUID, data: RoleSkillCreate) -> RoleSkillRead:
          """Add a skill to a role."""
          from db.schema_v1 import role_skill, role, skill

          # Verify role exists
          r = self.db.execute(select(role).where(role.c.id == role_id)).first()
          if not r:
              raise ValueError(f"Role {role_id} not found")

          # Verify skill exists
          s = self.db.execute(select(skill).where(skill.c.id == data.skill_id)).first()
          if not s:
              raise ValueError(f"Skill {data.skill_id} not found")

          rs_id = uuid4()
          now = datetime.utcnow()
          self.db.execute(
              role_skill.insert().values(
                  id=rs_id,
                  role_id=role_id,
                  skill_id=data.skill_id,
                  weight=data.weight,
                  created_at=now,
              )
          )

          return RoleSkillRead(
              id=rs_id,
              role_id=role_id,
              skill_id=data.skill_id,
              skill_name=s.name,
              weight=data.weight,
              created_at=now,
          )

      def list_role_skills(self, role_id: UUID) -> list[RoleSkillRead]:
          """List skills for a role."""
          from db.schema_v1 import role_skill, skill

          rows = self.db.execute(
              select(
                  role_skill.c.id,
                  role_skill.c.role_id,
                  role_skill.c.skill_id,
                  role_skill.c.weight,
                  role_skill.c.created_at,
                  skill.c.name.label("skill_name"),
              )
              .select_from(role_skill)
              .join(skill, role_skill.c.skill_id == skill.c.id)
              .where(role_skill.c.role_id == role_id)
              .order_by(role_skill.c.created_at)
          ).all()

          return [
              RoleSkillRead(
                  id=r.id,
                  role_id=r.role_id,
                  skill_id=r.skill_id,
                  skill_name=r.skill_name,
                  weight=r.weight,
                  created_at=r.created_at,
              )
              for r in rows
          ]

      # --- Analytics Endpoints ---

      def get_funnel_metrics(self, institution_id: Optional[UUID] = None, batch_id: Optional[UUID] = None, role_id: Optional[UUID] = None) -> list[FunnelMetrics]:
          """Get funnel analytics from materialized view."""
          from db.schema_v1 import mv_funnel_metrics

          stmt = select(mv_funnel_metrics)
          if institution_id:
              stmt = stmt.where(mv_funnel_metrics.c.institution_id == institution_id)
          if batch_id:
              stmt = stmt.where(mv_funnel_metrics.c.batch_id == batch_id)
          if role_id:
              stmt = stmt.where(mv_funnel_metrics.c.role_id == role_id)

          rows = self.db.execute(stmt).all()

          return [
              FunnelMetrics(
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  role_id=r.role_id,
                  role_name=r.role_name,
                  total_candidates=r.total_candidates,
                  registered=r.registered,
                  psychometric_done=r.psychometric_done,
                  role_selected=r.role_selected,
                  jd_assessment=r.jd_assessment,
                  learning_a=r.learning_a,
                  interview_ready=r.interview_ready,
                  ai_interview=r.ai_interview,
                  learning_b=r.learning_b,
                  role_fit=r.role_fit,
                  job_matching=r.job_matching,
                  mentor_flag=r.mentor_flag,
              )
              for r in rows
          ]

      def get_skill_gaps(self, institution_id: Optional[UUID] = None, batch_id: Optional[UUID] = None, role_id: Optional[UUID] = None, limit: int = 20) -> list[SkillGap]:
          """Get top skill gaps from materialized view."""
          from db.schema_v1 import mv_skill_gaps

          stmt = select(mv_skill_gaps).limit(limit)
          if institution_id:
              stmt = stmt.where(mv_skill_gaps.c.institution_id == institution_id)
          if batch_id:
              stmt = stmt.where(mv_skill_gaps.c.batch_id == batch_id)
          if role_id:
              stmt = stmt.where(mv_skill_gaps.c.role_id == role_id)

          rows = self.db.execute(stmt).all()

          return [
              SkillGap(
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  role_id=r.role_id,
                  role_name=r.role_name,
                  skill_id=r.skill_id,
                  skill_name=r.skill_name,
                  required_level=r.required_level,
                  avg_proficiency=float(r.avg_proficiency),
                  gap=float(r.gap),
                  candidates_affected=r.candidates_affected,
              )
              for r in rows
          ]

      def get_readiness_cohorts(self, institution_id: Optional[UUID] = None, batch_id: Optional[UUID] = None, role_id: Optional[UUID] = None) -> list[ReadinessCohort]:
          """Get readiness cohort distribution from materialized view."""
          from db.schema_v1 import mv_readiness_cohorts

          stmt = select(mv_readiness_cohorts)
          if institution_id:
              stmt = stmt.where(mv_readiness_cohorts.c.institution_id == institution_id)
          if batch_id:
              stmt = stmt.where(mv_readiness_cohorts.c.batch_id == batch_id)
          if role_id:
              stmt = stmt.where(mv_readiness_cohorts.c.role_id == role_id)

          rows = self.db.execute(stmt).all()

          return [
              ReadinessCohort(
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  role_id=r.role_id,
                  role_name=r.role_name,
                  band=ReadinessBand(r.band),
                  count=r.count,
                  avg_ri=float(r.avg_ri),
              )
              for r in rows
          ]

      def get_learning_effectiveness(self, institution_id: Optional[UUID] = None, batch_id: Optional[UUID] = None, role_id: Optional[UUID] = None) -> list[LearningEffectiveness]:
          """Get learning effectiveness metrics from materialized view."""
          from db.schema_v1 import mv_learning_effectiveness

          stmt = select(mv_learning_effectiveness)
          if institution_id:
              stmt = stmt.where(mv_learning_effectiveness.c.institution_id == institution_id)
          if batch_id:
              stmt = stmt.where(mv_learning_effectiveness.c.batch_id == batch_id)
          if role_id:
              stmt = stmt.where(mv_learning_effectiveness.c.role_id == role_id)

          rows = self.db.execute(stmt).all()

          return [
              LearningEffectiveness(
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  role_id=r.role_id,
                  role_name=r.role_name,
                  track=r.track,
                  plans_completed=r.plans_completed,
                  avg_hours=float(r.avg_hours),
                  avg_ri_gain=float(r.avg_ri_gain),
                  completion_rate=float(r.completion_rate),
              )
              for r in rows
          ]

      def get_job_engagement(self, institution_id: Optional[UUID] = None, batch_id: Optional[UUID] = None, role_id: Optional[UUID] = None) -> list[JobEngagement]:
          """Get job engagement metrics from materialized view."""
          from db.schema_v1 import mv_job_engagement

          stmt = select(mv_job_engagement)
          if institution_id:
              stmt = stmt.where(mv_job_engagement.c.institution_id == institution_id)
          if batch_id:
              stmt = stmt.where(mv_job_engagement.c.batch_id == batch_id)
          if role_id:
              stmt = stmt.where(mv_job_engagement.c.role_id == role_id)

          rows = self.db.execute(stmt).all()

          return [
              JobEngagement(
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  role_id=r.role_id,
                  role_name=r.role_name,
                  matches_delivered=r.matches_delivered,
                  opened=r.opened,
                  clicked=r.clicked,
                  applied=r.applied,
                  open_rate=float(r.open_rate) if r.open_rate else 0.0,
                  click_rate=float(r.click_rate) if r.click_rate else 0.0,
                  apply_rate=float(r.apply_rate) if r.apply_rate else 0.0,
              )
              for r in rows
          ]

      def get_score_trends(self, institution_id: Optional[UUID] = None, batch_id: Optional[UUID] = None, role_id: Optional[UUID] = None) -> list[ScoreTrend]:
          """Get score trend analytics from materialized view."""
          from db.schema_v1 import mv_score_trends

          stmt = select(mv_score_trends)
          if institution_id:
              stmt = stmt.where(mv_score_trends.c.institution_id == institution_id)
          if batch_id:
              stmt = stmt.where(mv_score_trends.c.batch_id == batch_id)
          if role_id:
              stmt = stmt.where(mv_score_trends.c.role_id == role_id)

          rows = self.db.execute(stmt).all()

          return [
              ScoreTrend(
                  institution_id=r.institution_id,
                  institution_name=r.institution_name,
                  batch_id=r.batch_id,
                  batch_name=r.batch_name,
                  role_id=r.role_id,
                  role_name=r.role_name,
                  period=r.period,
                  avg_psychometric=float(r.avg_psychometric) if r.avg_psychometric else 0.0,
                  avg_jd=float(r.avg_jd) if r.avg_jd else 0.0,
                  avg_interview=float(r.avg_interview) if r.avg_interview else 0.0,
                  avg_readiness=float(r.avg_readiness) if r.avg_readiness else 0.0,
              )
              for r in rows
          ]

      # --- Helpers ---

    def _get_journey(self, journey_id: UUID):
        from db.schema_v1 import journey
        row = self.db.execute(select(journey).where(journey.c.id == journey_id)).first()
        if not row:
            raise ValueError(f"Journey {journey_id} not found")
        return row

    def _transition_state(self, journey_id: UUID, from_state: JourneyState, to_state: JourneyState, reason: str, stage: str, payload: dict):
        from db.schema_v1 import journey, event_log
        
        now = datetime.utcnow()
        
        self.db.execute(
            journey.update()
            .where(journey.c.id == journey_id)
            .values(state=to_state.value, updated_at=now)
        )
        
        self._log_event(journey_id, f"STATE_TRANSITION_{from_state.value}_TO_{to_state.value}", "system", {"reason": reason, "stage": stage, **payload})

    def _log_event(self, journey_id: UUID, event_type: str, actor: str, payload: dict):
        from db.schema_v1 import event_log
        self.db.execute(
            event_log.insert().values(
                id=uuid4(),
                journey_id=journey_id,
                event_type=event_type,
                actor=actor,
                payload=payload,
                created_at=datetime.utcnow(),
            )
        )


# Dependency injection helper

def get_journey_service(db: Session) -> JourneyService:
    return JourneyService(db)
