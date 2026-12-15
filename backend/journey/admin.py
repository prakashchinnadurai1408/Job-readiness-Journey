"""Validated administration; secrets and assessment answer keys stay server-side."""

from dataclasses import asdict
from typing import Literal
from uuid import UUID, uuid4
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend.ai.admin import admin_identity
from backend.app.core import get_db
from backend.app.rules import RulesConfig
from backend.app.services import JourneyService
from backend.journey.auth import password_hash, principal
from backend.governance.crypto import email_lookup, seal_text
from db.schema_v9 import account_private
from backend.journey.orchestration import enqueue
from db import schema_v1 as t
from db.schema_v8 import account, role_profile, question, mentor_release

router = APIRouter(
    prefix="/admin/journey",
    tags=["journey administration"],
    dependencies=[Depends(admin_identity)],
)
staff_router = APIRouter(prefix="/staff", tags=["institution analytics"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class User(Strict):
    email: str = Field(
        min_length=3, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    )
    password: str = Field(min_length=12, max_length=128)
    role: Literal["candidate", "tpo", "mentor"]
    candidate_id: UUID | None = None
    institution_id: UUID | None = None
    active: bool = True

    @model_validator(mode="after")
    def scope(self):
        if (self.role == "candidate") != (self.candidate_id is not None):
            raise ValueError("Candidates require candidate_id; staff must not have one")
        if self.role != "candidate" and self.institution_id is None:
            raise ValueError("Staff requires institution_id")
        return self


@router.post("/accounts")
def save_user(value: User, db=Depends(get_db)):
    service = JourneyService(db)
    if value.candidate_id:
        candidate = service.get_candidate(value.candidate_id)
        batch = service.get_batch(candidate["batch_id"])
        institution_id = batch["institution_id"]
        if value.email.strip().casefold() != (candidate["email"] or "").casefold():
            raise HTTPException(422, "Account email must match candidate email")
    else:
        service.get_institution(value.institution_id)
        institution_id = value.institution_id
    email = email_lookup(value.email)
    existing = (
        db.execute(sa.select(account).where(account.c.email == email).with_for_update())
        .mappings()
        .first()
    )
    if existing and (
        existing["role"] != value.role or existing["candidate_id"] != value.candidate_id
    ):
        raise HTTPException(409, "An existing account cannot change identity or role")
    values = dict(
        email=email,
        password_hash=password_hash(value.password),
        role=value.role,
        candidate_id=value.candidate_id,
        institution_id=institution_id,
        active=value.active,
        version=existing["version"] + 1 if existing else 1,
        failures=0,
        locked_until=None,
    )
    key = existing["id"] if existing else uuid4()
    db.execute(
        account.update().where(account.c.id == key).values(**values)
        if existing
        else account.insert().values(id=key, **values)
    )
    private = db.scalar(
        sa.select(account_private.c.account_id).where(
            account_private.c.account_id == key
        )
    )
    db.execute(
        account_private.update()
        .where(account_private.c.account_id == key)
        .values(email_cipher=seal_text(value.email.strip().casefold()))
        if private
        else account_private.insert().values(
            account_id=key,
            email_cipher=seal_text(value.email.strip().casefold()),
            weekly_reports=False,
        )
    )
    service._log_event(
        None,
        "account.configured",
        "admin-api",
        {"account_id": str(key), "role": value.role},
    )
    return {"id": key, "role": value.role, "active": value.active}


@router.get("/thresholds")
def thresholds(role_id: UUID | None = None, db=Depends(get_db)):
    condition = (
        t.config_threshold.c.role_id == role_id
        if role_id
        else t.config_threshold.c.role_id.is_(None)
    )
    row = db.execute(sa.select(t.config_threshold).where(condition)).mappings().first()
    return {
        key: row[key] if row else value for key, value in asdict(RulesConfig()).items()
    }


@router.put("/thresholds")
def save_thresholds(value: dict, role_id: UUID | None = None, db=Depends(get_db)):
    try:
        cfg = RulesConfig(**value)
    except (TypeError, ValueError):
        raise HTTPException(422, "Invalid rule configuration") from None
    if role_id:
        JourneyService(db).get_role(role_id)
    condition = (
        t.config_threshold.c.role_id == role_id
        if role_id
        else t.config_threshold.c.role_id.is_(None)
    )
    existing = db.scalar(sa.select(t.config_threshold.c.id).where(condition))
    if existing:
        db.execute(
            t.config_threshold.update()
            .where(t.config_threshold.c.id == existing)
            .values(**asdict(cfg))
        )
    else:
        db.execute(
            t.config_threshold.insert().values(
                id=uuid4(), role_id=role_id, **asdict(cfg)
            )
        )
    JourneyService(db)._log_event(
        None,
        "thresholds.updated",
        "admin-api",
        {
            "role_id": str(role_id) if role_id else None,
            "configuration": {k: float(v) for k, v in asdict(cfg).items()},
        },
    )
    return asdict(cfg)


class Profile(Strict):
    trait_weights: dict[str, float] = {}
    rubric_skills: dict[str, list[UUID]] = {}
    jd_text: str = Field(default="", max_length=3000)


@router.put("/roles/{role_id}/profile")
def save_profile(role_id: UUID, value: Profile, db=Depends(get_db)):
    service = JourneyService(db)
    service.get_role(role_id)
    if any(not 0 < v <= 100 for v in value.trait_weights.values()):
        raise HTTPException(422, "Trait weights must be positive and at most 100")
    allowed = {"knowledge", "problem_solving", "communication", "STAR", "presence"}
    if not set(value.rubric_skills) <= allowed:
        raise HTTPException(422, "Unknown interview dimension")
    for skills in value.rubric_skills.values():
        for skill in skills:
            service.get_skill(skill)
    values = value.model_dump(mode="json")
    existing = db.scalar(
        sa.select(role_profile.c.role_id).where(role_profile.c.role_id == role_id)
    )
    db.execute(
        role_profile.update().where(role_profile.c.role_id == role_id).values(**values)
        if existing
        else role_profile.insert().values(role_id=role_id, **values)
    )
    service._log_event(
        None, "role.profile.updated", "admin-api", {"role_id": str(role_id)}
    )
    return values


class Definition(Strict):
    role_id: UUID
    seq: Literal[1, 2]
    title: str = Field(min_length=1, max_length=200)
    duration_min: int = Field(ge=1, le=180)
    question_bank_id: str = Field(min_length=1, max_length=200)


@router.put("/jd-definitions")
def save_definition(value: Definition, db=Depends(get_db)):
    JourneyService(db).get_role(value.role_id)
    existing = db.scalar(
        sa.select(t.jd_assessment_def.c.id).where(
            t.jd_assessment_def.c.role_id == value.role_id,
            t.jd_assessment_def.c.seq == value.seq,
        )
    )
    key = existing or uuid4()
    db.execute(
        t.jd_assessment_def.update()
        .where(t.jd_assessment_def.c.id == key)
        .values(**value.model_dump())
        if existing
        else t.jd_assessment_def.insert().values(id=key, **value.model_dump())
    )
    return {"id": key, **value.model_dump()}


class Question(Strict):
    kind: Literal["PSYCHOMETRIC", "JD", "QUIZ"]
    bank_id: str = Field(min_length=1, max_length=200)
    skill_id: UUID | None = None
    dimension: str | None = Field(default=None, max_length=200)
    prompt: str = Field(min_length=1, max_length=4000)
    options: list[str] = Field(min_length=2, max_length=10)
    answer: dict[str, float] | int
    weight: float = Field(gt=0, le=100)
    active: bool = True

    @model_validator(mode="after")
    def answer_key(self):
        if any(not s.strip() or len(s) > 1000 for s in self.options):
            raise ValueError("Options must be nonempty and bounded")
        if self.kind == "PSYCHOMETRIC":
            if not self.dimension or not self.dimension.startswith(
                ("traits.", "aptitude.", "interests.", "work_style.")
            ):
                raise ValueError("Psychometric questions require a grouped dimension")
            if not isinstance(self.answer, dict) or set(self.answer) != {
                str(i) for i in range(len(self.options))
            }:
                raise ValueError("Each option needs a score")
            if any(not 0 <= v <= 100 for v in self.answer.values()):
                raise ValueError("Option scores must be 0 to 100")
        elif type(self.answer) is not int or not 0 <= self.answer < len(self.options):
            raise ValueError("Answer must be an option index")
        if self.kind == "JD" and self.skill_id is None:
            raise ValueError("JD questions require a skill")
        return self


@router.post("/questions")
def add_question(value: Question, db=Depends(get_db)):
    if value.skill_id:
        JourneyService(db).get_skill(value.skill_id)
    key = uuid4()
    db.execute(question.insert().values(id=key, **value.model_dump()))
    return {"id": key}


class Active(Strict):
    active: bool


@router.patch("/questions/{key}")
def question_status(key: UUID, value: Active, db=Depends(get_db)):
    JourneyService(db)._one(question, key)
    db.execute(
        question.update().where(question.c.id == key).values(active=value.active)
    )
    return {"id": key, "active": value.active}


@router.get("/catalogue")
def catalogue(db=Depends(get_db)):
    return {
        name: [dict(r) for r in db.execute(sa.select(table).limit(1000)).mappings()]
        for name, table in (
            ("roles", t.role),
            ("skills", t.skill),
            ("definitions", t.jd_assessment_def),
            ("modules", t.learning_module),
            ("questions", question),
            ("profiles", role_profile),
        )
    }


class Module(Strict):
    role_id: UUID
    skill_id: UUID
    title: str = Field(min_length=1, max_length=255)
    hours: float = Field(gt=0, le=1000)
    level: str = Field(max_length=100)
    content_url: str = Field(pattern=r"^https://", max_length=2048)
    track: Literal["A", "B", "BOTH"]


@router.post("/modules")
def add_module(value: Module, db=Depends(get_db)):
    service = JourneyService(db)
    service.get_role(value.role_id)
    service.get_skill(value.skill_id)
    return service._insert(t.learning_module, value.model_dump())


@router.put("/modules/{key}")
def update_module(key: UUID, value: Module, db=Depends(get_db)):
    service = JourneyService(db)
    service._one(t.learning_module, key)
    service.get_role(value.role_id)
    service.get_skill(value.skill_id)
    return service._update(t.learning_module, key, value)


class Release(Strict):
    reason: str = Field(min_length=10, max_length=2000)


class RoleChange(Release):
    journey_id: UUID
    role_id: UUID


@router.post("/role-changes")
def change_role(value: RoleChange, db=Depends(get_db)):
    service = JourneyService(db)
    j = (
        db.execute(
            sa.select(t.journey)
            .where(t.journey.c.id == value.journey_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if not j:
        raise HTTPException(404, "Journey not found")
    role = service.get_role(value.role_id)
    scored = db.scalar(
        sa.select(t.stage_attempt.c.id)
        .where(
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.avg_score.is_not(None),
        )
        .limit(1)
    )
    partial = db.scalar(
        sa.select(t.assessment_attempt.c.id)
        .join(t.stage_attempt)
        .where(t.stage_attempt.c.journey_id == j["id"])
        .limit(1)
    )
    if (
        j["state"] not in ("PSYCHOMETRIC_DONE", "ROLE_SELECTED", "JD_ASSESSMENT")
        or scored
        or partial
    ):
        raise HTTPException(
            409,
            "Role changes are permitted before the first JD score; assessed journeys retain their role history",
        )
    if not role["active"] or j["target_role_id"] == value.role_id:
        raise HTTPException(409, "Choose a different active role")
    cycle = (
        db.scalar(
            sa.select(sa.func.max(t.stage_attempt.c.cycle_no)).where(
                t.stage_attempt.c.journey_id == j["id"], t.stage_attempt.c.stage == "JD"
            )
        )
        or 0
    ) + 1
    db.execute(
        t.stage_attempt.update()
        .where(
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.closed_at.is_(None),
        )
        .values(closed_at=t.now())
    )
    db.execute(
        t.journey.update()
        .where(t.journey.c.id == j["id"])
        .values(
            target_role_id=value.role_id,
            state="JD_ASSESSMENT",
            current_cycle=cycle,
            updated_at=t.now(),
        )
    )
    stage = service._insert(
        t.stage_attempt,
        dict(journey_id=j["id"], stage="JD", cycle_no=cycle, started_at=t.now()),
    )
    psych_ids = sa.select(t.psychometric_result.c.id).where(
        t.psychometric_result.c.candidate_id == j["candidate_id"]
    )
    db.execute(
        t.role_recommendation.update()
        .where(t.role_recommendation.c.psychometric_id.in_(psych_ids))
        .values(selected=t.role_recommendation.c.role_id == value.role_id)
    )
    service._log_event(
        j["id"],
        "role.changed",
        "admin-api",
        dict(
            previous_role=str(j["target_role_id"]),
            role_id=str(value.role_id),
            reason=value.reason,
            stage_attempt_id=str(stage["id"]),
        ),
    )
    if j["state"] != "JD_ASSESSMENT":
        service._log_event(
            j["id"],
            "state.transitioned",
            "admin-api",
            {"from": j["state"], "to": "JD_ASSESSMENT", "reason": value.reason},
        )
    return {"stage_attempt_id": stage["id"], "role_id": value.role_id}


@router.get("/mentor-flags")
def flags(db=Depends(get_db)):
    return [
        dict(r)
        for r in db.execute(
            sa.select(t.mentor_flag)
            .where(t.mentor_flag.c.resolved_at.is_(None))
            .order_by(t.mentor_flag.c.raised_at)
            .limit(200)
        ).mappings()
    ]


@router.post("/mentor-flags/{flag_id}/release")
def release(flag_id: UUID, value: Release, db=Depends(get_db)):
    service = JourneyService(db)
    flag = service._one(t.mentor_flag, flag_id)
    if flag["resolved_at"]:
        raise HTTPException(409, "Flag already resolved")
    attempt = (
        db.execute(
            sa.select(t.stage_attempt)
            .where(
                t.stage_attempt.c.journey_id == flag["journey_id"],
                t.stage_attempt.c.closed_at.is_not(None),
            )
            .order_by(t.stage_attempt.c.closed_at.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if not attempt:
        raise HTTPException(409, "No failed attempt")
    db.execute(
        mentor_release.insert().values(
            stage_attempt_id=attempt["id"], reason=value.reason, actor="admin-api"
        )
    )
    state = "LEARNING_A" if attempt["stage"] == "JD" else "LEARNING_B"
    db.execute(
        t.journey.update()
        .where(t.journey.c.id == flag["journey_id"])
        .values(state=state, updated_at=t.now())
    )
    db.execute(
        t.mentor_flag.update()
        .where(t.mentor_flag.c.id == flag_id)
        .values(resolved_at=t.now(), owner="admin-api")
    )
    service._log_event(
        flag["journey_id"],
        "mentor.released",
        "admin-api",
        {"reason": value.reason, "stage_attempt_id": str(attempt["id"])},
    )
    enqueue(
        db,
        "WF-05" if attempt["stage"] == "JD" else "WF-08",
        "learning.assign",
        flag["journey_id"],
        {},
        "mentor:" + str(flag_id),
    )
    return {"state": state}


@staff_router.get("/dashboard")
def staff_dashboard(user=Depends(principal), db=Depends(get_db)):
    if user["role"] not in ("tpo", "mentor") or not user["institution_id"]:
        raise HTTPException(403, "Institution staff access required")
    service = JourneyService(db)
    filters = (user["institution_id"], None, None)
    return dict(
        funnel=service.get_funnel_metrics(*filters),
        readiness=service.get_readiness_cohorts(*filters),
        skill_gaps=service.get_skill_gaps(*filters),
        learning=service.get_learning_effectiveness(*filters),
        journeys=[
            {"id": r["id"], "state": r["state"], "ri_latest": r["ri_latest"]}
            for r in service._cohort(*filters)
        ],
    )
