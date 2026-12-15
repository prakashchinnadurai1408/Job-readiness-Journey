"""Durable, single-attempt worker: python -m backend.events.worker.

Processing rows are deliberately never reclaimed, even after a process crash.
Operators must reconcile ambiguous executions rather than retry provider calls.
"""

import argparse
import hashlib
import logging
import time
from datetime import datetime, timezone

import sqlalchemy as sa
from fastapi import HTTPException

from backend.ai.api import get_ai_client
from backend.app.core import get_session_factory
from backend.automation.ai import execute_integrated
from backend.events.api import EventRequest
from db.schema_v7 import event_inbox
from backend.governance.crypto import open_text, seal_json

logger = logging.getLogger(__name__)


def claim_pending(factory):
    """Commit conditional ownership before returning any work to execute."""
    with factory.begin() as db:
        statement = (
            sa.select(event_inbox)
            .where(event_inbox.c.status == "pending")
            .order_by(event_inbox.c.created_at, event_inbox.c.id)
            .limit(1)
        )
        if db.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update(skip_locked=True)
        row = db.execute(statement).mappings().first()
        if row is None:
            return None
        claimed = db.execute(
            event_inbox.update()
            .where(event_inbox.c.id == row["id"], event_inbox.c.status == "pending")
            .values(status="processing", claimed_at=datetime.now(timezone.utc))
        )
        if claimed.rowcount != 1:
            return None
        result = dict(row)
    return result


def complete(factory, event_id, status, status_code, outcome):
    """Only lifecycle fields change; the accepted payload and hash stay immutable."""
    with factory.begin() as db:
        db.execute(
            event_inbox.update()
            .where(event_inbox.c.id == event_id, event_inbox.c.status == "processing")
            .values(
                status=status,
                status_code=status_code,
                outcome=seal_json(outcome),
                finished_at=datetime.now(timezone.utc),
            )
        )
        if status == "succeeded":
            from backend.journey.orchestration import followups

            followups(db, event_id, outcome)


def run_once(factory=None, client_factory=None):
    """Process at most one event. A claimed event is never automatically retried."""
    factory = factory if factory is not None else get_session_factory()
    client_factory = client_factory if client_factory is not None else get_ai_client
    row = claim_pending(factory)
    if row is None:
        return False
    try:
        raw = open_text(row["payload"]).encode("utf-8")
        if hashlib.sha256(raw).hexdigest() != row["payload_hash"]:
            raise ValueError("Stored event integrity failure")
        payload = EventRequest.model_validate_json(raw)
        status_code, outcome = execute_integrated(
            factory,
            client_factory,
            row["id"],
            row["payload_hash"],
            payload.workflow_id,
            payload,
        )
        status = "succeeded" if 200 <= status_code < 300 else "failed"
    except HTTPException as exc:
        status, status_code, outcome = "failed", exc.status_code, {"detail": exc.detail}
    except Exception:
        # Never log exception messages/tracebacks: they may contain payloads or keys.
        logger.error("Event execution requires reconciliation")
        status, status_code, outcome = (
            "reconciliation",
            None,
            {
                "detail": "Execution outcome is uncertain; manual reconciliation required"
            },
        )
    try:
        complete(factory, row["id"], status, status_code, outcome)
    except Exception:
        # A failed result write leaves 'processing', also permanently fail-closed.
        logger.error("Event result persistence failed; manual reconciliation required")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="Process at most one pending event"
    )
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    args = parser.parse_args(argv)
    if not 0 < args.poll_seconds < float("inf"):
        parser.error("--poll-seconds must be finite and positive")
    logging.basicConfig(level=logging.INFO)
    scheduled_at = 0
    while True:
        try:
            if not args.once and time.monotonic() - scheduled_at >= 60:
                from backend.journey.orchestration import schedule

                schedule(get_session_factory())
                scheduled_at = time.monotonic()
            worked = run_once()
        except Exception:
            logger.error("Event worker database unavailable; no execution attempted")
            worked = False
        if args.once:
            return
        if not worked:
            time.sleep(args.poll_seconds)


if __name__ == "__main__":
    main()
