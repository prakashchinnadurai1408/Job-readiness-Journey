"""Deterministic, fictional F2 fixtures; run migrations before seeding.

Run ``python -m backend.seed`` with DATABASE_URL, or call ``seed(connection)``
inside a caller-owned transaction. Existing catalogue/configuration rows are
reused, never updated. An existing candidate ID or email skips that candidate's
entire fixture graph, so reruns cannot alter real or subsequently edited data.
Conflicting IDs elsewhere fail atomically rather than taking ownership of data.
"""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
import os
from uuid import UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from backend.app.rules import RulesConfig, interview_gate, jd_gate, readiness
from db.schema_v1 import metadata


_NAMESPACE = UUID("e11cc218-a9c8-50e7-90e3-eedc77f6f2a5")
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_ROLES = (
    ("Software Engineer", ("Python", "Algorithms", "SQL", "APIs", "Git", "Testing")),
    (
        "Data Analyst",
        (
            "Statistics",
            "Spreadsheets",
            "Visualisation",
            "Data Cleaning",
            "Reporting",
            "Analytics SQL",
        ),
    ),
    (
        "QA Engineer",
        (
            "Test Design",
            "Automation",
            "Regression Testing",
            "API Testing",
            "Defect Analysis",
            "Quality Metrics",
        ),
    ),
    (
        "Cloud Engineer",
        (
            "Linux",
            "Networking",
            "Containers",
            "Cloud Security",
            "Infrastructure as Code",
            "Monitoring",
        ),
    ),
    (
        "Business Analyst",
        (
            "Requirements",
            "Process Mapping",
            "Stakeholder Communication",
            "User Stories",
            "Domain Modelling",
            "Presentation",
        ),
    ),
)
_STATES = (
    "REGISTERED",
    "PSYCHOMETRIC_DONE",
    "ROLE_SELECTED",
    "JD_ASSESSMENT",
    "LEARNING_A",
    "INTERVIEW_READY",
    "AI_INTERVIEW",
    "LEARNING_B",
    "ROLE_FIT",
    "ROLE_FIT",
)
_DIMENSIONS = (
    "Role knowledge",
    "Problem solving",
    "Communication",
    "Confidence/Presence",
    "Structure (STAR)",
    "Culture/Behavioural fit",
)


def _id(key: str) -> UUID:
    return uuid5(_NAMESPACE, key)


def _insert(connection: Connection, table_name: str, key: str, **values) -> UUID:
    identifier = _id(key)
    connection.execute(
        metadata.tables[table_name]
        .insert()
        .values(
            id=identifier,
            created_at=_START,
            **values,
        )
    )
    return identifier


def _catalogue_row(connection: Connection, table_name: str, key: str, **values) -> UUID:
    """Reuse by natural key without changing the existing row."""
    table = metadata.tables[table_name]
    match = sa.and_(*(table.c[column] == value for column, value in values.items()))
    # Callers supply only natural-key columns here.
    existing = connection.scalar(sa.select(table.c.id).where(match))
    if existing is not None:
        return existing
    return _insert(connection, table_name, key, **values)


def _configuration(connection: Connection, role_id: UUID | None) -> RulesConfig:
    table = metadata.tables["config_threshold"]
    row = (
        connection.execute(
            sa.select(table).where(
                table.c.role_id == role_id if role_id else table.c.role_id.is_(None)
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        if role_id is not None:
            return _configuration(connection, None)
        cfg = RulesConfig()
        _insert(
            connection, "config_threshold", "config/global", role_id=None, **asdict(cfg)
        )
        return cfg
    return RulesConfig(**{name: row[name] for name in asdict(RulesConfig())})


def _snapshot(
    connection: Connection,
    key: str,
    journey_id: UUID,
    at: datetime,
    psych,
    jd,
    interview,
    cfg: RulesConfig,
    role_fit: bool = False,
) -> dict:
    result = readiness(psych, jd, interview, cfg, role_fit=role_fit)
    values = {name: value for name, value in result.items() if name != "provisional"}
    _insert(
        connection,
        "readiness_snapshot",
        key,
        journey_id=journey_id,
        narrative=(
            "Synthetic example: provisional readiness; complete the next stage."
            if result["provisional"]
            else "Synthetic example: review skills and assigned learning."
        ),
        **values,
    )
    table = metadata.tables["readiness_snapshot"]
    connection.execute(
        table.update().where(table.c.id == _id(key)).values(created_at=at)
    )
    return result


def _learning(
    connection: Connection,
    key: str,
    journey_id: UUID,
    stage_id: UUID,
    track: str,
    hours: float,
    modules: list[UUID],
    at: datetime,
    cfg: RulesConfig,
    complete: bool,
    variation: int,
) -> datetime:
    days = max(1, math.ceil(hours * 7 / float(cfg.weekly_hours)))
    finished = at + timedelta(days=days)
    eligible = max(finished, at + timedelta(days=float(cfg.cooloff_days)))
    plan_id = _insert(
        connection,
        "learning_plan",
        key,
        journey_id=journey_id,
        stage_attempt_id=stage_id,
        track=track,
        target_hours=hours,
        status="COMPLETED" if complete else "IN_PROGRESS",
        due_date=finished.date(),
        next_eligible_at=eligible,
        completed_at=finished if complete else None,
        quiz_passed=complete,
    )
    total = Decimal(str(hours))
    portion = (total / len(modules)).quantize(Decimal("0.001"))
    for index, module_id in enumerate(modules):
        item_hours = (
            portion
            if index < len(modules) - 1
            else total - portion * (len(modules) - 1)
        )
        progress = 100 if complete else (variation + index) % 3 * 25
        _insert(
            connection,
            "learning_plan_item",
            f"{key}/item/{index}",
            plan_id=plan_id,
            module_id=module_id,
            seq=index + 1,
            week_no=max(
                1, math.ceil(float(portion) * (index + 1) / float(cfg.weekly_hours))
            ),
            hours=item_hours,
            progress_pct=progress,
            completed_at=finished if complete else None,
        )
    return eligible + timedelta(days=1)


def _candidate(
    connection: Connection, index: int, catalogue: list[dict], batches: list[UUID]
) -> None:
    key = f"candidate/{index:03d}"
    email = f"candidate-{index:03d}@example.invalid"
    table = metadata.tables["candidate"]
    if (
        connection.scalar(
            sa.select(table.c.id).where(
                sa.or_(
                    table.c.id == _id(key),
                    table.c.email == email,
                )
            )
        )
        is not None
    ):
        return

    profile = index % len(_STATES)
    state = _STATES[profile]
    role = catalogue[(index // 10 + profile) % len(catalogue)]
    cfg = role["cfg"]
    selected = profile >= 2
    at = _START + timedelta(days=index % 20)
    candidate_id = _insert(
        connection,
        "candidate",
        key,
        batch_id=batches[index % len(batches)],
        name=f"Synthetic Candidate {index:03d}",
        email=email,
        education="Fictional graduate programme",
        location="Example City",
        consent_at=at,
    )
    journey_id = _insert(
        connection,
        "journey",
        f"{key}/journey",
        candidate_id=candidate_id,
        target_role_id=role["id"] if selected else None,
        state=state,
        current_cycle=1,
        updated_at=at,
    )
    psych = jd = interview = None
    _snapshot(
        connection,
        f"{key}/snapshot/registered",
        journey_id,
        at,
        psych,
        jd,
        interview,
        cfg,
    )
    if profile >= 1:
        at += timedelta(hours=1)
        psych = 35 + (index * 7) % 65
        psych_id = _insert(
            connection,
            "psychometric_result",
            f"{key}/psych",
            candidate_id=candidate_id,
            fit_score=psych,
            taken_at=at,
            traits={"analytical": psych, "synthetic": True},
            aptitude={"reasoning": psych},
            interests={"role": role["name"]},
        )
        role_index = catalogue.index(role)
        for rank in range(1, 4):
            recommended = catalogue[(role_index + rank - 1) % len(catalogue)]
            _insert(
                connection,
                "role_recommendation",
                f"{key}/recommendation/{rank}",
                psychometric_id=psych_id,
                role_id=recommended["id"],
                rank=rank,
                fit_pct=max(0, psych - (rank - 1) * 5),
                rationale="Fictional role mapping for demonstration only.",
                selected=selected and rank == 1,
            )
        _snapshot(
            connection,
            f"{key}/snapshot/psych",
            journey_id,
            at,
            psych,
            jd,
            interview,
            cfg,
        )

    cycle_latest = 1
    # The final profile demonstrates both learning loops and fresh retry items.
    retry = profile == 9 and cfg.max_cycles >= 2
    for stage in ("JD", "INTERVIEW"):
        if (stage == "JD" and profile < 4) or (stage == "INTERVIEW" and profile < 7):
            continue
        failed_final = profile == (4 if stage == "JD" else 7)
        cycles = 2 if retry else 1
        threshold = float(cfg.jd_pass if stage == "JD" else cfg.int_pass)
        for cycle in range(1, cycles + 1):
            cycle_latest = max(cycle_latest, cycle)
            passed = not failed_final and not (retry and cycle == 1)
            average = (
                threshold + (100 - threshold) * ((index % 5) / 4)
                if passed
                else threshold * (0.4 + (index % 7) * 0.075)
            )
            # Symmetric component scores keep the exact gate average visible.
            spread = min(1, average, 100 - average)
            scores = (round(average - spread, 3), round(average + spread, 3))
            gate = (jd_gate if stage == "JD" else interview_gate)(*scores, cfg)
            at += timedelta(hours=2)
            stage_key = f"{key}/{stage}/{cycle}"
            stage_id = _insert(
                connection,
                "stage_attempt",
                stage_key,
                journey_id=journey_id,
                stage=stage,
                cycle_no=cycle,
                avg_score=gate["avg"],
                decision=gate["decision"],
                threshold_used=gate["threshold"],
                config_used={name: float(value) for name, value in asdict(cfg).items()},
                started_at=at,
                closed_at=at + timedelta(hours=1),
            )
            for seq, score in enumerate(scores, 1):
                attempt_key = f"{stage_key}/attempt/{seq}"
                if stage == "JD":
                    attempt_id = _insert(
                        connection,
                        "assessment_attempt",
                        attempt_key,
                        stage_attempt_id=stage_id,
                        jd_def_id=role["defs"][seq - 1],
                        score=score,
                        question_set_id=f"synthetic/{attempt_key}",
                        started_at=at,
                        submitted_at=at + timedelta(minutes=30),
                        proctor_flags={"synthetic": True},
                    )
                    for skill_index, skill_id in enumerate(role["skills"]):
                        _insert(
                            connection,
                            "skill_score",
                            f"{attempt_key}/skill/{skill_index}",
                            assessment_attempt_id=attempt_id,
                            skill_id=skill_id,
                            score=score,
                            max_score=100,
                        )
                else:
                    attempt_id = _insert(
                        connection,
                        "interview_attempt",
                        attempt_key,
                        stage_attempt_id=stage_id,
                        seq=seq,
                        scenario_id=f"synthetic/{attempt_key}",
                        script={
                            "synthetic": True,
                            "summary": "Fictional practice interview",
                        },
                        overall_score=score,
                        rubric_version="synthetic-v1",
                        model_version="synthetic-no-ai",
                        submitted_at=at + timedelta(minutes=30),
                    )
                    for dimension in _DIMENSIONS:
                        _insert(
                            connection,
                            "interview_dimension_score",
                            f"{attempt_key}/{dimension}",
                            interview_attempt_id=attempt_id,
                            dimension=dimension,
                            score=score,
                            evidence="Fictional demonstration evidence.",
                        )
            at += timedelta(hours=1)
            if stage == "JD":
                jd = gate["avg"]
            else:
                interview = gate["avg"]
            _insert(
                connection,
                "event_log",
                f"{stage_key}/event",
                journey_id=journey_id,
                event_type=f"{stage}_GATE",
                actor="synthetic-seed",
                payload={**gate, "synthetic": True, "cycle": cycle},
            )
            _snapshot(
                connection,
                f"{stage_key}/snapshot",
                journey_id,
                at,
                psych,
                jd,
                interview,
                cfg,
                role_fit=gate["decision"] == "ROLE_FIT",
            )
            if "hours" in gate:
                track = "A" if stage == "JD" else "B"
                at = _learning(
                    connection,
                    f"{stage_key}/learning",
                    journey_id,
                    stage_id,
                    track,
                    gate["hours"],
                    role["modules"][track],
                    at,
                    cfg,
                    complete=retry and cycle == 1,
                    variation=index,
                )
    result = readiness(psych, jd, interview, cfg, role_fit=state == "ROLE_FIT")
    journey = metadata.tables["journey"]
    connection.execute(
        journey.update()
        .where(journey.c.id == journey_id)
        .values(
            ri_latest=result["ri"],
            current_cycle=cycle_latest,
            updated_at=at,
        )
    )
    _insert(
        connection,
        "event_log",
        f"{key}/state",
        journey_id=journey_id,
        event_type="SYNTHETIC_JOURNEY_SEEDED",
        actor="synthetic-seed",
        payload={"state": state, "synthetic": True},
    )


def _seed(connection: Connection) -> None:
    _configuration(connection, None)
    _catalogue_row(
        connection, "institution", "institution", name="Fictional Example Institute"
    )
    institution_id = connection.scalar(
        sa.select(metadata.tables["institution"].c.id).where(
            metadata.tables["institution"].c.name == "Fictional Example Institute"
        )
    )
    batches = [
        _catalogue_row(
            connection,
            "batch",
            f"batch/{index}",
            institution_id=institution_id,
            name=f"Synthetic Cohort {index + 1}",
        )
        for index in range(2)
    ]
    catalogue = []
    for name, skills in _ROLES:
        role_id = _catalogue_row(connection, "role", f"role/{name}", name=name)
        entry = {
            "id": role_id,
            "name": name,
            "skills": [],
            "defs": [],
            "modules": {"A": [], "B": []},
            "cfg": _configuration(connection, role_id),
        }
        for skill_name in skills:
            skill_id = _catalogue_row(
                connection, "skill", f"skill/{skill_name}", name=skill_name
            )
            entry["skills"].append(skill_id)
            _catalogue_row(
                connection,
                "role_skill",
                f"role/{name}/skill/{skill_name}",
                role_id=role_id,
                skill_id=skill_id,
            )
            for track in ("A", "B"):
                module_key = f"module/{name}/{skill_name}/{track}"
                module_id = connection.scalar(
                    sa.select(metadata.tables["learning_module"].c.id).where(
                        metadata.tables["learning_module"].c.id == _id(module_key)
                    )
                )
                if module_id is None:
                    module_id = _insert(
                        connection,
                        "learning_module",
                        module_key,
                        title=f"Synthetic {skill_name}: Track {track}",
                        skill_id=skill_id,
                        role_id=role_id,
                        hours=5 if track == "A" else 10,
                        track=track,
                        level="Practice",
                        content_url=f"https://example.invalid/{module_key}",
                    )
                else:
                    existing = (
                        connection.execute(
                            sa.select(metadata.tables["learning_module"]).where(
                                metadata.tables["learning_module"].c.id == module_id
                            )
                        )
                        .mappings()
                        .one()
                    )
                    if (
                        existing["role_id"],
                        existing["skill_id"],
                        existing["track"],
                    ) != (role_id, skill_id, track):
                        raise ValueError(
                            "Synthetic module ID conflicts with existing catalogue"
                        )
                entry["modules"][track].append(module_id)
        for seq in (1, 2):
            table = metadata.tables["jd_assessment_def"]
            definition = connection.scalar(
                sa.select(table.c.id).where(
                    table.c.role_id == role_id, table.c.seq == seq
                )
            )
            if definition is None:
                definition = _insert(
                    connection,
                    "jd_assessment_def",
                    f"jd/{name}/{seq}",
                    role_id=role_id,
                    seq=seq,
                    title=f"{name} JD assessment {seq}",
                    duration_min=45,
                    question_bank_id=f"synthetic/{name}/{seq}",
                )
            entry["defs"].append(definition)
        catalogue.append(entry)
    for index in range(200):
        _candidate(connection, index, catalogue, batches)


def seed(connection: Connection) -> None:
    """Add fixtures atomically, without committing the caller's transaction.

    A savepoint rolls back *all* seed work even if the caller catches an error.
    PostgreSQL and SQLite are supported; no DDL is issued here.
    """
    if not connection.in_transaction():
        raise ValueError("seed requires an active caller transaction")
    # sqlite3 legacy transaction mode otherwise RELEASEs an outermost savepoint
    # as a commit, despite SQLAlchemy's logical outer transaction being active.
    if (
        connection.dialect.name == "sqlite"
        and not connection.connection.driver_connection.in_transaction
    ):
        connection.exec_driver_sql("BEGIN")
    with connection.begin_nested():
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql(
                "SELECT set_config('journey.role', 'service', true)"
            )
        _seed(connection)


def main() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is required; run migrations before seeding.")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            seed(connection)
    except SQLAlchemyError:
        raise SystemExit(
            "Seed failed and was rolled back. Check DATABASE_URL and apply migrations first."
        ) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
