"""Authenticated durable publication; no canonical effects occur in HTTP requests."""

import hashlib
import hmac
import os
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, StrictStr, ValidationError
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core import get_session_factory
from backend.automation.api import AutomationRequest
from backend.automation.service import AutomationService
from db.schema_v7 import event_inbox
from db.schema_v9 import event_scope
from backend.governance.crypto import seal_text, open_text, open_json

router = APIRouter(prefix="/events", tags=["events"])
MAX_BODY = 262144


class EventRequest(AutomationRequest):
    model_config = ConfigDict(extra="forbid", strict=True)
    workflow_id: StrictStr


def authenticate(request: Request):
    token = os.getenv("EVENT_PUBLISH_TOKEN", "")
    if not token.strip():
        raise HTTPException(503, "Event authentication is not configured")
    authorization = request.headers.get("authorization", "")
    scheme, _, supplied = authorization.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        supplied.encode(), token.encode()
    ):
        raise HTTPException(
            401, "Invalid event credentials", headers={"WWW-Authenticate": "Bearer"}
        )


def canonical_id(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Expected canonical event UUID") from None
    return value


def representation(row):
    return jsonable_encoder(
        {
            key: open_json(row[key]) if key == "outcome" else row[key]
            for key in (
                "id",
                "status",
                "status_code",
                "outcome",
                "created_at",
                "claimed_at",
                "finished_at",
            )
        }
    )


async def publication(request: Request, _=Depends(authenticate)):
    event_id = canonical_id(request.headers.get("x-event-id", ""))
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "Event request too large")
        body.extend(chunk)
    raw = bytes(body)
    try:
        payload = EventRequest.model_validate_json(raw)
        text = raw.decode("utf-8")
    except (ValidationError, ValueError):
        raise HTTPException(422, "Invalid event request envelope") from None
    if payload.workflow_id not in AutomationService.EVENTS:
        raise HTTPException(422, "Unknown workflow ID")
    if payload.event not in AutomationService.EVENTS[payload.workflow_id]:
        raise HTTPException(422, "Event does not match workflow")
    return event_id, text, hashlib.sha256(raw).hexdigest()


@router.post("")
def publish_event(value=Depends(publication)):
    event_id, text, digest = value
    try:
        with get_session_factory().begin() as db:
            insert = (
                sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
            )
            created = db.execute(
                insert(event_inbox)
                .values(id=event_id, payload=seal_text(text), payload_hash=digest)
                .on_conflict_do_nothing(index_elements=["id"])
            ).rowcount
            row = (
                db.execute(sa.select(event_inbox).where(event_inbox.c.id == event_id))
                .mappings()
                .one()
            )
            scope = (
                db.execute(
                    sa.select(event_scope).where(event_scope.c.event_id == event_id)
                )
                .mappings()
                .first()
            )
            if row["payload_hash"] != digest or (
                not (scope and scope["redacted_at"])
                and open_text(row["payload"]) != text
            ):
                raise HTTPException(409, "Event ID already used for different content")
            journey_id = EventRequest.model_validate_json(text).journey_id
            if journey_id:
                db.execute(
                    insert(event_scope)
                    .values(event_id=event_id, journey_id=journey_id)
                    .on_conflict_do_nothing(index_elements=["event_id"])
                )
            result = representation(row)
        return JSONResponse(status_code=202 if created else 200, content=result)
    except SQLAlchemyError:
        raise HTTPException(503, "Event database temporarily unavailable") from None


@router.get("/{event_id}", dependencies=[Depends(authenticate)])
def get_event(event_id: str):
    canonical_id(event_id)
    try:
        with get_session_factory()() as db:
            row = (
                db.execute(sa.select(event_inbox).where(event_inbox.c.id == event_id))
                .mappings()
                .first()
            )
            if row is None:
                raise HTTPException(404, "Event not found")
            return representation(row)
    except SQLAlchemyError:
        raise HTTPException(503, "Event database temporarily unavailable") from None
