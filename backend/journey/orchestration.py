"""Transactional follow-up events and bounded daily/weekly scheduling."""

import hashlib
import json
from uuid import NAMESPACE_URL, uuid5
from datetime import timedelta
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from db import schema_v1 as t
from db.schema_v7 import event_inbox
from db.schema_v9 import event_scope
from backend.governance.crypto import seal_text, open_text


def enqueue(db, workflow, event, journey_id, data, key):
    event_id = str(uuid5(NAMESPACE_URL, "job-readiness:" + str(key)))
    raw = json.dumps(
        dict(
            workflow_id=workflow,
            event=event,
            journey_id=str(journey_id) if journey_id else None,
            data=data,
        ),
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(raw.encode()).hexdigest()
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    db.execute(
        insert(event_inbox)
        .values(id=event_id, payload=seal_text(raw), payload_hash=digest)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    existing = db.scalar(
        sa.select(event_inbox.c.payload_hash).where(event_inbox.c.id == event_id)
    )
    if existing != digest:
        raise ValueError("Conflicting internal event identity")
    if journey_id:
        db.execute(
            insert(event_scope)
            .values(event_id=event_id, journey_id=journey_id)
            .on_conflict_do_nothing(index_elements=["event_id"])
        )
    return event_id


def followups(db, parent_id, outcome):
    row = (
        db.execute(sa.select(event_inbox).where(event_inbox.c.id == parent_id))
        .mappings()
        .one()
    )
    payload = json.loads(open_text(row["payload"]))
    workflow, journey = payload["workflow_id"], outcome.get("journey_id")
    if not journey or outcome.get("status") not in ("completed", "assigned"):
        return
    from uuid import UUID

    journey = UUID(journey)
    next_steps = []
    if workflow in ("WF-02", "WF-03", "WF-04", "WF-07", "WF-09"):
        next_steps.append(("WF-10", "readiness.requested", {"narrative": True}))
    state = outcome.get("state")
    if workflow in ("WF-04", "WF-07"):
        step = {
            "LEARNING_A": ("WF-05", "learning.assign"),
            "INTERVIEW_READY": ("WF-06", "interview.assign"),
            "LEARNING_B": ("WF-08", "learning.assign"),
            "ROLE_FIT": ("WF-11", "jobs.requested"),
        }.get(state)
        if step:
            next_steps.append((*step, {}))
    if workflow == "WF-11":
        next_steps.append(("WF-12", "dispatch.requested", {}))
    if (
        workflow == "WF-09"
        and payload["event"] == "learning.completed"
        and outcome.get("status") == "completed"
    ):
        next_steps.append(
            ("WF-09", "retry.requested", {"plan_id": payload["data"]["plan_id"]})
        )
    for child, event, data in next_steps:
        enqueue(db, child, event, journey, data, f"child:{parent_id}:{child}")


def schedule(factory, limit=200):
    """Repeatable time buckets; SQL selects only journeys not scheduled in a bucket.

    Each call drains another bounded page; IDs never depend on process memory.
    """

    now = t.now()
    day = now.date().isoformat()
    week = (now.date() - timedelta(days=now.weekday())).isoformat()
    created = 0
    with factory.begin() as db:
        # Anti-join deterministic UUIDs in Python over keyset pages, so already
        # scheduled early candidates cannot starve later candidates.
        cursor = None
        while created < limit:
            stmt = (
                sa.select(t.journey)
                .join(t.candidate)
                .where(t.candidate.c.name != "Erased candidate")
                .order_by(t.journey.c.id)
                .limit(limit)
            )
            if cursor:
                stmt = stmt.where(t.journey.c.id > cursor)
            rows = db.execute(stmt).mappings().all()
            if not rows:
                break
            for row in rows:
                cursor = row["id"]
                tasks = []
                if row["state"] in ("ROLE_FIT", "JOB_MATCHING"):
                    tasks.append(("WF-11", "jobs.requested", {}, "jobs:" + week))
                elif row["state"] in ("LEARNING_A", "LEARNING_B"):
                    plan = (
                        db.execute(
                            sa.select(t.learning_plan)
                            .where(
                                t.learning_plan.c.journey_id == row["id"],
                                t.learning_plan.c.status == "COMPLETED",
                            )
                            .order_by(t.learning_plan.c.created_at.desc())
                            .limit(1)
                        )
                        .mappings()
                        .first()
                    )
                    if plan:
                        tasks.append(
                            (
                                "WF-09",
                                "retry.requested",
                                {"plan_id": str(plan["id"])},
                                "retry:" + day,
                            )
                        )
                updated = row["updated_at"] or row["created_at"]
                if updated.date() <= now.date() - timedelta(days=3) and row[
                    "state"
                ] not in ("ROLE_FIT", "JOB_MATCHING"):
                    tasks.append(("WF-13", "nudge.requested", {}, "nudge:" + day))
                for workflow, event, data, bucket in tasks:
                    key = f"schedule:{row['id']}:{bucket}"
                    event_id = str(uuid5(NAMESPACE_URL, "job-readiness:" + key))
                    if db.scalar(
                        sa.select(event_inbox.c.id).where(event_inbox.c.id == event_id)
                    ):
                        continue
                    enqueue(db, workflow, event, row["id"], data, key)
                    created += 1
                if created >= limit:
                    break
    return created
