"""Human score reviews preserve original AI evidence and recalculate downstream gates."""

from decimal import Decimal
from uuid import uuid4
import sqlalchemy as sa
from fastapi import HTTPException
from backend.app.rules import RulesConfig, interview_gate
from backend.governance.crypto import seal_text, seal_json
from backend.journey.orchestration import enqueue
from db import schema_v1 as t
from db.schema_v9 import review, override, learning_revision

WEIGHTS = {
    "knowledge": Decimal(".30"),
    "problem_solving": Decimal(".25"),
    "communication": Decimal(".20"),
    "STAR": Decimal(".15"),
    "presence": Decimal(".10"),
}


def held(db, journey_id):
    return (
        db.scalar(
            sa.select(review.c.id)
            .where(review.c.journey_id == journey_id, review.c.status == "pending")
            .limit(1)
        )
        is not None
    )


def effective(db, attempt_id):
    rows = []
    for row in db.execute(
        sa.select(t.interview_attempt)
        .where(t.interview_attempt.c.stage_attempt_id == attempt_id)
        .order_by(t.interview_attempt.c.seq)
    ).mappings():
        human = (
            db.execute(
                sa.select(override)
                .where(override.c.interview_id == row["id"])
                .order_by(override.c.created_at.desc(), override.c.id.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        rows.append(
            dict(
                row,
                effective_score=human["score"] if human else row["overall_score"],
                human_review_id=str(human["review_id"]) if human else None,
            )
        )
    return rows


def request_review(db, candidate_id, interview_id, reason):
    j = (
        db.execute(
            sa.select(t.journey)
            .where(t.journey.c.candidate_id == candidate_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    row = (
        db.execute(
            sa.select(t.interview_attempt)
            .join(t.stage_attempt)
            .where(
                t.interview_attempt.c.id == interview_id,
                t.stage_attempt.c.journey_id == j["id"],
            )
        )
        .mappings()
        .first()
        if j
        else None
    )
    if not row:
        raise HTTPException(404, "Interview not found")
    latest = db.scalar(
        sa.select(t.stage_attempt.c.id)
        .where(
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.stage == "INTERVIEW",
        )
        .order_by(t.stage_attempt.c.cycle_no.desc())
        .limit(1)
    )
    if latest != row["stage_attempt_id"]:
        raise HTTPException(409, "Only the current interview cycle can be disputed")
    closed = db.scalar(
        sa.select(t.stage_attempt.c.closed_at).where(t.stage_attempt.c.id == latest)
    )
    if closed is None:
        raise HTTPException(
            409, "Complete both interviews before requesting a score review"
        )
    existing = db.scalar(
        sa.select(review.c.id).where(
            review.c.interview_id == interview_id, review.c.status == "pending"
        )
    )
    if existing:
        return {"id": existing, "status": "pending"}
    if held(db, j["id"]):
        raise HTTPException(
            409, "Resolve the existing score review before opening another"
        )
    key = uuid4()
    db.execute(
        review.insert().values(
            id=key,
            candidate_id=candidate_id,
            journey_id=j["id"],
            interview_id=interview_id,
            reason=seal_text(reason),
            status="pending",
        )
    )
    db.execute(
        t.event_log.insert().values(
            journey_id=j["id"],
            event_type="review.requested",
            actor="candidate",
            payload={"review_id": str(key), "interview_id": str(interview_id)},
        )
    )
    return {"id": key, "status": "pending"}


def resolve(db, key, actor, decision, reason, dimensions=None, institution_id=None):
    r = (
        db.execute(sa.select(review).where(review.c.id == key).with_for_update())
        .mappings()
        .first()
    )
    if not r:
        raise HTTPException(404, "Review not found")
    j = (
        db.execute(
            sa.select(t.journey)
            .where(t.journey.c.id == r["journey_id"])
            .with_for_update()
        )
        .mappings()
        .one()
    )
    if institution_id:
        allowed = db.scalar(
            sa.select(t.candidate.c.id)
            .join(t.batch)
            .where(
                t.candidate.c.id == r["candidate_id"],
                t.batch.c.institution_id == institution_id,
            )
        )
        if not allowed:
            raise HTTPException(404, "Review not found")
    if r["status"] != "pending":
        raise HTTPException(409, "Review already resolved")
    target = (
        db.execute(
            sa.select(t.interview_attempt).where(
                t.interview_attempt.c.id == r["interview_id"]
            )
        )
        .mappings()
        .one()
    )
    stage = (
        db.execute(
            sa.select(t.stage_attempt).where(
                t.stage_attempt.c.id == target["stage_attempt_id"]
            )
        )
        .mappings()
        .one()
    )
    latest = db.scalar(
        sa.select(t.stage_attempt.c.id)
        .where(
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.stage == "INTERVIEW",
        )
        .order_by(t.stage_attempt.c.cycle_no.desc())
        .limit(1)
    )
    if latest != stage["id"]:
        raise HTTPException(
            409, "Journey advanced; reconcile the review before changing scores"
        )
    if decision == "approved":
        if (
            not isinstance(dimensions, dict)
            or set(dimensions) != set(WEIGHTS)
            or any(
                type(v) not in (int, float) or not 0 <= v <= 100
                for v in dimensions.values()
            )
        ):
            raise HTTPException(422, "Provide all five rubric dimensions from 0 to 100")
        score = sum(
            Decimal(str(dimensions[k])) * w for k, w in WEIGHTS.items()
        ).quantize(Decimal(".001"))
        db.execute(
            override.insert().values(
                review_id=key,
                interview_id=target["id"],
                score=score,
                dimensions=seal_json(dimensions),
                reason=seal_text(reason),
                actor=actor,
            )
        )
    db.execute(
        review.update()
        .where(review.c.id == key)
        .values(
            status=decision,
            resolution=seal_text(reason),
            reviewer=actor,
            resolved_at=t.now(),
        )
    )
    # Resolve the current hold before progression resumes.
    if stage["closed_at"] and not held(db, j["id"]):
        values = effective(db, stage["id"])
        if len(values) != 2:
            raise HTTPException(409, "Interview cycle is incomplete")
        config = (
            RulesConfig(**stage["config_used"])
            if stage["config_used"]
            else RulesConfig()
        )
        gate = interview_gate(*(v["effective_score"] for v in values), config)
        target_state = gate["decision"]
        db.execute(
            t.stage_attempt.update()
            .where(t.stage_attempt.c.id == stage["id"])
            .values(avg_score=gate["avg"], decision=gate["decision"])
        )
        db.execute(
            t.journey.update()
            .where(t.journey.c.id == j["id"])
            .values(state=target_state, updated_at=t.now())
        )
        if decision == "approved":
            plan = (
                db.execute(
                    sa.select(t.learning_plan).where(
                        t.learning_plan.c.stage_attempt_id == stage["id"]
                    )
                )
                .mappings()
                .first()
            )
            if plan and target_state == "LEARNING_B":
                items = [
                    dict(v)
                    for v in db.execute(
                        sa.select(t.learning_plan_item).where(
                            t.learning_plan_item.c.plan_id == plan["id"]
                        )
                    ).mappings()
                ]
                db.execute(
                    learning_revision.insert().values(
                        plan_id=plan["id"],
                        review_id=key,
                        previous=seal_json(dict(plan=dict(plan), items=items)),
                    )
                )
                db.execute(
                    t.learning_plan_item.delete().where(
                        t.learning_plan_item.c.plan_id == plan["id"]
                    )
                )
                db.execute(
                    t.learning_plan.update()
                    .where(t.learning_plan.c.id == plan["id"])
                    .values(status="REGENERATE")
                )
            elif plan:
                db.execute(
                    t.learning_plan.update()
                    .where(t.learning_plan.c.id == plan["id"])
                    .values(status="SUPERSEDED")
                )
        db.execute(
            t.event_log.insert().values(
                journey_id=j["id"],
                event_type="state.transitioned",
                actor=actor,
                payload={
                    "from": j["state"],
                    "to": target_state,
                    "review_id": str(key),
                    "effective_average": gate["avg"],
                },
            )
        )
        enqueue(
            db,
            "WF-10",
            "readiness.requested",
            j["id"],
            {"narrative": True},
            f"review:{key}:readiness",
        )
        enqueue(
            db,
            "WF-11" if target_state == "ROLE_FIT" else "WF-08",
            "jobs.requested" if target_state == "ROLE_FIT" else "learning.assign",
            j["id"],
            {},
            f"review:{key}:next",
        )
    db.execute(
        t.event_log.insert().values(
            journey_id=j["id"],
            event_type="review." + decision,
            actor=actor,
            payload={"review_id": str(key), "interview_id": str(target["id"])},
        )
    )
    return {"id": key, "status": decision}
