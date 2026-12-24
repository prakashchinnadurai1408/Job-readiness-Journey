"""LMS V1 learning integration: plan modules live in LMS V1 (bankingjobreadiness).

A learning module whose content_url is ``<LMS_V1_APP_URL>/modules/<uuid>`` is an LMS V1 module.
For those modules this app never takes self-reported progress. Instead:

* "Start learning" asks the LMS V1 bridge (edge function ``jr-lms-bridge``) for a one-time
  sign-in link to that module; the bridge links the student to an LMS V1 learner (matched by
  email, then mobile; created if missing) and grants the module first.
* ``python -m backend.journey.lms`` (the lms-sync worker) assigns every active plan's modules in
  LMS V1, reads module progress and quiz results, and records them through the same WF-09
  ``learning.completed`` event the in-app learning check uses, so the existing completion,
  cool-off and retake rules decide when the next attempt unlocks.
* The same worker generates LMS V1 courses for chosen roles with too few catalogue hours
  (``backend/journey/courses.py``, ``LMS_V1_COURSE_GENERATION=on``).

Bridge calls are HMAC-signed with LMS_V1_BRIDGE_SECRET over ``timestamp.request_id.body``.
"""

import argparse
import hashlib
import hmac
import json
import logging
import os
import re
import time
from decimal import Decimal
from uuid import uuid4

import httpx
import sqlalchemy as sa

from db import schema_v1 as t

logger = logging.getLogger("journey.lms")
QUIZ_PASS_PCT = 80  # same pass mark as the in-app learning check
_MODULE_PATH = re.compile(r"^/modules/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$", re.I)


class LmsError(Exception):
    """A bridge refusal (4xx, message is safe to show) or an outage (status None / 5xx)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message

    @property
    def user_facing(self):
        return self.status is not None and 400 <= self.status < 500


def app_url():
    return os.getenv("LMS_V1_APP_URL", "").rstrip("/")


def module_id(content_url):
    """The LMS V1 module UUID behind a catalogue URL, or None for any other link."""
    base = app_url()
    if not base or not content_url or not content_url.startswith(base + "/"):
        return None
    match = _MODULE_PATH.match(content_url[len(base):])
    return match.group(1).lower() if match else None


def _config():
    names = ("LMS_V1_FUNCTIONS_URL", "LMS_V1_ANON_KEY", "LMS_V1_BRIDGE_SECRET")
    values = {name: os.getenv(name, "") for name in names}
    missing = [name for name, value in values.items() if not value]
    if missing or not app_url():
        raise LmsError(None, "LMS V1 integration is not configured: " + ", ".join(missing or ["LMS_V1_APP_URL"]))
    return values


def signature(secret, timestamp, request_id, body):
    message = f"{timestamp}.{request_id}.".encode() + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def call(action, payload, transport=None, timeout=30):
    cfg = _config()
    body = json.dumps(dict(payload, action=action), separators=(",", ":")).encode()
    timestamp, request_id = str(int(time.time())), str(uuid4())
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + cfg["LMS_V1_ANON_KEY"],
        "apikey": cfg["LMS_V1_ANON_KEY"],
        "x-jr-timestamp": timestamp,
        "x-jr-request-id": request_id,
        "x-jr-signature": signature(cfg["LMS_V1_BRIDGE_SECRET"], timestamp, request_id, body),
    }
    url = cfg["LMS_V1_FUNCTIONS_URL"].rstrip("/") + "/jr-lms-bridge"
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.post(url, content=body, headers=headers)
    except httpx.HTTPError:
        raise LmsError(None, "LMS V1 is not reachable") from None
    try:
        result = response.json()
    except ValueError:
        result = {}
    if response.status_code != 200:
        raise LmsError(response.status_code, str(result.get("error") or "LMS V1 bridge error")[:300])
    return result


def learner(db, candidate_id):
    row = (
        db.execute(
            sa.select(
                t.candidate.c.email,
                t.candidate.c.phone,
                t.candidate.c.name,
                t.institution.c.name.label("institute"),
            )
            .select_from(t.candidate)
            .outerjoin(t.batch, t.batch.c.id == t.candidate.c.batch_id)
            .outerjoin(t.institution, t.institution.c.id == t.batch.c.institution_id)
            .where(t.candidate.c.id == candidate_id)
        )
        .mappings()
        .first()
    )
    if not row or not row["email"]:
        raise LmsError(422, "Your journey account has no email to link to LMS V1")
    return dict(
        email=row["email"],
        mobile=row["phone"] or "",
        name=row["name"] or "",
        institute=row["institute"] or "",
    )


def launch_url(db, candidate_id, lms_module_id, transport=None):
    result = call("launch", dict(learner=learner(db, candidate_id), module_id=lms_module_id), transport)
    url = result.get("url") or ""
    if not url.startswith("https://"):
        raise LmsError(502, "LMS V1 did not return a sign-in link")
    return url


def quiz_passed(modules):
    """Mean of the best in-window quiz score of every attempted plan module reaches the pass mark."""
    scores = [m["best_quiz_pct"] for m in modules if m.get("best_quiz_pct") is not None]
    return bool(scores) and sum(scores) / len(scores) >= QUIZ_PASS_PCT


def plan_update(plan, items, modules):
    """WF-09 learning.completed data when LMS V1 shows new progress or a newly passed quiz, else None.

    items: [{id, progress_pct, lms_module_id}] (lms_module_id None for non-LMS modules).
    Progress never decreases and a quiz pass already recorded is never withdrawn.
    """
    by_module = {m["module_id"]: m for m in modules}
    progress, changed = [], False
    for item in items:
        current = Decimal(str(item["progress_pct"]))
        reported = by_module.get(item["lms_module_id"]) if item["lms_module_id"] else None
        value = max(current, Decimal(str(reported["progress_pct"]))) if reported else current
        changed |= value > current
        progress.append(dict(item_id=str(item["id"]), progress_pct=float(value)))
    passed = bool(plan["quiz_passed"]) or quiz_passed(modules)
    if not changed and passed == bool(plan["quiz_passed"]):
        return None
    return dict(plan_id=str(plan["id"]), progress=progress, quiz_passed=passed)


def active_plans(db, limit, after=None):
    stmt = (
        sa.select(t.learning_plan, t.journey.c.candidate_id)
        .join(t.journey, t.journey.c.id == t.learning_plan.c.journey_id)
        .where(
            t.learning_plan.c.status.in_(("ASSIGNED", "IN_PROGRESS")),
            # journey.state is an enum on PostgreSQL: compare literals, not a built string.
            sa.or_(
                *(
                    sa.and_(t.learning_plan.c.track == track, t.journey.c.state == "LEARNING_" + track)
                    for track in ("A", "B")
                )
            ),
        )
        .order_by(t.learning_plan.c.id)
        .limit(limit)
    )
    if after:
        stmt = stmt.where(t.learning_plan.c.id > after)
    return db.execute(stmt).mappings().all()


def plan_items(db, plan_id):
    rows = db.execute(
        sa.select(t.learning_plan_item.c.id, t.learning_plan_item.c.progress_pct, t.learning_module.c.content_url)
        .join(t.learning_module, t.learning_module.c.id == t.learning_plan_item.c.module_id)
        .where(t.learning_plan_item.c.plan_id == plan_id)
        .order_by(t.learning_plan_item.c.seq)
    ).mappings()
    return [dict(id=r["id"], progress_pct=r["progress_pct"], lms_module_id=module_id(r["content_url"])) for r in rows]


def sync_plan(factory, plan, transport=None):
    """Assign the plan's LMS V1 modules, read progress back and enqueue WF-09 if it moved."""
    from backend.journey.orchestration import enqueue

    with factory() as db:
        items = plan_items(db, plan["id"])
        lms_ids = sorted({i["lms_module_id"] for i in items if i["lms_module_id"]})
        if not lms_ids:
            return None
        person = learner(db, plan["candidate_id"])
    since = plan["created_at"].isoformat()
    result = call("sync", dict(learner=person, module_ids=lms_ids, since=since), transport)
    data = plan_update(plan, items, result.get("modules") or [])
    if data is None:
        return None
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]
    with factory.begin() as db:
        return enqueue(db, "WF-09", "learning.completed", plan["journey_id"], data, f"lms:{plan['id']}:{digest}")


def sync_all(factory, limit=200, transport=None):
    """One pass over every active plan; one plan's failure never stops the others."""
    counts = dict(plans=0, updated=0, failed=0)
    after = None
    while True:
        with factory() as db:
            plans = active_plans(db, limit, after)
        for plan in plans:
            counts["plans"] += 1
            try:
                if sync_plan(factory, plan, transport):
                    counts["updated"] += 1
            except LmsError as exc:
                counts["failed"] += 1
                logger.warning("lms sync plan=%s status=%s reason=%s", plan["id"], exc.status, exc.message)
        if len(plans) < limit:
            return counts
        after = plans[-1]["id"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="LMS V1 learning progress sync worker")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=float(os.getenv("LMS_SYNC_SECONDS", "300")))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    from backend.app.core import get_session_factory

    while True:
        try:
            from backend.journey import courses

            # Courses first: a newly ready course lets this pass's sync see the plan built from it.
            if courses.enabled():
                try:
                    logger.info("lms courses %s", courses.ensure_all(get_session_factory()))
                except Exception as exc:  # never let course generation stop progress sync
                    logger.error("lms courses failed: %s", type(exc).__name__)
            logger.info("lms sync %s", sync_all(get_session_factory()))
        except LmsError as exc:
            logger.error("lms sync stopped: %s", exc.message)
        except Exception as exc:
            # No tracebacks or messages: they can carry learner contact details.
            logger.error("lms sync failed: %s", type(exc).__name__)
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
