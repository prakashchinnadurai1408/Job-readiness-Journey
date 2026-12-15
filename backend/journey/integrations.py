"""Signed integration callbacks enqueue work; providers never receive browser secrets."""

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from backend.app.core import get_session_factory
from backend.automation.api import AutomationRequest, signed_payload
from backend.events.api import representation
from backend.journey.orchestration import enqueue
from db.schema_v7 import event_inbox
from db.schema_v8 import integration_receipt
from db import schema_v1 as t
from db.schema_v4 import interview_assignment
from backend.app.services import JourneyService
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from uuid import UUID

router = APIRouter(prefix="/integrations", tags=["provider integration callbacks"])
MAPPINGS = {
    "psychometric": ("WF-02", {"psychometric.submitted"}),
    "jd-assessment": ("WF-04", {"jd.scored"}),
    "interview": ("WF-07", {"interview.scored"}),
    "lms": ("WF-09", {"learning.completed"}),
    "job-ranking": ("WF-11", {"jobs.ranked"}),
}


@router.post("/{provider_event}")
def callback(
    provider_event: str,
    request: Request,
    payload: AutomationRequest = Depends(signed_payload),
):
    mapping = MAPPINGS.get(provider_event)
    if not mapping or payload.event not in mapping[1] or payload.journey_id is None:
        raise HTTPException(422, "Unsupported integration callback")
    if (
        provider_event == "jd-assessment"
        and not {"question_set_id", "skill_scores"} <= payload.data.keys()
    ):
        raise HTTPException(
            422, "JD callbacks require a fresh question_set_id and skill_scores"
        )
    if (
        provider_event == "interview"
        and "transcript" not in payload.data
        and not {"dimensions", "rubric_version", "model_version"} <= payload.data.keys()
    ):
        raise HTTPException(
            422, "Interview callbacks require a transcript or versioned rubric evidence"
        )
    with get_session_factory().begin() as db:
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        claimed = db.execute(
            insert(integration_receipt)
            .values(
                request_id=request.state.automation_request_id,
                request_hash=request.state.automation_request_hash,
            )
            .on_conflict_do_nothing(index_elements=["request_id"])
        )
        receipt = (
            db.execute(
                sa.select(integration_receipt).where(
                    integration_receipt.c.request_id
                    == request.state.automation_request_id
                )
            )
            .mappings()
            .one()
        )
        if receipt["request_hash"] != request.state.automation_request_hash or (
            not claimed.rowcount and receipt["event_id"] is None
        ):
            raise HTTPException(
                409, "Callback request ID already used or requires reconciliation"
            )
        try:
            key = enqueue(
                db,
                mapping[0],
                payload.event,
                payload.journey_id,
                payload.data,
                "integration:" + request.state.automation_request_id,
            )
        except ValueError:
            raise HTTPException(
                409, "Callback request ID already used for different content"
            ) from None
        row = (
            db.execute(sa.select(event_inbox).where(event_inbox.c.id == key))
            .mappings()
            .one()
        )
        db.execute(
            integration_receipt.update()
            .where(
                integration_receipt.c.request_id == request.state.automation_request_id
            )
            .values(event_id=key)
        )
    return JSONResponse(
        status_code=202 if claimed.rowcount else 200,
        content=representation(row),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/assignments/poll")
def assignments(payload: AutomationRequest = Depends(signed_payload)):
    if (
        payload.event != "assignments.requested"
        or payload.journey_id is not None
        or set(payload.data) - {"limit", "after_id"}
    ):
        raise HTTPException(
            422, "Expected assignments.requested with optional limit and after_id"
        )
    limit = payload.data.get("limit", 100)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise HTTPException(422, "limit must be between 1 and 200")
    try:
        cursor = (
            UUID(payload.data["after_id"]) if payload.data.get("after_id") else None
        )
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid assignment cursor") from None
    with get_session_factory()() as db:
        stmt = sa.select(t.journey).where(
            t.journey.c.state.in_(
                (
                    "REGISTERED",
                    "JD_ASSESSMENT",
                    "AI_INTERVIEW",
                    "LEARNING_A",
                    "LEARNING_B",
                )
            )
        )
        if cursor:
            stmt = stmt.where(t.journey.c.id > cursor)
        rows = db.execute(stmt.order_by(t.journey.c.id).limit(limit)).mappings().all()
        items = []
        for row in rows:
            stage = (
                db.execute(
                    sa.select(t.stage_attempt)
                    .where(
                        t.stage_attempt.c.journey_id == row["id"],
                        t.stage_attempt.c.closed_at.is_(None),
                    )
                    .order_by(t.stage_attempt.c.cycle_no.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
            scripts = [
                dict(r)
                for r in db.execute(
                    sa.select(interview_assignment).where(
                        interview_assignment.c.stage_attempt_id == stage["id"]
                        if stage
                        else sa.false()
                    )
                ).mappings()
            ]
            definitions = [
                dict(r)
                for r in db.execute(
                    sa.select(t.jd_assessment_def).where(
                        t.jd_assessment_def.c.role_id == row["target_role_id"]
                    )
                ).mappings()
            ]
            items.append(
                dict(
                    journey_id=row["id"],
                    candidate_id=row["candidate_id"],
                    state=row["state"],
                    target_role_id=row["target_role_id"],
                    stage_attempt=dict(stage) if stage else None,
                    jd_definitions=definitions,
                    interviews=scripts,
                    learning=JourneyService(db).get_learning_plan(row["id"]),
                )
            )
    return JSONResponse(
        content=jsonable_encoder(
            {
                "items": items,
                "next_cursor": str(rows[-1]["id"]) if len(rows) == limit else None,
            }
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/job-ranking/context")
def ranking_context(payload: AutomationRequest = Depends(signed_payload)):
    if payload.event != "jobs.context" or payload.journey_id is None or payload.data:
        raise HTTPException(422, "Expected jobs.context with journey_id and empty data")
    from backend.automation.service import AutomationService
    from backend.automation.jobs import ranked
    from db.schema_v5 import candidate_preference
    from db.schema_v8 import role_profile

    with get_session_factory()() as db:
        service = AutomationService(db)
        service.j = service.one(t.journey, t.journey.c.id == payload.journey_id)
        if service.j["state"] not in ("ROLE_FIT", "JOB_MATCHING"):
            raise HTTPException(409, "Role Fit required for job ranking")
        role = service.one(t.role, t.role.c.id == service.j["target_role_id"])
        profile = (
            db.execute(
                sa.select(role_profile).where(role_profile.c.role_id == role["id"])
            )
            .mappings()
            .first()
        )
        preference = (
            db.execute(
                sa.select(candidate_preference).where(
                    candidate_preference.c.candidate_id == service.j["candidate_id"]
                )
            )
            .mappings()
            .first()
        )
        jobs = [
            {
                key: job[key]
                for key in ("id", "title", "company", "location", "skills", "url")
            }
            for job, _, _, _ in ranked(service, 50)
        ]
        result = dict(
            role=role["name"],
            skills=service.role_skills(role["id"]),
            jd_text=profile["jd_text"] if profile else "",
            preferences=(
                {k: v for k, v in preference.items() if k != "candidate_id"}
                if preference
                else {}
            ),
            jobs=jobs,
        )
    return JSONResponse(
        content=jsonable_encoder(result), headers={"Cache-Control": "no-store"}
    )


@router.post("/readiness/poll")
def readiness(payload: AutomationRequest = Depends(signed_payload)):
    """Latest readiness per journey for an external ATS (keyset-paged, no PII).

    Returns candidate_id (the caller maps it to its own person), state, target role,
    latest Readiness Index/band and when the journey last changed.
    """
    if (
        payload.event != "readiness.requested"
        or payload.journey_id is not None
        or set(payload.data) - {"limit", "after_id"}
    ):
        raise HTTPException(
            422, "Expected readiness.requested with optional limit and after_id"
        )
    limit = payload.data.get("limit", 100)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise HTTPException(422, "limit must be between 1 and 200")
    try:
        cursor = (
            UUID(payload.data["after_id"]) if payload.data.get("after_id") else None
        )
    except (ValueError, TypeError):
        raise HTTPException(422, "Invalid readiness cursor") from None
    with get_session_factory()() as db:
        stmt = sa.select(t.journey, t.role.c.name.label("role_name")).outerjoin(
            t.role, t.role.c.id == t.journey.c.target_role_id
        )
        if cursor:
            stmt = stmt.where(t.journey.c.id > cursor)
        rows = db.execute(stmt.order_by(t.journey.c.id).limit(limit)).mappings().all()
        items = []
        for row in rows:
            latest = (
                db.execute(
                    sa.select(t.readiness_snapshot)
                    .where(t.readiness_snapshot.c.journey_id == row["id"])
                    .order_by(t.readiness_snapshot.c.created_at.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
            items.append(
                dict(
                    journey_id=row["id"],
                    candidate_id=row["candidate_id"],
                    state=row["state"],
                    target_role_id=row["target_role_id"],
                    target_role=row["role_name"],
                    job_ready=row["state"] in ("ROLE_FIT", "JOB_MATCHING"),
                    ri=float(latest["ri"]) if latest else None,
                    band=latest["band"] if latest else None,
                    updated_at=row["updated_at"],
                )
            )
    return JSONResponse(
        content=jsonable_encoder(
            dict(items=items, next_after_id=str(rows[-1]["id"]) if len(rows) == limit else None)
        ),
        headers={"Cache-Control": "no-store"},
    )
