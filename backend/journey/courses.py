"""Generated LMS V1 courses for roles whose learning catalogue is too small to build a plan.

Roles picked from the Behaviour report ("Behaviour report" family) usually have no learning modules, so
WF-05/WF-08 would answer ``blocked / insufficient_catalogue_hours`` and the student would wait forever.
Once per lms-sync pass (when ``LMS_V1_COURSE_GENERATION=on``) this module:

1. finds roles that an active journey has chosen and whose Track A (A + BOTH) or Track B (B + BOTH) hours
   are below the configured maximum (``a_max`` / ``b_max``);
2. asks the LMS V1 bridge to plan (``course_plan``) and write (``course_write``) a course for the role:
   a 30 h course with up to 2 YouTube videos per topic, "Practice tests – <role>" (30 h, BOTH) and
   "Mock interviews – <role>" (30 h, B);
3. registers the ready modules in the journey catalogue under one skill per role, and
4. re-requests WF-05/WF-08 for that role's journeys that sit in LEARNING_A/B without a plan.

Generation starts as soon as a student picks the role, so the course is normally ready before they fail
the role-based test. The bridge marks every generated module ``review_status=pending_review``: students use
it at once and admins review it in LMS V1.
"""

import logging
import os
from decimal import Decimal

import sqlalchemy as sa

from backend.journey import lms
from db import schema_v1 as t

logger = logging.getLogger("journey.courses")
ACTIVE_STATES = ("ROLE_SELECTED", "JD_ASSESSMENT", "LEARNING_A", "INTERVIEW_READY", "AI_INTERVIEW", "LEARNING_B")
TRACK_POOLS = {"A": ("A", "BOTH"), "B": ("B", "BOTH")}
WRITE_CALLS = 10  # course_write handles 5 topics per call (lesson + videos); 20 topics need 4, the rest absorb retries
BRIDGE_TIMEOUT = 290  # course_write runs 5 gateway calls together inside the Edge worker's 300 s


def enabled():
    return os.getenv("LMS_V1_COURSE_GENERATION", "").lower() == "on"


def pool_hours(db, role_id, track):
    return db.scalar(
        sa.select(sa.func.coalesce(sa.func.sum(t.learning_module.c.hours), 0)).where(
            t.learning_module.c.role_id == role_id, t.learning_module.c.track.in_(TRACK_POOLS[track])
        )
    ) or Decimal(0)


def roles_needing_course(db):
    """Roles chosen by an active journey whose catalogue cannot cover the largest plan of either track."""
    from backend.journey.portal_data import global_config

    rows = db.execute(
        sa.select(t.role.c.id, t.role.c.name)
        .where(
            t.role.c.id.in_(
                sa.select(t.journey.c.target_role_id).where(
                    t.journey.c.target_role_id.is_not(None), t.journey.c.state.in_(ACTIVE_STATES)
                )
            )
        )
        .order_by(t.role.c.name)
    ).mappings().all()
    needing = []
    for role in rows:
        cfg = global_config(db, role["id"])
        if pool_hours(db, role["id"], "A") < Decimal(str(cfg.a_max)) or pool_hours(db, role["id"], "B") < Decimal(str(cfg.b_max)):
            needing.append(dict(role))
    return needing


def register(db, role, modules):
    """Add the bridge's ready modules to the role's catalogue (once per URL); returns how many were added."""
    base = lms.app_url()
    name = ("Job readiness – " + role["name"])[:255]
    skill_id = db.scalar(sa.select(t.skill.c.id).where(t.skill.c.name == name))
    if skill_id is None:
        skill_id = db.scalar(sa.insert(t.skill).values(name=name, category="Generated course").returning(t.skill.c.id))
    have = set(db.scalars(sa.select(t.learning_module.c.content_url).where(t.learning_module.c.role_id == role["id"])))
    added = 0
    for module in modules:
        url = f"{base}/modules/{module['module_id']}"
        if not module.get("ready") or url in have or module.get("track") not in ("A", "B", "BOTH"):
            continue
        hours = Decimal(str(module["hours"]))
        if hours <= 0:
            continue
        db.execute(sa.insert(t.learning_module).values(
            title=str(module["title"])[:255], skill_id=skill_id, role_id=role["id"], hours=hours,
            level="Foundation", content_url=url, track=module["track"],
        ))
        added += 1
    return added


def rerequest_blocked_plans(db, role_id):
    """WF-05/WF-08 again for this role's journeys in LEARNING_A/B whose latest stage has no plan yet."""
    from backend.journey.orchestration import enqueue

    sent = 0
    for track, stage in (("A", "JD"), ("B", "INTERVIEW")):
        journeys = db.scalars(sa.select(t.journey.c.id).where(
            t.journey.c.target_role_id == role_id, t.journey.c.state == "LEARNING_" + track
        )).all()
        for journey_id in journeys:
            attempt = db.scalar(
                sa.select(t.stage_attempt.c.id)
                .where(t.stage_attempt.c.journey_id == journey_id, t.stage_attempt.c.stage == stage)
                .order_by(t.stage_attempt.c.cycle_no.desc())
                .limit(1)
            )
            has_plan = attempt and db.scalar(
                sa.select(t.learning_plan.c.id).where(t.learning_plan.c.stage_attempt_id == attempt)
            )
            if attempt and not has_plan:
                workflow = "WF-05" if track == "A" else "WF-08"
                enqueue(db, workflow, "learning.assign", journey_id, {}, f"course-ready:{attempt}")
                sent += 1
    return sent


def ensure_role(factory, role, transport=None):
    """Plan, write and register the role's generated course; returns the number of modules added."""
    result = lms.call("course_plan", dict(role=role["name"]), transport, timeout=BRIDGE_TIMEOUT)
    for _ in range(WRITE_CALLS):
        course = next((m for m in result.get("modules") or [] if m.get("kind") == "course"), None)
        # Lessons and YouTube videos come from the same calls; videos never hold back a ready course for long.
        if not course or (course.get("ready") and not course.get("pending_videos")):
            break
        result = lms.call("course_write", dict(role=role["name"]), transport, timeout=BRIDGE_TIMEOUT)
    with factory.begin() as db:
        added = register(db, role, result.get("modules") or [])
        retried = rerequest_blocked_plans(db, role["id"]) if added else 0
    logger.info("course role=%s added=%s retried=%s", role["id"], added, retried)
    return added


def ensure_all(factory, transport=None):
    """One pass; one role's failure (gateway, bridge) never stops the others. Off unless enabled()."""
    counts = dict(roles=0, added=0, failed=0)
    if not enabled():
        return counts
    with factory() as db:
        roles = roles_needing_course(db)
    for role in roles:
        counts["roles"] += 1
        try:
            counts["added"] += ensure_role(factory, role, transport)
        except lms.LmsError as exc:
            counts["failed"] += 1
            logger.warning("course role=%s status=%s reason=%s", role["id"], exc.status, exc.message)
    return counts
