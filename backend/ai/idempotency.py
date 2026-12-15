"""Durable, fail-closed claims: never reclaim an ambiguous provider execution."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db.schema_v2 import ai_request
from backend.governance.crypto import seal_json, open_json


def claim(db, request_id: str, request_hash: str, journey_id=None):
    """Return a stored result, or None when this caller owns the new claim."""
    try:
        if journey_id is not None:
            from db import schema_v1 as t
            from db.schema_v9 import private_receipt_scope

            journey = (
                db.execute(
                    select(t.journey)
                    .where(t.journey.c.id == journey_id)
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if journey is None:
                raise HTTPException(404, "Journey not found")
            if (
                journey
                and db.scalar(
                    select(t.candidate.c.name).where(
                        t.candidate.c.id == journey["candidate_id"]
                    )
                )
                == "Erased candidate"
            ):
                raise HTTPException(410, "Candidate private data has been erased")
        db.execute(
            ai_request.insert().values(request_id=request_id, request_hash=request_hash)
        )
        if journey_id is not None:
            if journey:
                db.execute(
                    private_receipt_scope.insert().values(
                        request_id=request_id, journey_id=journey_id
                    )
                )
        db.commit()  # Persist claim and private ownership together before billing.
        return None
    except IntegrityError:
        db.rollback()
    row = (
        db.execute(select(ai_request).where(ai_request.c.request_id == request_id))
        .mappings()
        .one()
    )
    if row["request_hash"] != request_hash:
        raise HTTPException(409, "Request ID already used for different content")
    if row["status_code"] is None:
        raise HTTPException(
            409,
            "AI request in progress or requires reconciliation",
            headers={"Retry-After": "2"},
        )
    return row["status_code"], open_json(row["response"])


def finish(db, request_id: str, status_code: int, response: dict):
    db.execute(
        ai_request.update()
        .where(ai_request.c.request_id == request_id)
        .values(status_code=status_code, response=seal_json(response))
    )
    db.commit()
