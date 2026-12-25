"""Signed server-to-server API for the PluginLive portals (student portal, institute portal).

PluginLive (admin-node) authenticates the person and the institute; this app trusts only the
HMAC-signed envelope from backend.automation.api.signed_payload and acts for the email or
institute id it names. No browser ever calls these routes.
"""

import hashlib
import json
import os
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app.core import get_session_factory
from backend.app.services import JourneyService
from backend.automation.api import AutomationRequest, signed_payload
from backend.journey import lms
from backend.journey.orchestration import enqueue
from backend.journey.portal_data import (
    INTERESTS, OVERRIDES, candidate_by_email, ensure_institution, global_config, institution_row,
)
from db import schema_v1 as t
from db.schema_v10 import portal_candidate, portal_institution

router = APIRouter(prefix="/portal", tags=["PluginLive portal"])
Email = Field(min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
Ref = Field(min_length=1, max_length=64)
EVENT_LABELS = {
    "candidate.registered": "Started Job Readiness",
    "psychometric.submitted": "Behaviour assessment scored",
    "role.selected": "Role selected",
    "jd.scored": "Role-based test scored",
    "learning.assign": "Learning plan assigned",
    "learning.completed": "Learning plan completed",
    "retry.requested": "New attempt started",
    "interview.assign": "AI interviews assigned",
    "interview.scored": "AI interview scored",
    "readiness.requested": "Readiness updated",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Who(Strict):
    email: str = Email


class Start(Who):
    name: str = Field(min_length=1, max_length=255)
    phone: str | None = Field(default=None, max_length=20)
    institute_ref: str = Ref
    institute_name: str = Field(min_length=1, max_length=255)
    interests: list[Literal[INTERESTS]] = Field(default_factory=list, max_length=3)


class Role(Who):
    role_id: UUID


class Launch(Who):
    item_id: UUID


class Audience(Strict):
    all_students: bool = True
    departments: list[str] = Field(default_factory=list, max_length=500)


class SettingsUpdate(Strict):
    audience: Audience
    jd_pass: float = Field(gt=0, le=100)
    int_pass: float = Field(gt=0, le=100)
    max_cycles: int = Field(ge=1, le=5)
    cooloff_days: int = Field(ge=0, le=30)


class Institute(Strict):
    institute_ref: str = Ref
    institute_name: str | None = Field(default=None, max_length=255)
    update: SettingsUpdate | None = None


class Students(Strict):
    institute_ref: str = Ref
    limit: int = Field(default=50, ge=1, le=200)
    after_id: UUID | None = None


def parse(payload: AutomationRequest, event: str, model):
    if payload.event != event or payload.journey_id is not None:
        raise HTTPException(422, f"Expected {event} with a null journey_id")
    try:
        return model.model_validate(payload.data)
    except ValidationError:
        raise HTTPException(422, "Invalid portal request data") from None


def reply(content):
    return JSONResponse(content=jsonable_encoder(content), headers={"Cache-Control": "no-store"})


def journey_of(db, email, lock=False):
    candidate_id = candidate_by_email(db, email)
    if candidate_id is None:
        return None, None
    stmt = sa.select(t.journey).where(t.journey.c.candidate_id == candidate_id)
    if lock:
        stmt = stmt.with_for_update()
    return candidate_id, db.execute(stmt).mappings().first()


def effective_settings(db, institution_id, role_id=None):
    cfg = global_config(db, role_id)
    row = db.execute(
        sa.select(portal_institution).where(portal_institution.c.institution_id == institution_id)
    ).mappings().first() if institution_id else None
    values = {name: getattr(cfg, name) for name in OVERRIDES}
    values.update({k: row[k] for k in OVERRIDES if row and row[k] is not None})
    return dict(
        jd_pass=float(values["jd_pass"]), int_pass=float(values["int_pass"]),
        max_cycles=int(values["max_cycles"]), cooloff_days=int(values["cooloff_days"]),
        completion_pct=float(cfg.completion_pct),
        audience=(row["audience"] if row else None) or {"all_students": True, "departments": []},
    )


def institution_of(db, candidate_id):
    return db.scalar(
        sa.select(t.batch.c.institution_id)
        .select_from(t.candidate.join(t.batch))
        .where(t.candidate.c.id == candidate_id)
    )


def open_matches(db, candidate_id, limit=5):
    """The candidate's best matched jobs that are still open (same rule as matching)."""
    from db.schema_v5 import job_detail

    open_now = sa.or_(
        job_detail.c.job_id.is_(None),
        sa.and_(
            job_detail.c.active,
            sa.or_(job_detail.c.expires_at.is_(None), job_detail.c.expires_at > t.now()),
        ),
    )
    rows = db.execute(
        sa.select(
            t.job_match.c.id, t.job_match.c.score, t.job_match.c.reason,
            t.job_posting.c.title, t.job_posting.c.company, t.job_posting.c.location,
            t.job_posting.c.url,
        )
        .select_from(
            t.job_match.join(t.job_posting).outerjoin(job_detail, job_detail.c.job_id == t.job_posting.c.id)
        )
        .where(t.job_match.c.candidate_id == candidate_id, open_now)
        .order_by(t.job_match.c.score.desc(), t.job_match.c.id)
        .limit(limit)
    ).mappings()
    return [dict(r) for r in rows]


@router.post("/students/view")
def view(payload: AutomationRequest = Depends(signed_payload)):
    who = parse(payload, "portal.view", Who)
    from backend.journey.candidate import read_model

    with get_session_factory()() as db:
        candidate_id, j = journey_of(db, who.email)
        if j is None:
            return reply(dict(started=False))
        model = read_model(db, candidate_id)
        model.pop("profile", None)
        model.pop("notifications", None)
        events = db.execute(
            sa.select(t.event_log.c.event_type, t.event_log.c.created_at)
            .where(t.event_log.c.journey_id == j["id"])
            .order_by(t.event_log.c.created_at.desc())
            .limit(100)
        ).all()
        model.update(
            started=True,
            jobs=open_matches(db, candidate_id),
            settings=effective_settings(db, institution_of(db, candidate_id), j["target_role_id"]),
            timeline=[
                dict(at=at, label=EVENT_LABELS[kind]) for kind, at in events if kind in EVENT_LABELS
            ],
        )
        return reply(model)


@router.post("/students/start")
def start(payload: AutomationRequest = Depends(signed_payload)):
    value = parse(payload, "portal.start", Start)
    with get_session_factory().begin() as db:
        _, batch_id = ensure_institution(db, value.institute_ref, value.institute_name)
        candidate_id, j = journey_of(db, value.email, True)
        service = JourneyService(db)
        if candidate_id is None:
            from backend.app.schemas import CandidateCreate

            candidate_id = service.create_candidate(CandidateCreate(
                batch_id=batch_id, name=value.name, email=value.email.strip().lower(), phone=value.phone,
            ))["id"]
        if db.scalar(sa.select(t.candidate.c.consent_at).where(t.candidate.c.id == candidate_id)) is None:
            # Starting in the portal is the student's consent to the journey.
            db.execute(t.candidate.update().where(t.candidate.c.id == candidate_id).values(consent_at=t.now()))
        if db.scalar(sa.select(portal_candidate.c.candidate_id).where(portal_candidate.c.candidate_id == candidate_id)):
            db.execute(portal_candidate.update().where(portal_candidate.c.candidate_id == candidate_id)
                       .values(interests=list(value.interests)))
        else:
            db.execute(portal_candidate.insert().values(candidate_id=candidate_id, interests=list(value.interests),
                                                        started_at=t.now()))
        created = j is None
        if created:
            from backend.app.schemas import JourneyCreate

            j = service.create_journey(JourneyCreate(candidate_id=candidate_id))
        # created tells the caller "added now" from "already added" (both can still be REGISTERED).
        return reply(dict(journey_id=j["id"], state=j["state"], created=created))


@router.post("/students/role")
def select_role(payload: AutomationRequest = Depends(signed_payload)):
    value = parse(payload, "portal.role", Role)
    with get_session_factory().begin() as db:
        _, j = journey_of(db, value.email, True)
        if j is None:
            raise HTTPException(404, "Journey not found")
        if j["state"] != "PSYCHOMETRIC_DONE":
            raise HTTPException(409, "A role can be chosen only after the Behaviour assessment")
        event_id = enqueue(db, "WF-03", "role.selected", j["id"], {"role_id": str(value.role_id)},
                           f"candidate-role:{j['id']}:{value.role_id}")
    return reply(dict(event_id=event_id))


@router.post("/students/learning-launch")
def launch(payload: AutomationRequest = Depends(signed_payload)):
    value = parse(payload, "portal.learning-launch", Launch)
    with get_session_factory()() as db:
        candidate_id, j = journey_of(db, value.email)
        if j is None:
            raise HTTPException(404, "Journey not found")
        content_url = db.scalar(
            sa.select(t.learning_module.c.content_url)
            .select_from(t.learning_plan_item.join(t.learning_plan).join(t.learning_module))
            .where(t.learning_plan_item.c.id == value.item_id, t.learning_plan.c.journey_id == j["id"])
        )
        module_id = lms.module_id(content_url)
        if not module_id:
            raise HTTPException(404, "LMS V1 learning module not found")
        try:
            url = lms.launch_url(db, candidate_id, module_id)
        except lms.LmsError as exc:
            if exc.user_facing:
                raise HTTPException(409, exc.message) from None
            raise HTTPException(502, "LMS V1 is not reachable right now. Please try again.") from None
        db.commit()
    return reply(dict(url=url))


def test_actions_enabled():
    """Testing shortcuts (DEV/UAT only): PORTAL_TEST_ACTIONS=true. Never set on PROD."""
    return os.getenv("PORTAL_TEST_ACTIONS", "").strip().lower() == "true"


@router.post("/students/learning-complete")
def complete_learning_item(payload: AutomationRequest = Depends(signed_payload)):
    """Testing shortcut: mark one lesson of the open learning plan 100% with the quiz passed.

    Goes through the normal WF-09 learning.completed path, so the completion rule and the automatic
    new attempt behave exactly as when LMS V1 reports the progress.
    """
    if not test_actions_enabled():
        raise HTTPException(403, "Testing actions are switched off")
    value = parse(payload, "portal.learning-complete", Launch)
    with get_session_factory().begin() as db:
        _, j = journey_of(db, value.email, True)
        if j is None:
            raise HTTPException(404, "Journey not found")
        plan = db.execute(
            sa.select(t.learning_plan)
            .select_from(t.learning_plan_item.join(t.learning_plan))
            .where(t.learning_plan_item.c.id == value.item_id, t.learning_plan.c.journey_id == j["id"])
        ).mappings().first()
        if plan is None:
            raise HTTPException(404, "Learning module not found")
        if plan["status"] not in ("ASSIGNED", "IN_PROGRESS") or j["state"] != "LEARNING_" + plan["track"]:
            raise HTTPException(409, "This learning plan is not open")
        progress = [
            dict(item_id=str(i["id"]), progress_pct=100.0 if i["id"] == value.item_id else float(i["progress_pct"]))
            for i in lms.plan_items(db, plan["id"])
        ]
        data = dict(plan_id=str(plan["id"]), progress=progress, quiz_passed=True)
        # Keyed by content: a repeated click is the same event; a click after other progress is a new one.
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]
        event_id = enqueue(db, "WF-09", "learning.completed", j["id"], data, f"portal-learning-complete:{digest}")
    return reply(dict(event_id=event_id))


@router.post("/institutions/settings")
def settings(payload: AutomationRequest = Depends(signed_payload)):
    value = parse(payload, "portal.settings", Institute)
    with get_session_factory().begin() as db:
        row = institution_row(db, value.institute_ref)
        if value.update is not None:
            if row is None:
                if not value.institute_name:
                    raise HTTPException(422, "institute_name is required for a new institute")
                ensure_institution(db, value.institute_ref, value.institute_name)
            update = value.update
            db.execute(portal_institution.update()
                       .where(portal_institution.c.external_ref == value.institute_ref)
                       .values(audience=update.audience.model_dump(), jd_pass=update.jd_pass,
                               int_pass=update.int_pass, max_cycles=update.max_cycles,
                               cooloff_days=update.cooloff_days, updated_at=t.now()))
            row = institution_row(db, value.institute_ref)
        return reply(effective_settings(db, row["institution_id"] if row else None))


@router.post("/institutions/students")
def students(payload: AutomationRequest = Depends(signed_payload)):
    value = parse(payload, "portal.students", Students)
    with get_session_factory()() as db:
        row = institution_row(db, value.institute_ref)
        if row is None:
            return reply(dict(items=[], next_after_id=None))
        def latest(column):
            return (
                sa.select(column)
                .where(t.readiness_snapshot.c.journey_id == t.journey.c.id)
                .order_by(t.readiness_snapshot.c.created_at.desc())
                .limit(1)
                .scalar_subquery()
            )

        stmt = (
            sa.select(t.journey.c.id, t.journey.c.candidate_id, t.journey.c.state, t.journey.c.updated_at,
                      t.role.c.name.label("role"), latest(t.readiness_snapshot.c.ri).label("ri"),
                      latest(t.readiness_snapshot.c.band).label("band"))
            .select_from(t.journey.join(t.candidate).join(t.batch)
                         .outerjoin(t.role, t.role.c.id == t.journey.c.target_role_id))
            .where(t.batch.c.institution_id == row["institution_id"])
        )
        if value.after_id:
            stmt = stmt.where(t.journey.c.id > value.after_id)
        rows = db.execute(stmt.order_by(t.journey.c.id).limit(value.limit)).mappings().all()
        service = JourneyService(db)
        people = {r["candidate_id"]: service.get_candidate(r["candidate_id"]) for r in rows}
        items = [
            dict(
                email=people[r["candidate_id"]]["email"], name=people[r["candidate_id"]]["name"],
                state=r["state"], role=r["role"], ri=float(r["ri"]) if r["ri"] is not None else None,
                band=r["band"], job_ready=r["state"] in ("ROLE_FIT", "JOB_MATCHING"), updated_at=r["updated_at"],
            )
            for r in rows
        ]
    return reply(dict(items=items, next_after_id=str(rows[-1]["id"]) if len(rows) == value.limit else None))
