"""Governed event triage and receipt-only recovery; never executes workflows."""

import hashlib
from backend.governance.crypto import open_text, open_json, seal_json
from datetime import datetime, timezone
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from backend.ai.admin import admin_identity
from backend.app.core import get_session_factory
from backend.events.api import canonical_id, representation
from db.schema_v1 import event_log
from db.schema_v2 import ai_request
from db.schema_v3 import automation_receipt
from db.schema_v7 import event_inbox

router = APIRouter(
    prefix="/admin/journey/events",
    tags=["admin events"],
    dependencies=[Depends(admin_identity)],
)
Status = Literal["pending", "processing", "succeeded", "failed", "reconciliation"]


class Reconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    incident_reference: str = Field(min_length=1, max_length=200, pattern=r"\S")


def response(content):
    return JSONResponse(content=content, headers={"Cache-Control": "no-store"})


def find_event(db, event_id):
    row = (
        db.execute(sa.select(event_inbox).where(event_inbox.c.id == event_id))
        .mappings()
        .first()
    )
    if row is None:
        raise HTTPException(404, "Event not found")
    return row


@router.get("")
def list_events(
    status: Status | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
):
    try:
        with get_session_factory()() as db:
            statement = sa.select(event_inbox)
            if status is not None:
                statement = statement.where(event_inbox.c.status == status)
            rows = db.execute(
                statement.order_by(event_inbox.c.created_at, event_inbox.c.id)
                .limit(limit)
                .offset(offset)
            ).mappings()
            # Queue inspection deliberately omits candidate payloads and outcomes.
            items = [
                {k: v for k, v in representation(row).items() if k != "outcome"}
                for row in rows
            ]
            return response({"items": items, "limit": limit, "offset": offset})
    except SQLAlchemyError:
        raise HTTPException(503, "Event database temporarily unavailable") from None


@router.post("/{event_id}/reconcile")
async def reconcile(event_id: str, request: Request):
    canonical_id(event_id)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Reconciliation request too large")
        body.extend(chunk)
    try:
        values = Reconciliation.model_validate_json(bytes(body))
    except ValueError:
        raise HTTPException(422, "Supply an incident_reference only") from None
    try:
        with get_session_factory().begin() as db:
            row = find_event(db, event_id)
            if row["status"] not in {"processing", "reconciliation"}:
                raise HTTPException(409, "Only unresolved events can be reconciled")
            if (
                hashlib.sha256(open_text(row["payload"]).encode()).hexdigest()
                != row["payload_hash"]
            ):
                raise HTTPException(409, "Stored event integrity failure; escalate")
            key = str(uuid5(NAMESPACE_URL, f"automation-request:{event_id}"))
            receipts = []
            for table, identifier in (
                (automation_receipt, event_id),
                (ai_request, key),
            ):
                receipt = (
                    db.execute(sa.select(table).where(table.c.request_id == identifier))
                    .mappings()
                    .first()
                )
                if receipt is None:
                    continue
                if receipt["request_hash"] != row["payload_hash"]:
                    raise HTTPException(409, "Receipt integrity conflict; escalate")
                if receipt["status_code"] is not None:
                    if (
                        not 200 <= receipt["status_code"] <= 599
                        or receipt["response"] is None
                    ):
                        raise HTTPException(409, "Invalid receipt; escalate")
                    receipts.append(
                        (receipt["status_code"], open_json(receipt["response"]))
                    )
            if not receipts:
                raise HTTPException(
                    409, "No completed receipt; keep blocked and escalate"
                )
            if any(item != receipts[0] for item in receipts):
                raise HTTPException(409, "Completed receipts disagree; escalate")
            code, outcome = receipts[0]
            status = "succeeded" if code < 300 else "failed"
            changed = db.execute(
                event_inbox.update()
                .where(
                    event_inbox.c.id == event_id, event_inbox.c.status == row["status"]
                )
                .values(
                    status=status,
                    status_code=code,
                    outcome=seal_json(outcome),
                    finished_at=datetime.now(timezone.utc),
                )
            )
            if changed.rowcount != 1:
                raise HTTPException(
                    409, "Event changed concurrently; inspect current status"
                )
            db.execute(
                event_log.insert().values(
                    journey_id=None,
                    actor="admin-api",
                    event_type="event.reconciled",
                    payload={
                        "event_id": event_id,
                        "previous_status": row["status"],
                        "status": status,
                        "status_code": code,
                        "incident_reference": values.incident_reference,
                    },
                )
            )
            result = representation(find_event(db, event_id))
        return response(result)
    except SQLAlchemyError:
        raise HTTPException(503, "Event database temporarily unavailable") from None
