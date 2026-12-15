"""Canonical administration/read models; score changes use authenticated workflows."""

from collections import Counter, defaultdict
from uuid import UUID, uuid4
import sqlalchemy as sa
from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session
from backend.app.core import get_db
from backend.app.rules import RulesConfig
from db import schema_v1 as t
from backend.governance.crypto import enabled
from backend.governance.privacy import protect, put_vault, reveal


class JourneyService:
    def __init__(self, db, config=None):
        self.db, self.config = db, config or RulesConfig()

    def _one(self, table, key):
        row = (
            self.db.execute(sa.select(table).where(table.c.id == key))
            .mappings()
            .first()
        )
        if row is None:
            raise HTTPException(404, f"{table.name} not found")
        return reveal(self.db, row) if table is t.candidate else dict(row)

    def _insert(self, table, values):
        key = uuid4()
        private = None
        if table is t.candidate and enabled():
            values, private = protect(self.db, key, values)
        self.db.execute(table.insert().values(id=key, created_at=t.now(), **values))
        if private:
            put_vault(self.db, key, private)
        return self._one(table, key)

    def _list(self, table, limit=50, offset=0, *conditions):
        return [
            reveal(self.db, r) if table is t.candidate else dict(r)
            for r in self.db.execute(
                sa.select(table)
                .where(*conditions)
                .order_by(table.c.created_at, table.c.id)
                .limit(limit)
                .offset(offset)
            ).mappings()
        ]

    def _update(self, table, key, data):
        self._one(table, key)
        values = data.model_dump(exclude_unset=True)
        if table is t.candidate and values and enabled():
            values, private = protect(self.db, key, values)
            put_vault(self.db, key, private)
        if values:
            self.db.execute(table.update().where(table.c.id == key).values(**values))
        return self._one(table, key)

    def _log_event(self, journey_id, event_type, actor, payload):
        self.db.execute(
            t.event_log.insert().values(
                id=uuid4(),
                journey_id=journey_id,
                event_type=event_type,
                actor=actor,
                payload=payload,
            )
        )

    def create_candidate(self, data):
        self._one(t.batch, data.batch_id)
        return self._insert(t.candidate, data.model_dump())

    def list_candidates(self, batch_id=None, limit=50, offset=0):
        return self._list(
            t.candidate,
            limit,
            offset,
            *([t.candidate.c.batch_id == batch_id] if batch_id else []),
        )

    def delete_candidate(self, key):
        self._one(t.candidate, key)
        if self.db.scalar(
            sa.select(t.journey.c.id).where(t.journey.c.candidate_id == key)
        ):
            raise HTTPException(
                409, "Candidate has a journey; use the retention process"
            )
        self.db.execute(t.candidate.delete().where(t.candidate.c.id == key))

    def list_roles(self, active_only=True, limit=50, offset=0):
        return self._list(
            t.role, limit, offset, *([t.role.c.active.is_(True)] if active_only else [])
        )

    def list_skills(self, category=None, limit=50, offset=0):
        return self._list(
            t.skill,
            limit,
            offset,
            *([t.skill.c.category == category] if category else []),
        )

    def list_institutions(self, limit=50, offset=0):
        return self._list(t.institution, limit, offset)

    def create_batch(self, data):
        self._one(t.institution, data.institution_id)
        return self._insert(t.batch, data.model_dump())

    def list_batches(self, institution_id=None, limit=50, offset=0):
        return self._list(
            t.batch,
            limit,
            offset,
            *([t.batch.c.institution_id == institution_id] if institution_id else []),
        )

    def add_role_skill(self, role_id, data):
        self._one(t.role, role_id)
        self._one(t.skill, data.skill_id)
        if role_id != data.role_id:
            raise HTTPException(422, "Role IDs must match")
        return self._insert(t.role_skill, data.model_dump())

    def list_role_skills(self, role_id):
        return self._list(t.role_skill, 1000, 0, t.role_skill.c.role_id == role_id)

    def _get_journey(self, key):
        return self._one(t.journey, key)

    def create_journey(self, data):
        self._one(t.candidate, data.candidate_id)
        if data.target_role_id:
            raise HTTPException(422, "Complete psychometric before selecting a role")
        if self.db.scalar(
            sa.select(t.journey.c.id).where(
                t.journey.c.candidate_id == data.candidate_id
            )
        ):
            raise HTTPException(409, "Candidate already has a journey")
        row = self._insert(
            t.journey,
            dict(
                candidate_id=data.candidate_id,
                state="REGISTERED",
                current_cycle=1,
                updated_at=t.now(),
            ),
        )
        self._log_event(row["id"], "candidate.registered", "admin", {})
        return self.get_journey_summary(row["id"])

    def get_journey_summary(self, key):
        row = self._get_journey(key)
        role = (
            self._one(t.role, row["target_role_id"]) if row["target_role_id"] else None
        )
        snaps = self.get_readiness_history(key, 1)
        return dict(
            row,
            target_role_name=role["name"] if role else None,
            band_latest=snaps[0]["band"] if snaps else None,
        )

    def list_journeys(self, candidate_id=None, state=None, limit=50, offset=0):
        conditions = []
        if candidate_id:
            conditions.append(t.journey.c.candidate_id == candidate_id)
        if state:
            conditions.append(t.journey.c.state == state)
        return [
            self.get_journey_summary(r["id"])
            for r in self._list(t.journey, limit, offset, *conditions)
        ]

    def get_psychometric(self, journey_id):
        j = self._get_journey(journey_id)
        row = (
            self.db.execute(
                sa.select(t.psychometric_result)
                .where(t.psychometric_result.c.candidate_id == j["candidate_id"])
                .order_by(t.psychometric_result.c.taken_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        if not row:
            return None
        from db.schema_v4 import recommendation_detail

        recs = self.db.execute(
            sa.select(
                t.role_recommendation,
                t.role.c.name,
                recommendation_detail.c.strengths,
                recommendation_detail.c.watchouts,
            )
            .select_from(
                t.role_recommendation.join(t.role).outerjoin(recommendation_detail)
            )
            .where(t.role_recommendation.c.psychometric_id == row["id"])
            .order_by(t.role_recommendation.c.rank)
        ).mappings()
        return dict(
            psychometric_id=row["id"],
            fit_score=row["fit_score"],
            traits=row["traits"],
            aptitude=row["aptitude"],
            interests=row["interests"],
            recommendations=[
                dict(
                    role_id=r["role_id"],
                    role_name=r["name"],
                    fit_pct=r["fit_pct"],
                    why=r["rationale"] or "",
                    strengths=r["strengths"] or [],
                    watchouts=r["watchouts"] or [],
                )
                for r in recs
            ],
        )

    def _workflow(self, workflow, event, journey_id, data):
        from backend.automation.service import AutomationService
        from backend.automation.api import AutomationRequest

        return AutomationService(self.db).execute(
            workflow, AutomationRequest(event=event, journey_id=journey_id, data=data)
        )

    def select_role(self, journey_id, role_id):
        self._workflow("WF-03", "role.selected", journey_id, {"role_id": str(role_id)})
        return self.get_journey_summary(journey_id)

    def _machine_only(self, *args, **kwargs):
        raise HTTPException(
            409, "Use the event or assessment API; raw score mutation is disabled"
        )

    submit_psychometric = submit_jd_gate = submit_interview_gate = complete_learning = (
        deliver_jobs
    ) = _machine_only

    def get_learning_plan(self, journey_id, track=None):
        self._get_journey(journey_id)
        conditions = [t.learning_plan.c.journey_id == journey_id]
        if track:
            conditions.append(t.learning_plan.c.track == track)
        plan = (
            self.db.execute(
                sa.select(t.learning_plan)
                .where(*conditions)
                .order_by(
                    t.learning_plan.c.created_at.desc(), t.learning_plan.c.id.desc()
                )
                .limit(1)
            )
            .mappings()
            .first()
        )
        if not plan:
            return None
        rows = (
            self.db.execute(
                sa.select(
                    t.learning_plan_item,
                    t.learning_module.c.title,
                    t.learning_module.c.content_url,
                    t.skill.c.name.label("skill_name"),
                )
                .select_from(t.learning_plan_item.join(t.learning_module).join(t.skill))
                .where(t.learning_plan_item.c.plan_id == plan["id"])
                .order_by(t.learning_plan_item.c.seq)
            )
            .mappings()
            .all()
        )
        from backend.journey.lms import module_id as lms_module_id

        items = [
            dict(
                r,
                week_no=r["week_no"] or 1,
                reason="Targeted skill gap",
                lms=lms_module_id(r["content_url"]) is not None,
            )
            for r in rows
        ]
        return dict(
            plan,
            plan_id=plan["id"],
            lms=any(i["lms"] for i in items),
            items=items,
            total_hours=sum(float(r["hours"]) for r in rows),
            expected_gain_points=0,
        )

    def compute_readiness(self, journey_id):
        result = self._workflow("WF-10", "readiness.requested", journey_id, {})
        return self._snapshot(
            self._one(t.readiness_snapshot, UUID(result["snapshot_id"]))
        )

    def _snapshot(self, row):
        from db.schema_v8 import snapshot_detail

        provisional = self.db.scalar(
            sa.select(snapshot_detail.c.provisional).where(
                snapshot_detail.c.snapshot_id == row["id"]
            )
        )
        return dict(
            row,
            narrative=row["narrative"] or "",
            provisional=(
                provisional if provisional is not None else row["band"] != "Job Ready"
            ),
        )

    def get_readiness_history(self, journey_id, limit=10):
        self._get_journey(journey_id)
        return [
            self._snapshot(dict(r))
            for r in self.db.execute(
                sa.select(t.readiness_snapshot)
                .where(t.readiness_snapshot.c.journey_id == journey_id)
                .order_by(
                    t.readiness_snapshot.c.created_at.desc(),
                    t.readiness_snapshot.c.id.desc(),
                )
                .limit(limit)
            ).mappings()
        ]

    def match_jobs(self, journey_id, limit=10):
        self._workflow("WF-11", "jobs.requested", journey_id, {})
        j = self._get_journey(journey_id)
        rows = self.db.execute(
            sa.select(
                t.job_posting,
                t.job_match.c.score,
                t.job_match.c.reason,
                t.job_match.c.gaps,
            )
            .select_from(t.job_posting.join(t.job_match))
            .where(t.job_match.c.candidate_id == j["candidate_id"])
            .order_by(t.job_match.c.score.desc())
            .limit(limit)
        ).mappings()
        return [
            dict(
                r, job_id=r["id"], match_score=r["score"], location=r["location"] or ""
            )
            for r in rows
        ]

    def get_event_log(self, journey_id, limit=50):
        self._get_journey(journey_id)
        return self._list(t.event_log, limit, 0, t.event_log.c.journey_id == journey_id)

    def raise_mentor_flag(self, journey_id, reason, owner=None):
        self._get_journey(journey_id)
        self.db.execute(
            t.journey.update()
            .where(t.journey.c.id == journey_id)
            .values(state="MENTOR_FLAG", updated_at=t.now())
        )
        self._log_event(journey_id, "mentor.flagged", "admin", {"reason": reason})
        return self._insert(
            t.mentor_flag,
            dict(journey_id=journey_id, reason=reason, owner=owner, raised_at=t.now()),
        )

    def resolve_mentor_flag(self, flag_id, owner):
        flag = self._one(t.mentor_flag, flag_id)
        if flag["resolved_at"]:
            raise HTTPException(409, "Flag already resolved")
        self.db.execute(
            t.mentor_flag.update()
            .where(t.mentor_flag.c.id == flag_id)
            .values(resolved_at=t.now(), owner=owner)
        )
        self._log_event(
            flag["journey_id"], "mentor.released", "admin", {"owner": owner}
        )
        return self._one(t.mentor_flag, flag_id)

    def _cohort(self, institution_id=None, batch_id=None, role_id=None):
        stmt = sa.select(t.journey).select_from(
            t.journey.join(t.candidate).join(t.batch)
        )
        for condition, value in [
            (t.batch.c.institution_id, institution_id),
            (t.batch.c.id, batch_id),
            (t.journey.c.target_role_id, role_id),
        ]:
            if value:
                stmt = stmt.where(condition == value)
        return [dict(r) for r in self.db.execute(stmt).mappings()]

    def get_funnel_metrics(self, *filters):
        counts = Counter(j["state"] for j in self._cohort(*filters))
        total = sum(counts.values())
        return [
            dict(
                stage=s,
                count=counts[s],
                conversion_pct=100 * counts[s] / total if total else 0,
            )
            for s in t.STATES
        ]

    def get_score_trends(self, *filters):
        ids = [j["id"] for j in self._cohort(*filters)]
        rows = self.db.execute(
            sa.select(t.stage_attempt, t.candidate.c.name)
            .select_from(t.stage_attempt.join(t.journey).join(t.candidate))
            .where(
                t.stage_attempt.c.journey_id.in_(ids),
                t.stage_attempt.c.avg_score.is_not(None),
            )
            .order_by(t.stage_attempt.c.closed_at)
        ).mappings()
        return [
            dict(
                journey_id=r["journey_id"],
                candidate_name=r["name"],
                assessment_type=r["stage"],
                cycle_no=r["cycle_no"],
                score=r["avg_score"],
                taken_at=r["closed_at"],
            )
            for r in rows
        ]

    def get_readiness_cohorts(self, *filters):
        cohort = self._cohort(*filters)
        groups = defaultdict(list)
        for j in cohort:
            snaps = self.get_readiness_history(j["id"], 1)
            groups[snaps[0]["band"] if snaps else "Foundation"].append(
                float(snaps[0]["ri"]) if snaps else 0
            )
        return [
            dict(
                band=band,
                count=len(scores),
                avg_ri=sum(scores) / len(scores),
                pct_of_total=100 * len(scores) / len(cohort),
            )
            for band, scores in groups.items()
        ]

    def get_skill_gaps(
        self, institution_id=None, batch_id=None, role_id=None, limit=20
    ):
        ids = [j["id"] for j in self._cohort(institution_id, batch_id, role_id)]
        newer = t.stage_attempt.alias("newer")
        rows = self.db.execute(
            sa.select(
                t.skill.c.name,
                t.skill.c.category,
                sa.func.avg(
                    100 * t.skill_score.c.score / t.skill_score.c.max_score
                ).label("avg"),
                sa.func.count(sa.distinct(t.stage_attempt.c.journey_id)).label("size"),
            )
            .select_from(
                t.skill_score.join(t.skill)
                .join(t.assessment_attempt)
                .join(t.stage_attempt)
            )
            .where(
                t.stage_attempt.c.journey_id.in_(ids),
                ~sa.exists(
                    sa.select(newer.c.id).where(
                        newer.c.journey_id == t.stage_attempt.c.journey_id,
                        newer.c.stage == "JD",
                        newer.c.cycle_no > t.stage_attempt.c.cycle_no,
                    )
                ),
            )
            .group_by(t.skill.c.name, t.skill.c.category)
        ).mappings()
        values = [
            dict(
                skill_name=r["name"],
                category=r["category"],
                required_weight=1,
                avg_score=float(r["avg"]),
                gap_pct=max(0, 90 - float(r["avg"])),
                cohort_size=r["size"],
            )
            for r in rows
        ]
        return sorted(values, key=lambda r: -r["gap_pct"])[:limit]

    def get_learning_effectiveness(self, *filters):
        ids = [j["id"] for j in self._cohort(*filters)]
        rows = self.db.execute(
            sa.select(
                t.learning_module.c.id,
                t.learning_module.c.title,
                t.skill.c.name,
                t.learning_plan.c.track,
                sa.func.sum(
                    sa.case((t.learning_plan_item.c.progress_pct == 100, 1), else_=0)
                ).label("n"),
                sa.func.avg(t.learning_plan_item.c.progress_pct).label("pct"),
            )
            .select_from(
                t.learning_plan_item.join(t.learning_module)
                .join(t.skill)
                .join(t.learning_plan)
            )
            .where(t.learning_plan.c.journey_id.in_(ids))
            .group_by(
                t.learning_module.c.id,
                t.learning_module.c.title,
                t.skill.c.name,
                t.learning_plan.c.track,
            )
        ).mappings()
        return [
            dict(
                module_id=r["id"],
                module_title=r["title"],
                skill_name=r["name"],
                track=r["track"],
                completions=r["n"],
                avg_progress_pct=r["pct"],
            )
            for r in rows
        ]

    def get_job_engagement(self, *filters):
        ids = [j["candidate_id"] for j in self._cohort(*filters)]
        rows = self.db.execute(
            sa.select(
                t.journey.c.id.label("journey_id"),
                t.candidate.c.name,
                t.job_posting.c.title,
                t.job_posting.c.company,
                t.job_match.c.score,
                t.job_delivery,
            )
            .select_from(
                t.job_delivery.join(t.job_match)
                .join(t.job_posting)
                .join(t.candidate, t.candidate.c.id == t.job_match.c.candidate_id)
                .join(t.journey, t.journey.c.candidate_id == t.candidate.c.id)
            )
            .where(t.candidate.c.id.in_(ids))
        ).mappings()
        return [
            dict(
                r,
                candidate_name=r["name"],
                job_title=r["title"],
                match_score=r["score"],
            )
            for r in rows
        ]


def _create(table):
    return lambda self, data: self._insert(table, data.model_dump())


def _get(table):
    return lambda self, key: self._one(table, key)


def _update(table):
    return lambda self, key, data: self._update(table, key, data)


for _name in ("candidate", "role", "skill", "institution", "batch"):
    _table = getattr(t, _name)
    setattr(JourneyService, "get_" + _name, _get(_table))
    if not hasattr(JourneyService, "create_" + _name):
        setattr(JourneyService, "create_" + _name, _create(_table))
    setattr(JourneyService, "update_" + _name, _update(_table))


def get_journey_service(db: Session = Depends(get_db)) -> JourneyService:
    return JourneyService(db)
