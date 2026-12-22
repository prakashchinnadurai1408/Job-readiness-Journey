"""Owned, resumable assessment delivery and the candidate journey read model."""

from collections import defaultdict
from datetime import timedelta, timezone
import json
import os
import secrets
from uuid import UUID, uuid4
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from backend.app.core import get_db
from backend.app.services import JourneyService
from backend.candidate.api import candidate_identity
from backend.journey.orchestration import enqueue
from backend.governance.crypto import open_text, seal_text, open_json
from db import schema_v1 as t
from db.schema_v4 import interview_assignment
from db.schema_v7 import event_inbox
from backend.journey.external import external_stages, is_external
from backend.journey import lms
from db.schema_v8 import (
    assessment_session as sessions,
    question,
    question_usage,
    interview_response,
    notification,
    role_profile,
)

router = APIRouter(prefix="/candidate/journey", tags=["candidate journey"])


def owned(db, candidate_id, lock=False):
    stmt = sa.select(t.journey).where(t.journey.c.candidate_id == candidate_id)
    if lock:
        stmt = stmt.with_for_update()
    row = db.execute(stmt).mappings().first()
    if row is None:
        raise HTTPException(404, "Journey not found")
    return dict(row)


def session(db, key, candidate_id, lock=False):
    stmt = sa.select(sessions).where(
        sessions.c.id == key, sessions.c.candidate_id == candidate_id
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.execute(stmt).mappings().first()
    if row is None:
        raise HTTPException(404, "Assessment session not found")
    return dict(row)


def public_session(row):
    row = dict(row)
    if row["expires_at"].tzinfo is None:
        row["expires_at"] = row["expires_at"].replace(tzinfo=timezone.utc)
    return {
        key: row[key]
        for key in (
            "id",
            "kind",
            "answers",
            "expires_at",
            "submitted_at",
            "event_id",
            "result",
        )
    } | {
        "questions": [
            {key: q[key] for key in ("id", "prompt", "options")} for q in row["items"]
        ]
    }


@router.get("")
def dashboard(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    return read_model(db, candidate_id)


def read_model(db, candidate_id):
    """The candidate's whole journey: shared by this app's UI and the PluginLive portal."""
    j = owned(db, candidate_id)
    from backend.governance.reviews import held

    service = JourneyService(db)
    attempts = [
        dict(r)
        for r in db.execute(
            sa.select(t.stage_attempt)
            .where(t.stage_attempt.c.journey_id == j["id"])
            .order_by(t.stage_attempt.c.cycle_no, t.stage_attempt.c.stage)
        ).mappings()
    ]
    definitions = [
        dict(r)
        for r in db.execute(
            sa.select(t.jd_assessment_def)
            .where(t.jd_assessment_def.c.role_id == j["target_role_id"])
            .order_by(t.jd_assessment_def.c.seq)
        ).mappings()
    ]
    latest_jd = db.scalar(
        sa.select(t.stage_attempt.c.id)
        .where(
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.stage == "JD",
            t.stage_attempt.c.closed_at.is_not(None),
        )
        .order_by(t.stage_attempt.c.cycle_no.desc())
        .limit(1)
    )
    skills = [
        dict(name=name, score=float(value))
        for name, value in db.execute(
            sa.select(
                t.skill.c.name,
                sa.func.avg(100 * t.skill_score.c.score / t.skill_score.c.max_score),
            )
            .select_from(t.skill_score.join(t.skill).join(t.assessment_attempt))
            .where(t.assessment_attempt.c.stage_attempt_id == latest_jd)
            .group_by(t.skill.c.name)
        )
    ]
    return dict(
        external_stages=sorted(external_stages()),
        journey=service.get_journey_summary(j["id"]),
        review_pending=held(db, j["id"]),
        profile=service.get_candidate(candidate_id),
        psychometric=service.get_psychometric(j["id"]),
        attempts=attempts,
        definitions=definitions,
        skill_scores=skills,
        readiness=service.get_readiness_history(j["id"]),
        learning=service.get_learning_plan(j["id"]),
        mentor_flags=service._list(
            t.mentor_flag, 100, 0, t.mentor_flag.c.journey_id == j["id"]
        ),
        notifications=[
            dict(r)
            for r in db.execute(
                sa.select(notification)
                .where(notification.c.candidate_id == candidate_id)
                .order_by(notification.c.created_at.desc())
                .limit(50)
            ).mappings()
        ],
    )


class Selection(BaseModel):
    role_id: UUID


@router.post("/role")
def select_role(
    value: Selection, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    j = owned(db, candidate_id, True)
    event_id = enqueue(
        db,
        "WF-03",
        "role.selected",
        j["id"],
        {"role_id": str(value.role_id)},
        f"candidate-role:{j['id']}:{value.role_id}",
    )
    return {"event_id": event_id}


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern=r"^(PSYCHOMETRIC|JD|QUIZ)$")
    definition_id: UUID | None = None
    plan_id: UUID | None = None


@router.post("/assessments")
def start(value: Start, candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    j = owned(db, candidate_id, True)
    definition = plan = attempt = None
    if value.kind == "JD" and is_external("jd"):
        raise HTTPException(
            409, "Your JD assessments are in your PluginLive Assessments page"
        )
    if value.kind == "PSYCHOMETRIC" and is_external("psychometric"):
        raise HTTPException(
            409, "Your Behaviour assessment is in your PluginLive Assessments page"
        )
    if value.kind == "PSYCHOMETRIC":
        if j["state"] != "REGISTERED" or value.definition_id or value.plan_id:
            raise HTTPException(409, "Psychometric is the first journey stage")
        taken = db.scalar(
            sa.select(t.psychometric_result.c.id).where(
                t.psychometric_result.c.candidate_id == candidate_id,
                t.psychometric_result.c.taken_at > t.now() - timedelta(days=90),
            )
        )
        if taken:
            raise HTTPException(409, "Psychometric already completed within 90 days")
        # Size/time are deployment settings: the bank must be served whole so every
        # dimension group appears (e.g. 142 with the 60-item O*NET Interest Profiler).
        bank = "psychometric"
        duration = min(180, max(1, int(os.getenv("PSYCHOMETRIC_MINUTES", "45"))))
        count = min(300, max(1, int(os.getenv("PSYCHOMETRIC_QUESTIONS", "100"))))
    elif value.kind == "JD":
        if j["state"] != "JD_ASSESSMENT" or not value.definition_id or value.plan_id:
            raise HTTPException(409, "JD assessments are locked")
        definition = JourneyService(db)._one(t.jd_assessment_def, value.definition_id)
        if definition["role_id"] != j["target_role_id"]:
            raise HTTPException(404, "JD assessment not found")
        attempt = (
            db.execute(
                sa.select(t.stage_attempt).where(
                    t.stage_attempt.c.journey_id == j["id"],
                    t.stage_attempt.c.stage == "JD",
                    t.stage_attempt.c.closed_at.is_(None),
                )
            )
            .mappings()
            .first()
        )
        if not attempt:
            raise HTTPException(409, "No open assessment attempt")
        if db.scalar(
            sa.select(t.assessment_attempt.c.id).where(
                t.assessment_attempt.c.stage_attempt_id == attempt["id"],
                t.assessment_attempt.c.jd_def_id == definition["id"],
            )
        ):
            raise HTTPException(409, "This JD assessment is already scored")
        bank, duration = (
            definition["question_bank_id"],
            definition["duration_min"] or 45,
        )
        count = min(100, max(1, int(os.getenv("JD_QUESTIONS_PER_TEST", "10"))))
    else:
        if (
            j["state"] not in ("LEARNING_A", "LEARNING_B")
            or not value.plan_id
            or value.definition_id
        ):
            raise HTTPException(409, "Learning quiz is locked")
        plan = JourneyService(db)._one(t.learning_plan, value.plan_id)
        if plan["journey_id"] != j["id"] or plan["status"] == "COMPLETED":
            raise HTTPException(409, "No active learning plan")
        bank, duration, count = f"quiz:{j['target_role_id']}:{plan['track']}", 20, 10
        attempt = JourneyService(db)._one(t.stage_attempt, plan["stage_attempt_id"])
    conditions = [
        sessions.c.candidate_id == candidate_id,
        sessions.c.kind == value.kind,
        sessions.c.definition_id == value.definition_id,
        sessions.c.plan_id == value.plan_id,
        sessions.c.stage_attempt_id == (attempt["id"] if attempt else None),
    ]
    active = (
        db.execute(
            sa.select(sessions)
            .where(
                *conditions,
                sessions.c.submitted_at.is_(None),
                sessions.c.expires_at > t.now(),
            )
            .order_by(sessions.c.created_at.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if active:
        return public_session(dict(active))
    submitted = db.scalar(
        sa.select(sessions.c.id)
        .where(*conditions, sessions.c.submitted_at.is_not(None))
        .limit(1)
    )
    if submitted and value.kind != "QUIZ":
        raise HTTPException(
            409, "Assessment already submitted; refresh your journey for its outcome"
        )
    used = sa.select(question_usage.c.question_id).where(
        question_usage.c.candidate_id == candidate_id
    )
    stmt = sa.select(question).where(
        question.c.kind == value.kind,
        question.c.bank_id == bank,
        question.c.active.is_(True),
    )
    if value.kind == "JD":
        stmt = stmt.where(question.c.id.not_in(used))
    questions = [dict(r) for r in db.execute(stmt).mappings()]
    secrets.SystemRandom().shuffle(questions)
    questions = questions[:count]
    if not questions or (value.kind == "JD" and len(questions) < count):
        raise HTTPException(
            409, "Question bank needs more unused questions; contact your administrator"
        )
    if value.kind == "PSYCHOMETRIC" and {
        q["dimension"].split(".")[0] for q in questions
    } != {"traits", "aptitude", "interests", "work_style"}:
        raise HTTPException(
            409, "Psychometric catalogue must cover all four dimensions"
        )
    items = [
        dict(
            id=str(q["id"]),
            prompt=q["prompt"],
            options=q["options"],
            answer=q["answer"],
            dimension=q["dimension"],
            skill_id=str(q["skill_id"]) if q["skill_id"] else None,
            weight=float(q["weight"]),
        )
        for q in questions
    ]
    key = uuid4()
    db.execute(
        sessions.insert().values(
            id=key,
            candidate_id=candidate_id,
            journey_id=j["id"],
            kind=value.kind,
            stage_attempt_id=attempt["id"] if attempt else None,
            definition_id=value.definition_id,
            plan_id=value.plan_id,
            question_ids=[q["id"] for q in items],
            items=items,
            answers={},
            expires_at=t.now() + timedelta(minutes=duration),
        )
    )
    if value.kind == "JD":
        for q in questions:
            db.execute(
                question_usage.insert().values(
                    candidate_id=candidate_id, question_id=q["id"], session_id=key
                )
            )
    return public_session(session(db, key, candidate_id))


@router.get("/assessments/{key}")
def get_session(
    key: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    return public_session(session(db, key, candidate_id))


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answers: dict[str, int]


def save_answers(db, row, value):
    expires = row["expires_at"]
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if row["submitted_at"] or expires < t.now():
        raise HTTPException(409, "Assessment is submitted or its timer has expired")
    questions = {q["id"]: q for q in row["items"]}
    for key, answer in value.answers.items():
        if (
            key not in questions
            or type(answer) is not int
            or not 0 <= answer < len(questions[key]["options"])
        ):
            raise HTTPException(422, "Invalid question or option")
    answers = row["answers"] | value.answers
    db.execute(
        sessions.update().where(sessions.c.id == row["id"]).values(answers=answers)
    )
    return answers


@router.put("/assessments/{key}/answers")
def save(
    key: UUID,
    value: Answers,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    row = session(db, key, candidate_id, True)
    save_answers(db, row, value)
    return public_session(session(db, key, candidate_id))


@router.post("/assessments/{key}/submit")
def submit(
    key: UUID,
    value: Answers,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    j = owned(db, candidate_id, True)
    row = session(db, key, candidate_id, True)
    if row["submitted_at"]:
        return {"event_id": row["event_id"], "result": row["result"]}
    answers = save_answers(db, row, value)
    if set(answers) != set(row["question_ids"]):
        raise HTTPException(422, "Answer every question before submitting")
    if row["kind"] == "PSYCHOMETRIC":
        if j["state"] != "REGISTERED":
            raise HTTPException(409, "Psychometric stage already complete")
        groups = defaultdict(list)
        for q in row["items"]:
            groups[q["dimension"]].append(
                (q["answer"][str(answers[q["id"]])], q["weight"])
            )
        measured = {
            name: round(sum(s * w for s, w in values) / sum(w for _, w in values), 3)
            for name, values in groups.items()
        }
        maps = {
            kind: {
                name.split(".", 1)[1]: v
                for name, v in measured.items()
                if name.startswith(kind + ".")
            }
            for kind in ("traits", "aptitude", "interests")
        }
        maps["traits"].update(
            {
                name: value
                for name, value in measured.items()
                if name.startswith("work_style.")
            }
        )
        profiles = db.execute(sa.select(role_profile)).mappings().all()
        fits = [
            sum(measured.get(k, 0) * w for k, w in p["trait_weights"].items())
            / sum(p["trait_weights"].values())
            for p in profiles
            if p["trait_weights"]
        ]
        fit = round(max(fits) if fits else sum(measured.values()) / len(measured), 3)
        data = dict(**maps, fit_score=fit)
        workflow, event = "WF-02", "psychometric.submitted"
        result = {"scores": measured}
    elif row["kind"] == "JD":
        if j["state"] != "JD_ASSESSMENT":
            raise HTTPException(409, "Assessment stage changed")
        groups = defaultdict(list)
        for q in row["items"]:
            groups[q["skill_id"]].append(
                (100 if answers[q["id"]] == q["answer"] else 0, q["weight"])
            )
        total = sum(q["weight"] for q in row["items"])
        score = round(
            sum(
                q["weight"] * 100
                for q in row["items"]
                if answers[q["id"]] == q["answer"]
            )
            / total,
            3,
        )
        definition = JourneyService(db)._one(t.jd_assessment_def, row["definition_id"])
        data = dict(
            stage_attempt_id=str(row["stage_attempt_id"]),
            seq=definition["seq"],
            score=score,
            jd_def_id=str(row["definition_id"]),
            question_set_id=str(key),
            skill_scores=[
                dict(
                    skill_id=skill,
                    score=round(
                        sum(s * w for s, w in values) / sum(w for _, w in values), 3
                    ),
                    max_score=100,
                )
                for skill, values in groups.items()
            ],
        )
        workflow, event, result = "WF-04", "jd.scored", {"score": score}
    else:
        plan = JourneyService(db)._one(t.learning_plan, row["plan_id"])
        if j["state"] != "LEARNING_" + plan["track"]:
            raise HTTPException(409, "Learning stage changed")
        score = (
            100
            * sum(answers[q["id"]] == q["answer"] for q in row["items"])
            / len(row["items"])
        )
        progress = [
            dict(item_id=str(r.id), progress_pct=float(r.progress_pct))
            for r in db.execute(
                sa.select(
                    t.learning_plan_item.c.id, t.learning_plan_item.c.progress_pct
                ).where(t.learning_plan_item.c.plan_id == plan["id"])
            )
        ]
        data = dict(plan_id=str(plan["id"]), progress=progress, quiz_passed=score >= 80)
        workflow, event, result = (
            "WF-09",
            "learning.completed",
            {"score": score, "quiz_passed": score >= 80},
        )
    event_id = enqueue(db, workflow, event, j["id"], data, "assessment:" + str(key))
    db.execute(
        sessions.update()
        .where(sessions.c.id == key)
        .values(submitted_at=t.now(), event_id=event_id, result=result)
    )
    return {"event_id": event_id, "result": result}


@router.get("/events/{event_id}")
def event_status(
    event_id: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    j = owned(db, candidate_id)
    row = (
        db.execute(sa.select(event_inbox).where(event_inbox.c.id == str(event_id)))
        .mappings()
        .first()
    )
    if not row or json.loads(open_text(row["payload"])).get("journey_id") != str(
        j["id"]
    ):
        raise HTTPException(404, "Event not found")
    return {
        key: open_json(row[key]) if key == "outcome" else row[key]
        for key in ("id", "status", "status_code", "outcome")
    }


class Progress(BaseModel):
    progress_pct: float = Field(ge=0, le=100, allow_inf_nan=False)


@router.put("/learning/{item_id}/progress")
def progress(
    item_id: UUID,
    value: Progress,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    j = owned(db, candidate_id, True)
    row = (
        db.execute(
            sa.select(t.learning_plan_item)
            .join(t.learning_plan)
            .where(
                t.learning_plan_item.c.id == item_id,
                t.learning_plan.c.journey_id == j["id"],
                t.learning_plan.c.status.in_(("ASSIGNED", "IN_PROGRESS")),
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Active learning item not found")
    module = JourneyService(db)._one(t.learning_module, row["module_id"])
    if lms.module_id(module["content_url"]):
        raise HTTPException(409, "Progress for this module is read from LMS V1")
    if value.progress_pct < row["progress_pct"]:
        raise HTTPException(409, "Progress cannot decrease")
    db.execute(
        t.learning_plan_item.update()
        .where(t.learning_plan_item.c.id == item_id)
        .values(
            progress_pct=value.progress_pct,
            completed_at=t.now() if value.progress_pct == 100 else None,
        )
    )
    return {"progress_pct": value.progress_pct}


@router.post("/learning/{item_id}/launch")
def launch_learning(
    item_id: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    """One-time LMS V1 sign-in link that opens this plan module (no second login)."""
    j = owned(db, candidate_id)
    content_url = db.scalar(
        sa.select(t.learning_module.c.content_url)
        .select_from(t.learning_plan_item.join(t.learning_plan).join(t.learning_module))
        .where(
            t.learning_plan_item.c.id == item_id,
            t.learning_plan.c.journey_id == j["id"],
        )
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
    return JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})


@router.get("/interviews")
def interviews(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    j = owned(db, candidate_id)
    rows = db.execute(
        sa.select(interview_assignment, t.stage_attempt.c.closed_at)
        .join(t.stage_attempt)
        .where(t.stage_attempt.c.journey_id == j["id"])
        .order_by(t.stage_attempt.c.cycle_no.desc(), interview_assignment.c.seq)
    ).mappings()
    return [
        dict(
            stage_attempt_id=r["stage_attempt_id"],
            seq=r["seq"],
            scenario_id=r["scenario_id"],
            closed=r["closed_at"] is not None,
            questions=[
                {key: q[key] for key in ("question", "max_time_sec", "category")}
                for q in r["script"]["questions"]
            ],
        )
        for r in rows
        if not r["script"].get("external")  # taken in the external engine
    ]


class Interview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage_attempt_id: UUID
    seq: int = Field(ge=1, le=2)
    answers: list[str] = Field(min_length=8, max_length=8)
    consent: Literal[True]


@router.post("/interviews")
def submit_interview(
    value: Interview, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    j = owned(db, candidate_id, True)
    if is_external("interview"):
        raise HTTPException(
            409, "Your AI interviews are in your PluginLive Assessments page"
        )
    if any(not v.strip() or len(v) > 5000 for v in value.answers):
        raise HTTPException(422, "Each answer must contain 1 to 5000 characters")
    assignment = (
        db.execute(
            sa.select(interview_assignment)
            .join(t.stage_attempt)
            .where(
                interview_assignment.c.stage_attempt_id == value.stage_attempt_id,
                interview_assignment.c.seq == value.seq,
                t.stage_attempt.c.journey_id == j["id"],
                t.stage_attempt.c.closed_at.is_(None),
            )
        )
        .mappings()
        .first()
    )
    if not assignment or j["state"] != "AI_INTERVIEW":
        raise HTTPException(409, "Interview is locked")
    existing = (
        db.execute(
            sa.select(interview_response).where(
                interview_response.c.stage_attempt_id == value.stage_attempt_id,
                interview_response.c.seq == value.seq,
            )
        )
        .mappings()
        .first()
    )
    transcript = "\n\n".join(
        f"Question {i+1}: {q['question']}\nAnswer: {answer.strip()}"
        for i, (q, answer) in enumerate(
            zip(assignment["script"]["questions"], value.answers)
        )
    )
    if len(transcript) > 50000:
        raise HTTPException(413, "Interview transcript too long")
    if existing:
        if open_text(existing["transcript"]) != transcript:
            raise HTTPException(409, "Interview already submitted with other answers")
        return {"event_id": existing["event_id"]}
    event_id = enqueue(
        db,
        "WF-07",
        "interview.scored",
        j["id"],
        dict(
            stage_attempt_id=str(value.stage_attempt_id),
            seq=value.seq,
            scenario_id=assignment["scenario_id"],
            transcript=transcript,
        ),
        f"interview:{value.stage_attempt_id}:{value.seq}",
    )
    db.execute(
        interview_response.insert().values(
            candidate_id=candidate_id,
            stage_attempt_id=value.stage_attempt_id,
            seq=value.seq,
            transcript=seal_text(transcript),
            consent_at=t.now(),
            event_id=event_id,
        )
    )
    return {"event_id": event_id}


@router.get("/feedback")
def feedback(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    j = owned(db, candidate_id)
    rows = db.execute(
        sa.select(t.interview_attempt)
        .join(t.stage_attempt)
        .where(t.stage_attempt.c.journey_id == j["id"])
        .order_by(t.interview_attempt.c.created_at.desc())
    ).mappings()
    from db.schema_v9 import override

    def human(row):
        result = (
            db.execute(
                sa.select(override)
                .where(override.c.interview_id == row["id"])
                .order_by(override.c.created_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        return {
            "effective_score": result["score"] if result else row["overall_score"],
            "human_dimensions": open_json(result["dimensions"]) if result else None,
        }

    return [
        dict(
            r,
            **human(r),
            dimensions=[
                dict(d, evidence=open_text(d["evidence"]))
                for d in db.execute(
                    sa.select(t.interview_dimension_score).where(
                        t.interview_dimension_score.c.interview_attempt_id == r["id"]
                    )
                ).mappings()
            ],
        )
        for r in rows
    ]


@router.post("/notifications/{key}/read")
def read_notification(
    key: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    row = (
        db.execute(
            sa.select(notification).where(
                notification.c.id == key, notification.c.candidate_id == candidate_id
            )
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Notification not found")
    db.execute(
        notification.update()
        .where(notification.c.id == key)
        .values(read_at=row["read_at"] or t.now())
    )
    return {"status": "read"}
