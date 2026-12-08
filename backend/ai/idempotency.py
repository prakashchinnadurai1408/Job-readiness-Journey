"""Durable, fail-closed claims: never reclaim an ambiguous provider execution."""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db.schema_v2 import ai_request


def claim(db, request_id: str, request_hash: str):
    """Return a stored result, or None when this caller owns the new claim."""
    try:
        db.execute(ai_request.insert().values(
            request_id=request_id, request_hash=request_hash))
        db.commit()  # Persist ownership before any billable work starts.
        return None
    except IntegrityError:
        db.rollback()
    row = db.execute(select(ai_request).where(
        ai_request.c.request_id == request_id)).mappings().one()
    if row["request_hash"] != request_hash:
        raise HTTPException(409, "Request ID already used for different content")
    if row["status_code"] is None:
        raise HTTPException(409, "AI request in progress or requires reconciliation",
                            headers={"Retry-After": "2"})
    return row["status_code"], row["response"]


def finish(db, request_id: str, status_code: int, response: dict):
    db.execute(ai_request.update().where(ai_request.c.request_id == request_id).values(
        status_code=status_code, response=response))
    db.commit()
