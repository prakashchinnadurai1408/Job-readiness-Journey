"""Transactional canonical workflows; external capabilities remain explicitly pending."""

from dataclasses import asdict, fields, replace
from backend.governance.crypto import seal_json, open_json, seal_text
from datetime import timezone, timedelta
import math
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from backend.app import rules
from backend.app.schemas import JourneyState, GateDecision
from db import schema_v1 as t
from db.schema_v3 import automation_receipt
from db.schema_v4 import recommendation_detail, interview_assignment


def execute_atomic(db, request_id, request_hash, workflow_id, payload, generate=None):
    """Claim, effects and result commit together; conflicting claims wait then replay."""
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    with db.begin():
        claimed = db.execute(
            insert(automation_receipt)
            .values(request_id=request_id, request_hash=request_hash)
            .on_conflict_do_nothing(index_elements=["request_id"])
        )
        row = (
            db.execute(
                sa.select(automation_receipt).where(
                    automation_receipt.c.request_id == request_id
                )
            )
            .mappings()
            .one()
        )
        if row["request_hash"] != request_hash:
            raise HTTPException(409, "Request ID already used for different content")
        if not claimed.rowcount:
            if row["status_code"] is None:
                raise HTTPException(409, "Request requires reconciliation")
            return row["status_code"], open_json(row["response"])
        status = 200
        try:
            with db.begin_nested():
                response = AutomationService(db, generate).execute(workflow_id, payload)
        except HTTPException as exc:
            status, response = exc.status_code, {"detail": exc.detail}
        except (ValueError, TypeError, InvalidOperation):
            status, response = 422, {"detail": "Invalid workflow data"}
        except IntegrityError:
            status, response = 409, {"detail": "Conflicting canonical record"}
        db.execute(
            automation_receipt.update()
            .where(automation_receipt.c.request_id == request_id)
            .values(status_code=status, response=seal_json(response))
        )
    return status, response


def require(condition, detail="Invalid workflow state", status=409):
    if not condition:
        raise HTTPException(status, detail)


MAX_REPORT_ROLES = 20
REPORT_ROLE_FAMILY = "Behaviour report"
REPORT_ROLE_WHY = "Matched in your Behaviour assessment report"


def report_roles(value):
    """The Behaviour report's suggested roles [{name, score}] → [(name, score)], best score first."""
    if value is None:
        return []
    require(
        isinstance(value, list) and len(value) <= MAX_REPORT_ROLES,
        "Expected at most 20 report roles",
        422,
    )
    roles, seen = [], set()
    for entry in value:
        require(
            isinstance(entry, dict)
            and entry.keys() == {"name", "score"}
            and isinstance(entry["name"], str),
            "Expected report roles as {name, score}",
            422,
        )
        name = " ".join(entry["name"].split())
        require(0 < len(name) <= 200, "Expected a report role name", 422)
        if name.lower() not in seen:
            seen.add(name.lower())
            roles.append((name, score(entry["score"])))
    return sorted(roles, key=lambda role: role[1], reverse=True)


def identifier(value):
    require(isinstance(value, (str, UUID)), "Expected UUID", 422)
    try:
        return UUID(str(value))
    except ValueError:
        raise HTTPException(422, "Expected UUID") from None


def score(value):
    require(
        not isinstance(value, bool) and isinstance(value, (int, float, Decimal)),
        "Expected score between 0 and 100",
        422,
    )
    number = Decimal(str(value))
    require(
        number.is_finite() and 0 <= number <= 100,
        "Expected score between 0 and 100",
        422,
    )
    require(
        number == number.quantize(Decimal("0.001")),
        "Scores support at most three decimal places",
        422,
    )
    return number


class AutomationService:
    EVENTS = {
        "WF-01": {"candidate.registered"},
        "WF-02": {"psychometric.submitted"},
        "WF-03": {"role.selected"},
        "WF-04": {"jd.scored"},
        "WF-05": {"learning.assign"},
        "WF-06": {"interview.assign"},
        "WF-07": {"interview.scored"},
        "WF-08": {"learning.assign"},
        "WF-09": {"learning.completed", "retry.requested"},
        "WF-10": {"readiness.requested"},
        "WF-11": {"jobs.requested", "jobs.ranked"},
        "WF-12": {"dispatch.requested"},
        "WF-13": {"nudge.requested"},
        "WF-14": {"workflow.failed"},
    }

    def __init__(self, db, generate=None):
        self.db = db
        self.generate = generate
        self.j = None
        self.cfg = rules.RulesConfig()

    def one(self, table, condition, status=404):
        row = self.db.execute(sa.select(table).where(condition)).mappings().first()
        require(row is not None, "Canonical record not found", status)
        return row

    def add(self, table, **values):
        key = uuid4()
        if "created_at" in table.c:
            values.setdefault("created_at", t.now())
        self.db.execute(table.insert().values(id=key, **values))
        if table.name == "journey_notification":
            from backend.governance.delivery import queue_candidate

            queue_candidate(
                self.db,
                values["candidate_id"],
                values["journey_id"],
                values["message"],
                "notification:" + str(key),
            )
        return key

    def keys(self, data, required=(), optional=()):
        require(
            set(required) <= data.keys()
            and data.keys() <= set(required) | set(optional),
            "Invalid workflow data fields",
            422,
        )

    def transition(self, target, decision=None):
        previous = self.j["state"]
        rules.state_transition(
            JourneyState(self.j["state"]),
            JourneyState(target),
            GateDecision(decision) if decision else None,
        )
        self.db.execute(
            t.journey.update()
            .where(t.journey.c.id == self.j["id"])
            .values(state=target, updated_at=t.now())
        )
        self.j = dict(self.j, state=target)
        self.add(
            t.event_log,
            journey_id=self.j["id"],
            event_type="state.transitioned",
            actor="automation",
            payload={"from": previous, "to": target, "decision": decision},
        )
        from db.schema_v8 import notification

        self.add(
            notification,
            candidate_id=self.j["candidate_id"],
            journey_id=self.j["id"],
            dedupe_key=f"state:{self.j['id']}:{uuid4()}",
            message=f"Your next journey stage is {target.replace('_', ' ').title()}.",
        )

    def attempt(self, stage, cycle):
        existing = (
            self.db.execute(
                sa.select(t.stage_attempt).where(
                    t.stage_attempt.c.journey_id == self.j["id"],
                    t.stage_attempt.c.stage == stage,
                    t.stage_attempt.c.cycle_no == cycle,
                )
            )
            .mappings()
            .first()
        )
        if existing:
            require(existing["closed_at"] is None, "Stage already closed")
            return existing["id"]
        return self.add(
            t.stage_attempt,
            journey_id=self.j["id"],
            stage=stage,
            cycle_no=cycle,
            started_at=t.now(),
        )

    def execute(self, workflow, payload):
        require(
            payload.event in self.EVENTS[workflow], "Event does not match workflow", 422
        )
        data = payload.data
        if workflow != "WF-01" and payload.journey_id is not None:
            self.j = (
                self.db.execute(
                    sa.select(t.journey)
                    .where(t.journey.c.id == payload.journey_id)
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            require(self.j is not None, "Journey not found", 404)
            candidate_name = self.db.scalar(
                sa.select(t.candidate.c.name).where(
                    t.candidate.c.id == self.j["candidate_id"]
                )
            )
            require(
                candidate_name != "Erased candidate",
                "Candidate access has been erased",
                410,
            )
            from backend.governance.reviews import held

            require(
                workflow in ("WF-10", "WF-13") or not held(self.db, self.j["id"]),
                "Journey is held for a score review",
            )
            config = (
                self.db.execute(
                    sa.select(t.config_threshold)
                    .where(
                        sa.or_(
                            t.config_threshold.c.role_id == self.j["target_role_id"],
                            t.config_threshold.c.role_id.is_(None),
                        )
                    )
                    .order_by(t.config_threshold.c.role_id.is_(None))
                )
                .mappings()
                .first()
            )
            if config:
                self.cfg = rules.RulesConfig(
                    **{f.name: config[f.name] for f in fields(self.cfg)}
                )
            from backend.journey.portal_data import overrides_for_candidate

            # A PluginLive institute's own score settings win over the role/global row.
            overrides = overrides_for_candidate(self.db, self.j["candidate_id"])
            if overrides:
                self.cfg = replace(self.cfg, **overrides)
        elif workflow != "WF-14":
            require(workflow == "WF-01", "journey_id is required", 422)
        handler = getattr(self, "wf" + workflow[-2:])
        result = handler(data, payload)
        if self.j:
            result.update(journey_id=str(self.j["id"]), state=self.j["state"])
        self.add(
            t.event_log,
            journey_id=self.j["id"] if self.j else None,
            event_type=payload.event,
            actor="automation",
            payload={"workflow": workflow, "status": result["status"]},
        )
        return result

    def wf01(self, data, payload):
        self.keys(data, ("candidate_id",))
        require(payload.journey_id is None, "journey_id must be null", 422)
        candidate_id = identifier(data["candidate_id"])
        self.one(t.candidate, t.candidate.c.id == candidate_id)
        existing = (
            self.db.execute(
                sa.select(t.journey).where(t.journey.c.candidate_id == candidate_id)
            )
            .mappings()
            .first()
        )
        require(existing is None, "Candidate already has a journey")
        key = self.add(
            t.journey, candidate_id=candidate_id, state="REGISTERED", current_cycle=1
        )
        self.j = self.one(t.journey, t.journey.c.id == key)
        return {"status": "created"}

    def wf02(self, data, payload):
        self.keys(
            data, ("traits", "aptitude", "interests", "fit_score"), ("report_roles",)
        )
        require(self.j["state"] == "REGISTERED")
        from backend.journey.external import is_external
        from backend.journey.portal_data import stored_interests

        # An external Behaviour assessment measures traits only: aptitude may be empty and the
        # interests the student picked when starting in the PluginLive portal are used.
        external = is_external("psychometric")
        maps = {}
        for name in ("traits", "aptitude", "interests"):
            require(
                isinstance(data[name], dict)
                and (bool(data[name]) or (external and name != "traits")),
                "Expected score maps",
                422,
            )
            maps[name] = {key: float(score(value)) for key, value in data[name].items()}
        if external and not maps["interests"]:
            maps["interests"] = {
                name: 100.0 for name in stored_interests(self.db, self.j["candidate_id"])
            }
        key = self.add(
            t.psychometric_result,
            candidate_id=self.j["candidate_id"],
            **maps,
            fit_score=score(data["fit_score"]),
            taken_at=t.now(),
        )
        # The Behaviour report already names the roles this student fits; they are the suggestions,
        # ordered by score. With no report roles the AI ranks the role catalogue as before.
        suggested = report_roles(data.get("report_roles")) if external else []
        if suggested:
            recommendations = self.recommend_report_roles(key, suggested)
            self.transition("PSYCHOMETRIC_DONE")
            return {
                "status": "completed",
                "psychometric_id": str(key),
                "run_id": None,
                "role_recommendations": recommendations,
            }
        roles = (
            self.db.execute(
                sa.select(t.role).where(t.role.c.active.is_(True)).order_by(t.role.c.id)
            )
            .mappings()
            .all()
        )
        require(
            3 <= len(roles) <= 100,
            "Role catalogue must contain 3 to 100 active roles",
            422,
        )
        from db.schema_v8 import role_profile

        profiles = {
            r["role_id"]: r for r in self.db.execute(sa.select(role_profile)).mappings()
        }
        measured = {
            (key if key.startswith("work_style.") else name + "." + key): value
            for name, values in maps.items()
            for key, value in values.items()
        }
        role_inputs = []
        for role in roles:
            weights = profiles.get(role["id"], {}).get("trait_weights", {})
            computed = (
                round(
                    sum(measured.get(k, 0) * w for k, w in weights.items())
                    / sum(weights.values()),
                    3,
                )
                if weights
                else None
            )
            role_inputs.append(
                {
                    "role_id": str(role["id"]),
                    "title": role["name"],
                    "skills": self.role_skills(role["id"]),
                    "computed_fit": computed,
                }
            )
        require(self.generate is not None, "AI generation is not configured", 503)
        result = self.generate(
            "P1",
            {
                "traits": maps["traits"],
                "aptitude": maps["aptitude"],
                "interests": sorted(maps["interests"]),
                "roles": role_inputs,
            },
        )
        recommendations = result["output"]["roles"]
        for rank, entry in enumerate(recommendations, 1):
            recommendation_id = self.add(
                t.role_recommendation,
                psychometric_id=key,
                role_id=identifier(entry["role_id"]),
                rank=rank,
                fit_pct=entry["fit_pct"],
                rationale=entry["why"],
            )
            self.db.execute(
                recommendation_detail.insert().values(
                    recommendation_id=recommendation_id,
                    run_id=identifier(result["run_id"]),
                    strengths=entry["strengths"],
                    watchouts=entry["watchouts"],
                )
            )
        self.transition("PSYCHOMETRIC_DONE")
        return {
            "status": "completed",
            "psychometric_id": str(key),
            "run_id": result["run_id"],
            "role_recommendations": recommendations,
        }

    def report_role_id(self, name):
        """The catalogue role with this name (any case), added — or switched on — so it can be selected."""
        role = (
            self.db.execute(
                sa.select(t.role)
                .where(sa.func.lower(t.role.c.name) == name.lower())
                .order_by(t.role.c.active.desc(), t.role.c.id)
                .limit(1)
            )
            .mappings()
            .first()
        )
        if role is None:
            return self.add(t.role, name=name, family=REPORT_ROLE_FAMILY, active=True)
        if not role["active"]:
            self.db.execute(
                t.role.update().where(t.role.c.id == role["id"]).values(active=True)
            )
        return role["id"]

    def recommend_report_roles(self, psychometric_id, suggested):
        recommendations = []
        for rank, (name, fit) in enumerate(suggested, 1):
            role_id = self.report_role_id(name)
            self.add(
                t.role_recommendation,
                psychometric_id=psychometric_id,
                role_id=role_id,
                rank=rank,
                fit_pct=fit,
                rationale=REPORT_ROLE_WHY,
            )
            recommendations.append(
                {"role_id": str(role_id), "title": name, "fit_pct": float(fit)}
            )
        return recommendations

    def wf03(self, data, payload):
        self.keys(data, ("role_id",))
        require(self.j["state"] == "PSYCHOMETRIC_DONE")
        role_id = identifier(data["role_id"])
        role = self.one(t.role, t.role.c.id == role_id)
        require(role["active"], "Role is inactive")
        recommendation = (
            self.db.execute(
                sa.select(t.role_recommendation)
                .join(
                    t.psychometric_result,
                    t.role_recommendation.c.psychometric_id
                    == t.psychometric_result.c.id,
                )
                .where(
                    t.psychometric_result.c.candidate_id == self.j["candidate_id"],
                    t.role_recommendation.c.role_id == role_id,
                )
            )
            .mappings()
            .first()
        )
        require(recommendation is not None, "Choose a recommended role", 422)
        self.db.execute(
            t.role_recommendation.update()
            .where(
                t.role_recommendation.c.psychometric_id
                == recommendation["psychometric_id"]
            )
            .values(selected=t.role_recommendation.c.id == recommendation["id"])
        )
        self.db.execute(
            t.journey.update()
            .where(t.journey.c.id == self.j["id"])
            .values(target_role_id=role_id)
        )
        self.j = dict(self.j, target_role_id=role_id)
        self.transition("ROLE_SELECTED")
        self.transition("JD_ASSESSMENT")
        key = self.attempt("JD", 1)
        return {"status": "assigned", "stage_attempt_id": str(key)}

    def wf04(self, data, payload):
        return self.scored(data, "JD")

    def wf07(self, data, payload):
        if "transcript" in data:
            self.keys(
                data,
                ("stage_attempt_id", "seq", "scenario_id", "transcript"),
                optional=("transcript_url", "recording_url"),
            )
            assignment = self.one(
                interview_assignment,
                sa.and_(
                    interview_assignment.c.stage_attempt_id
                    == identifier(data["stage_attempt_id"]),
                    interview_assignment.c.seq == data["seq"],
                ),
            )
            attempt = self.one(
                t.stage_attempt,
                t.stage_attempt.c.id == identifier(data["stage_attempt_id"]),
            )
            require(
                attempt["journey_id"] == self.j["id"]
                and assignment["scenario_id"] == data["scenario_id"]
                and self.j["state"] == "AI_INTERVIEW"
                and attempt["closed_at"] is None
            )
            require(self.generate is not None, "AI generation is not configured", 503)
            import json

            result = self.generate(
                "P4",
                {
                    "transcript": data["transcript"],
                    "rubric_context": json.dumps(
                        assignment["script"], ensure_ascii=False
                    )[:4000],
                },
            )
            output = result["output"]
            data = {
                key: value for key, value in data.items() if key != "transcript"
            } | {
                "score": output["overall"],
                "rubric_version": "P4.v1",
                "model_version": self.one(
                    t.ai_run, t.ai_run.c.id == identifier(result["run_id"])
                )["model"],
                "dimensions": {
                    name: {
                        "score": output[name]["score"],
                        "evidence": "\n".join(output[name]["evidence"]),
                    }
                    for name in (
                        "knowledge",
                        "problem_solving",
                        "communication",
                        "STAR",
                        "presence",
                    )
                },
            }
        return self.scored(data, "INTERVIEW")

    def scored(self, data, stage):
        is_jd = stage == "JD"
        self.keys(
            data,
            (
                "stage_attempt_id",
                "seq",
                "score",
                "jd_def_id" if is_jd else "scenario_id",
            ),
            optional=(
                ("skill_scores", "question_set_id")
                if is_jd
                else (
                    "dimensions",
                    "rubric_version",
                    "model_version",
                    "transcript_url",
                    "recording_url",
                )
            ),
        )
        require(self.j["state"] == ("JD_ASSESSMENT" if is_jd else "AI_INTERVIEW"))
        require(
            type(data["seq"]) is int and data["seq"] in (1, 2),
            "seq must be 1 or 2",
            422,
        )
        attempt_id = identifier(data["stage_attempt_id"])
        attempt = self.one(t.stage_attempt, t.stage_attempt.c.id == attempt_id)
        require(
            attempt["journey_id"] == self.j["id"]
            and attempt["stage"] == stage
            and attempt["closed_at"] is None,
            "Invalid stage attempt",
        )
        latest = self.db.execute(
            sa.select(sa.func.max(t.stage_attempt.c.cycle_no)).where(
                t.stage_attempt.c.journey_id == self.j["id"],
                t.stage_attempt.c.stage == stage,
            )
        ).scalar_one()
        require(attempt["cycle_no"] == latest, "Stale stage attempt")
        value = score(data["score"])
        if is_jd:
            if "question_set_id" in data:
                require(
                    isinstance(data["question_set_id"], str)
                    and 0 < len(data["question_set_id"]) <= 200,
                    "Invalid question_set_id",
                    422,
                )
                used = self.db.scalar(
                    sa.select(t.assessment_attempt.c.id)
                    .join(t.stage_attempt)
                    .where(
                        t.stage_attempt.c.journey_id == self.j["id"],
                        t.assessment_attempt.c.question_set_id
                        == data["question_set_id"],
                    )
                    .limit(1)
                )
                require(used is None, "A retry must use a different question set")
            definition = self.one(
                t.jd_assessment_def,
                t.jd_assessment_def.c.id == identifier(data["jd_def_id"]),
            )
            require(
                definition["role_id"] == self.j["target_role_id"]
                and definition["seq"] == data["seq"],
                "Invalid JD definition",
            )
            evidence = (
                self.jd_evidence(data["skill_scores"]) if "skill_scores" in data else []
            )
            assessment_id = self.add(
                t.assessment_attempt,
                stage_attempt_id=attempt_id,
                jd_def_id=definition["id"],
                score=value,
                question_set_id=data.get(
                    "question_set_id", str(definition["question_bank_id"])
                ),
                submitted_at=t.now(),
            )
            for entry in evidence:
                self.add(t.skill_score, assessment_attempt_id=assessment_id, **entry)
            values = (
                self.db.execute(
                    sa.select(t.assessment_attempt.c.score).where(
                        t.assessment_attempt.c.stage_attempt_id == attempt_id
                    )
                )
                .scalars()
                .all()
            )
        else:
            require(
                isinstance(data["scenario_id"], str)
                and 0 < len(data["scenario_id"]) <= 200,
                "Invalid scenario_id",
                422,
            )
            assignment = self.one(
                interview_assignment,
                sa.and_(
                    interview_assignment.c.stage_attempt_id == attempt_id,
                    interview_assignment.c.seq == data["seq"],
                ),
            )
            require(
                assignment["scenario_id"] == data["scenario_id"],
                "Invalid interview assignment",
                422,
            )
            evidence = self.interview_evidence(data, value)
            from urllib.parse import urlsplit

            for name in ("transcript_url", "recording_url"):
                if data.get(name) is not None:
                    require(
                        isinstance(data[name], str) and len(data[name]) <= 2048,
                        "Invalid evidence URL",
                        422,
                    )
                    url = urlsplit(data[name])
                    require(
                        url.scheme == "https"
                        and bool(url.hostname)
                        and not url.username
                        and not url.password,
                        "Evidence URLs must use HTTPS without credentials",
                        422,
                    )
            interview_id = self.add(
                t.interview_attempt,
                stage_attempt_id=attempt_id,
                seq=data["seq"],
                scenario_id=data["scenario_id"],
                script=assignment["script"],
                overall_score=value,
                submitted_at=t.now(),
                rubric_version=data.get("rubric_version"),
                model_version=data.get("model_version"),
                transcript_url=data.get("transcript_url"),
                recording_url=data.get("recording_url"),
            )
            for name, entry in evidence.items():
                self.add(
                    t.interview_dimension_score,
                    interview_attempt_id=interview_id,
                    dimension=name,
                    score=entry["score"],
                    evidence=seal_text(entry["evidence"]),
                )
            from backend.governance.reviews import effective

            values = [r["effective_score"] for r in effective(self.db, attempt_id)]
        from backend.journey.external import is_external

        # PluginLive (EXTERNAL_STAGES=jd / interview) floats ONE role-based test and ONE AI
        # interview per attempt, each deciding its gate alone; the built-in flow keeps two and averages.
        required = 1 if is_external("jd" if is_jd else "interview") else 2
        if len(values) < required:
            return {"status": "pending", "reason": "second_score_required"}
        require(len(values) == required, "Invalid score count")
        pair = values * 2 if required == 1 else values
        result = (rules.jd_gate if is_jd else rules.interview_gate)(*pair, self.cfg)
        self.db.execute(
            t.stage_attempt.update()
            .where(t.stage_attempt.c.id == attempt_id)
            .values(
                avg_score=result["avg"],
                decision=result["decision"],
                threshold_used=result["threshold"],
                config_used={
                    key: float(value) for key, value in asdict(self.cfg).items()
                },
                closed_at=t.now(),
            )
        )
        target = (
            "INTERVIEW_READY"
            if result["decision"] == "INTERVIEW"
            else result["decision"]
        )
        self.transition(target, result["decision"])
        failures = self.db.scalar(
            sa.select(sa.func.count())
            .select_from(t.stage_attempt)
            .where(
                t.stage_attempt.c.journey_id == self.j["id"],
                t.stage_attempt.c.stage == stage,
                t.stage_attempt.c.decision.in_(("LEARNING_A", "LEARNING_B")),
            )
        )
        if target in ("LEARNING_A", "LEARNING_B") and failures >= self.cfg.max_cycles:
            self.add(
                t.mentor_flag,
                journey_id=self.j["id"],
                reason=f"{stage}: repeated failed cycles",
                raised_at=t.now(),
            )
            # Flagging is a governance transition outside the normal pass/fail edges.
            self.db.execute(
                t.journey.update()
                .where(t.journey.c.id == self.j["id"])
                .values(state="MENTOR_FLAG")
            )
            self.add(
                t.event_log,
                journey_id=self.j["id"],
                event_type="mentor.flagged",
                actor="automation",
                payload={"stage": stage, "cycle": attempt["cycle_no"]},
            )
            self.j = dict(self.j, state="MENTOR_FLAG")
        return {"status": "completed", **result}

    def jd_evidence(self, entries):
        require(
            isinstance(entries, list) and 0 < len(entries) <= 200,
            "Expected nonempty skill_scores list (maximum 200)",
            422,
        )
        allowed = set(
            self.db.execute(
                sa.select(t.role_skill.c.skill_id).where(
                    t.role_skill.c.role_id == self.j["target_role_id"]
                )
            ).scalars()
        )
        result, seen = [], set()
        for entry in entries:
            require(isinstance(entry, dict), "Invalid skill score", 422)
            self.keys(entry, ("skill_id", "score"), ("max_score",))
            key = identifier(entry["skill_id"])
            require(
                key in allowed and key not in seen,
                "Invalid or duplicate role skill",
                422,
            )
            seen.add(key)
            maximum = score(entry.get("max_score", 100))
            value = score(entry["score"])
            require(maximum > 0 and value <= maximum, "Invalid skill score range", 422)
            result.append({"skill_id": key, "score": value, "max_score": maximum})
        return result

    def interview_evidence(self, data, overall):
        fields = {"dimensions", "rubric_version", "model_version"}
        if not fields.intersection(data):
            return {}
        require(fields <= data.keys(), "Rubric evidence requires version metadata", 422)
        for name in ("rubric_version", "model_version"):
            require(
                isinstance(data[name], str) and 0 < len(data[name].strip()) <= 200,
                "Invalid rubric/model version",
                422,
            )
        weights = {
            "knowledge": Decimal(".30"),
            "problem_solving": Decimal(".25"),
            "communication": Decimal(".20"),
            "STAR": Decimal(".15"),
            "presence": Decimal(".10"),
        }
        dimensions = data["dimensions"]
        require(
            isinstance(dimensions, dict) and dimensions.keys() == weights.keys(),
            "Expected all five rubric dimensions",
            422,
        )
        result = {}
        for name, entry in dimensions.items():
            require(isinstance(entry, dict), "Invalid rubric dimension", 422)
            self.keys(entry, ("score", "evidence"))
            require(
                isinstance(entry["evidence"], str)
                and 0 < len(entry["evidence"].strip()) <= 10000,
                "Expected nonempty evidence text (maximum 10000 characters)",
                422,
            )
            result[name] = {
                "score": score(entry["score"]),
                "evidence": entry["evidence"],
            }
        weighted = sum(
            result[name]["score"] * weight for name, weight in weights.items()
        )
        require(
            abs(weighted - overall) <= Decimal(".01"),
            "Overall score must match weighted rubric",
            422,
        )
        return result

    def wf06(self, data, payload):
        self.keys(data)
        require(self.j["state"] == "INTERVIEW_READY")
        self.transition("AI_INTERVIEW")
        key = self.attempt("INTERVIEW", 1)
        return {
            "status": "assigned",
            "stage_attempt_id": str(key),
            "interviews": self.assign_interviews(key),
        }

    def role_skills(self, role_id):
        return list(
            self.db.execute(
                sa.select(t.skill.c.name)
                .join(t.role_skill, t.role_skill.c.skill_id == t.skill.c.id)
                .where(t.role_skill.c.role_id == role_id)
                .order_by(t.skill.c.id)
            ).scalars()
        )

    def assign_interviews(self, attempt_id):
        from backend.journey.external import is_external

        if is_external("interview"):
            # The external engine (PluginLive) writes and scores ONE AI interview per
            # attempt. Record its placeholder assignment (no AI call) so the signed
            # callback can be matched by scenario_id; the provenance row says no model was used.
            run = self.add(
                t.ai_run, workflow="WF-06", prompt_id="EXTERNAL", prompt_version="1",
                model="external-engine", input_hash=str(attempt_id),
                output={"external": True}, latency_ms=0, input_tokens=0, output_tokens=0,
            )
            assignments = []
            for seq in (1,):
                scenario = f"external:{attempt_id}:{seq}"
                self.add(interview_assignment, stage_attempt_id=attempt_id, seq=seq,
                         scenario_id=scenario, run_id=run,
                         script={"external": True, "questions": []})
                assignments.append({"seq": seq, "scenario_id": scenario, "external": True})
            return assignments
        require(self.generate is not None, "AI generation is not configured", 503)
        role = self.one(t.role, t.role.c.id == self.j["target_role_id"])
        from db.schema_v8 import role_profile

        profile = (
            self.db.execute(
                sa.select(role_profile).where(role_profile.c.role_id == role["id"])
            )
            .mappings()
            .first()
        )
        definitions = (
            self.db.execute(
                sa.select(t.jd_assessment_def)
                .where(t.jd_assessment_def.c.role_id == role["id"])
                .order_by(t.jd_assessment_def.c.seq)
            )
            .mappings()
            .all()
        )
        require(
            len(definitions) == 2, "Two role-specific JD definitions are required", 422
        )
        scripts = (
            self.db.execute(
                sa.select(interview_assignment.c.script)
                .join(
                    t.stage_attempt,
                    t.stage_attempt.c.id == interview_assignment.c.stage_attempt_id,
                )
                .where(t.stage_attempt.c.journey_id == self.j["id"])
                .order_by(t.stage_attempt.c.cycle_no, interview_assignment.c.seq)
            )
            .scalars()
            .all()
        )
        previous = [q["question"] for script in scripts for q in script["questions"]]
        assignments = []
        for definition in definitions:
            result = self.generate(
                "P3",
                {
                    "role": (
                        f'{role["name"]}: {definition["title"]}\n'
                        + (profile["jd_text"] if profile else "")
                    )[:4000],
                    "skills": self.role_skills(role["id"]),
                    "previous_questions": list(previous),
                },
            )
            script = result["output"]
            scenario = f'{result["run_id"]}:{definition["seq"]}'
            self.add(
                interview_assignment,
                stage_attempt_id=attempt_id,
                seq=definition["seq"],
                scenario_id=scenario,
                run_id=identifier(result["run_id"]),
                script=script,
            )
            assignments.append(
                {
                    "seq": definition["seq"],
                    "scenario_id": scenario,
                    "run_id": result["run_id"],
                    "script": script,
                }
            )
            previous.extend(q["question"] for q in script["questions"])
        return assignments

    def wf05(self, data, payload):
        return self.learning_assign(data, "A")

    def wf08(self, data, payload):
        return self.learning_assign(data, "B")

    def learning_assign(self, data, track):
        self.keys(data, optional=("stage_attempt_id",))
        require(self.j["state"] == "LEARNING_" + track)
        stage = "JD" if track == "A" else "INTERVIEW"
        attempt = (
            self.db.execute(
                sa.select(t.stage_attempt)
                .where(
                    t.stage_attempt.c.journey_id == self.j["id"],
                    t.stage_attempt.c.stage == stage,
                )
                .order_by(t.stage_attempt.c.cycle_no.desc())
            )
            .mappings()
            .first()
        )
        require(
            attempt is not None and attempt["decision"] == "LEARNING_" + track,
            "No failed stage available",
        )
        if "stage_attempt_id" in data:
            require(
                identifier(data["stage_attempt_id"]) == attempt["id"],
                "Stale stage attempt",
            )
        existing = (
            self.db.execute(
                sa.select(t.learning_plan).where(
                    t.learning_plan.c.stage_attempt_id == attempt["id"]
                )
            )
            .mappings()
            .first()
        )
        if existing and existing["status"] != "REGENERATE":
            return {
                "status": "pending",
                "plan_id": str(existing["id"]),
                "provider": "pending",
            }
        # Reconstruct the gate from its frozen configuration, not caller hours.
        cfg = rules.RulesConfig(**attempt["config_used"])
        if track == "A":
            values = (
                self.db.execute(
                    sa.select(t.assessment_attempt.c.score).where(
                        t.assessment_attempt.c.stage_attempt_id == attempt["id"]
                    )
                )
                .scalars()
                .all()
            )
        else:
            from backend.governance.reviews import effective

            values = [r["effective_score"] for r in effective(self.db, attempt["id"])]
        if len(values) == 1:
            values = values * 2  # one external role-based test / AI interview decided this gate on its own
        require(len(values) == 2, "Stage scores incomplete")
        gate = (rules.jd_gate if track == "A" else rules.interview_gate)(*values, cfg)
        require(
            gate["decision"] == "LEARNING_" + track, "Stage does not require learning"
        )
        target = Decimal(str(gate["hours"]))
        modules = (
            self.db.execute(
                sa.select(t.learning_module)
                .where(
                    t.learning_module.c.role_id == self.j["target_role_id"],
                    t.learning_module.c.track.in_((track, "BOTH")),
                )
                .order_by(t.learning_module.c.id)
            )
            .mappings()
            .all()
        )
        modules = self.rank_learning_modules(modules, attempt, track)
        if sum((m["hours"] for m in modules), Decimal(0)) < target:
            return {"status": "blocked", "reason": "insufficient_catalogue_hours"}
        due_date = (
            t.now()
            + timedelta(days=math.ceil(float(target / self.cfg.weekly_hours)) * 7)
        ).date()
        if existing:
            plan_id = existing["id"]
            self.db.execute(
                t.learning_plan.update()
                .where(t.learning_plan.c.id == plan_id)
                .values(
                    target_hours=target,
                    status="ASSIGNED",
                    quiz_passed=False,
                    completed_at=None,
                    due_date=due_date,
                )
            )
        else:
            plan_id = self.add(
                t.learning_plan,
                journey_id=self.j["id"],
                stage_attempt_id=attempt["id"],
                track=track,
                target_hours=target,
                status="ASSIGNED",
                due_date=due_date,
            )
        remaining = target
        allocated = Decimal(0)
        for seq, module in enumerate(modules, 1):
            hours = min(remaining, module["hours"])
            self.add(
                t.learning_plan_item,
                plan_id=plan_id,
                module_id=module["id"],
                seq=seq,
                hours=hours,
                progress_pct=0,
                week_no=1 + int(allocated // Decimal(str(self.cfg.weekly_hours))),
            )
            allocated += hours
            remaining -= hours
            if remaining <= 0:
                break
        return {
            "status": "pending",
            "plan_id": str(plan_id),
            "target_hours": float(target),
            "provider": "pending",
        }

    def rank_learning_modules(self, modules, attempt, track):
        """Weakest measured role skills first; unmeasured skills follow, never score zero.

        Interview dimensions are not skill IDs. Track B therefore uses the latest
        closed JD evidence rather than inventing a rubric-to-skill mapping.
        """
        jd_id = attempt["id"]
        if track == "B":
            jd_id = self.db.execute(
                sa.select(t.stage_attempt.c.id)
                .where(
                    t.stage_attempt.c.journey_id == self.j["id"],
                    t.stage_attempt.c.stage == "JD",
                    t.stage_attempt.c.closed_at.is_not(None),
                )
                .order_by(t.stage_attempt.c.cycle_no.desc())
                .limit(1)
            ).scalar_one_or_none()
        rows = self.db.execute(
            sa.select(
                t.skill_score.c.skill_id,
                t.skill_score.c.score,
                t.skill_score.c.max_score,
            )
            .join(
                t.assessment_attempt,
                t.skill_score.c.assessment_attempt_id == t.assessment_attempt.c.id,
            )
            .where(t.assessment_attempt.c.stage_attempt_id == jd_id)
        ).mappings()
        scores = {}
        for row in rows:
            scores.setdefault(row["skill_id"], []).append(
                row["score"] * Decimal(100) / row["max_score"]
            )
        averages = {key: sum(values) / len(values) for key, values in scores.items()}
        if track == "B":
            from db.schema_v8 import role_profile

            profile = (
                self.db.execute(
                    sa.select(role_profile).where(
                        role_profile.c.role_id == self.j["target_role_id"]
                    )
                )
                .mappings()
                .first()
            )
            if profile:
                from db.schema_v9 import override

                measured = {}
                for interview in self.db.execute(
                    sa.select(t.interview_attempt.c.id).where(
                        t.interview_attempt.c.stage_attempt_id == attempt["id"]
                    )
                ).scalars():
                    human = self.db.scalar(
                        sa.select(override.c.dimensions)
                        .where(override.c.interview_id == interview)
                        .order_by(override.c.created_at.desc(), override.c.id.desc())
                        .limit(1)
                    )
                    values = (
                        open_json(human).items()
                        if human
                        else self.db.execute(
                            sa.select(
                                t.interview_dimension_score.c.dimension,
                                t.interview_dimension_score.c.score,
                            ).where(
                                t.interview_dimension_score.c.interview_attempt_id
                                == interview
                            )
                        ).all()
                    )
                    for dimension, value in values:
                        measured.setdefault(dimension, []).append(Decimal(str(value)))
                dimensions = [
                    (key, sum(values) / len(values)) for key, values in measured.items()
                ]
                for dimension, value in dimensions:
                    for key in profile["rubric_skills"].get(dimension, []):
                        key = identifier(key)
                        averages[key] = min(averages.get(key, Decimal(100)), value)
        weights = dict(
            self.db.execute(
                sa.select(t.role_skill.c.skill_id, t.role_skill.c.weight).where(
                    t.role_skill.c.role_id == self.j["target_role_id"]
                )
            ).all()
        )
        # UUID tie-breaks preserve stable ordering for score-only integrations too.
        return sorted(
            modules,
            key=lambda module: (
                module["skill_id"] not in averages,
                averages.get(module["skill_id"], Decimal(100)),
                (
                    -weights.get(module["skill_id"], Decimal(0))
                    if averages
                    else Decimal(0)
                ),
                str(module["id"]),
            ),
        )

    def wf09(self, data, payload):
        completing = payload.event == "learning.completed"
        self.keys(
            data, ("plan_id", "progress", "quiz_passed") if completing else ("plan_id",)
        )
        plan = self.one(
            t.learning_plan, t.learning_plan.c.id == identifier(data["plan_id"])
        )
        require(plan["journey_id"] == self.j["id"], "Plan belongs to another journey")
        require(self.j["state"] == "LEARNING_" + plan["track"])
        attempt = self.one(
            t.stage_attempt, t.stage_attempt.c.id == plan["stage_attempt_id"]
        )
        latest = self.db.execute(
            sa.select(sa.func.max(t.stage_attempt.c.cycle_no)).where(
                t.stage_attempt.c.journey_id == self.j["id"],
                t.stage_attempt.c.stage == attempt["stage"],
            )
        ).scalar_one()
        require(attempt["cycle_no"] == latest, "Stale learning plan")
        if completing:
            require(
                type(data["quiz_passed"]) is bool
                and isinstance(data["progress"], list),
                "Expected progress list and quiz boolean",
                422,
            )
            items = {
                i["id"]: i
                for i in self.db.execute(
                    sa.select(t.learning_plan_item).where(
                        t.learning_plan_item.c.plan_id == plan["id"]
                    )
                ).mappings()
            }
            seen = set()
            for entry in data["progress"]:
                require(isinstance(entry, dict), "Invalid progress entry", 422)
                self.keys(entry, ("item_id", "progress_pct"))
                key = identifier(entry["item_id"])
                require(
                    key in items and key not in seen, "Invalid or duplicate item", 422
                )
                seen.add(key)
                pct = score(entry["progress_pct"])
                require(
                    pct >= items[key]["progress_pct"], "Progress cannot decrease", 422
                )
                self.db.execute(
                    t.learning_plan_item.update()
                    .where(t.learning_plan_item.c.id == key)
                    .values(
                        progress_pct=pct, completed_at=t.now() if pct == 100 else None
                    )
                )
            completed = self.db.execute(
                sa.select(
                    sa.func.sum(
                        t.learning_plan_item.c.hours
                        * t.learning_plan_item.c.progress_pct
                        / 100
                    )
                ).where(t.learning_plan_item.c.plan_id == plan["id"])
            ).scalar_one() or Decimal(0)
            eligible, reason = rules.learning_completion_eligible(
                completed,
                plan["target_hours"],
                data["quiz_passed"],
                self.cfg.completion_pct,
            )
            self.db.execute(
                t.learning_plan.update()
                .where(t.learning_plan.c.id == plan["id"])
                .values(
                    quiz_passed=data["quiz_passed"],
                    status="COMPLETED" if eligible else "IN_PROGRESS",
                    completed_at=t.now() if eligible else None,
                )
            )
            return {"status": "completed" if eligible else "blocked", "reason": reason}
        require(
            plan["status"] == "COMPLETED" and plan["quiz_passed"] is True,
            "Learning must be completed before retry",
        )
        last = attempt["closed_at"]
        # The existing pure retry rule compares naive UTC timestamps.
        if last is not None and last.tzinfo is not None:
            last = last.astimezone(timezone.utc).replace(tzinfo=None)
        from db.schema_v8 import mentor_release

        release = self.db.scalar(
            sa.select(mentor_release.c.id).where(
                mentor_release.c.stage_attempt_id == attempt["id"]
            )
        )
        failures = self.db.scalar(
            sa.select(sa.func.count())
            .select_from(t.stage_attempt)
            .where(
                t.stage_attempt.c.journey_id == self.j["id"],
                t.stage_attempt.c.stage == attempt["stage"],
                t.stage_attempt.c.decision.in_(("LEARNING_A", "LEARNING_B")),
            )
        )
        allowed, reason = rules.next_cycle_allowed(
            JourneyState(self.j["state"]),
            failures,
            max_cycles=(
                max(int(self.cfg.max_cycles), failures + 1)
                if release
                else int(self.cfg.max_cycles)
            ),
            cooloff_days=float(self.cfg.cooloff_days),
            last_attempt_at=last,
            learning_completed=True,
        )
        if not allowed:
            return {"status": "blocked", "reason": reason}
        cycle = attempt["cycle_no"] + 1
        self.transition("JD_ASSESSMENT" if plan["track"] == "A" else "AI_INTERVIEW")
        self.db.execute(
            t.journey.update()
            .where(t.journey.c.id == self.j["id"])
            .values(current_cycle=cycle)
        )
        key = self.attempt(attempt["stage"], cycle)
        result = {"status": "assigned", "stage_attempt_id": str(key), "cycle": cycle}
        if attempt["stage"] == "INTERVIEW":
            result["interviews"] = self.assign_interviews(key)
        return result

    def wf10(self, data, payload):
        self.keys(data, optional=("narrative",))
        psychometric = self.db.execute(
            sa.select(t.psychometric_result.c.fit_score)
            .where(t.psychometric_result.c.candidate_id == self.j["candidate_id"])
            .order_by(
                t.psychometric_result.c.taken_at.desc(),
                t.psychometric_result.c.created_at.desc(),
            )
            .limit(1)
        ).scalar_one_or_none()
        components = {}
        for stage in ("JD", "INTERVIEW"):
            components[stage] = self.db.execute(
                sa.select(t.stage_attempt.c.avg_score)
                .where(
                    t.stage_attempt.c.journey_id == self.j["id"],
                    t.stage_attempt.c.stage == stage,
                    t.stage_attempt.c.closed_at.is_not(None),
                )
                .order_by(t.stage_attempt.c.cycle_no.desc())
                .limit(1)
            ).scalar_one_or_none()
        result = rules.readiness(
            psychometric,
            components["JD"],
            components["INTERVIEW"],
            self.cfg,
            role_fit=self.j["state"] in ("ROLE_FIT", "JOB_MATCHING"),
        )
        narrative = None
        if data.get("narrative") is True:
            require(self.generate is not None, "AI generation is not configured", 503)
            role = (
                self.one(t.role, t.role.c.id == self.j["target_role_id"])
                if self.j["target_role_id"]
                else None
            )
            latest_jd = self.db.scalar(
                sa.select(t.stage_attempt.c.id)
                .where(
                    t.stage_attempt.c.journey_id == self.j["id"],
                    t.stage_attempt.c.stage == "JD",
                    t.stage_attempt.c.closed_at.is_not(None),
                )
                .order_by(t.stage_attempt.c.cycle_no.desc())
                .limit(1)
            )
            gaps = {
                name: float(max(Decimal(0), Decimal(90) - Decimal(str(value))))
                for name, value in self.db.execute(
                    sa.select(
                        t.skill.c.name,
                        sa.func.avg(
                            100 * t.skill_score.c.score / t.skill_score.c.max_score
                        ),
                    )
                    .select_from(t.skill_score.join(t.skill).join(t.assessment_attempt))
                    .where(t.assessment_attempt.c.stage_attempt_id == latest_jd)
                    .group_by(t.skill.c.name)
                )
            }
            generated = self.generate(
                "P5",
                {
                    "readiness": result["ri"],
                    "skill_gaps": gaps,
                    "context": f"Role: {role['name'] if role else 'Not selected'}. State: {self.j['state']}. Gap: {result['gap_points']} points; {result['gap_hours']} hours; ETA {result['eta_days']} days.",
                },
            )
            narrative = generated["output"]["summary"]
        snapshot_id = self.add(
            t.readiness_snapshot,
            journey_id=self.j["id"],
            narrative=narrative,
            **{key: value for key, value in result.items() if key != "provisional"},
        )
        from db.schema_v8 import snapshot_detail

        self.db.execute(
            snapshot_detail.insert().values(
                snapshot_id=snapshot_id, provisional=result["provisional"]
            )
        )
        self.db.execute(
            t.journey.update()
            .where(t.journey.c.id == self.j["id"])
            .values(ri_latest=result["ri"], updated_at=t.now())
        )
        return {"status": "completed", "snapshot_id": str(snapshot_id), **result}

    def wf11(self, data, payload):
        self.keys(data, ("ranked_jobs",) if payload.event == "jobs.ranked" else ())
        require(
            self.j["state"] in ("ROLE_FIT", "JOB_MATCHING"),
            "Role Fit required for jobs",
        )
        if self.j["state"] == "ROLE_FIT":
            self.transition("JOB_MATCHING")
        from backend.automation.jobs import match

        return match(self, data.get("ranked_jobs"))

    def wf12(self, data, payload):
        self.keys(data)
        require(
            self.j["state"] == "JOB_MATCHING", "Job matching required before dispatch"
        )
        from backend.automation.jobs import dispatch

        return dispatch(self)

    def wf13(self, data, payload):
        self.keys(data)
        from db.schema_v8 import notification

        key = f"nudge:{self.j['id']}:{t.now().date().isoformat()}"
        existing = self.db.scalar(
            sa.select(notification.c.id).where(notification.c.dedupe_key == key)
        )
        if not existing:
            self.add(
                notification,
                candidate_id=self.j["candidate_id"],
                journey_id=self.j["id"],
                dedupe_key=key,
                message="Your journey is waiting. Sign in to review your next step or contact your mentor.",
            )
        return {"status": "completed", "channel": "in_app"}

    def wf14(self, data, payload):
        self.keys(data)
        return {"status": "blocked", "reason": "manual_reconciliation_required"}
