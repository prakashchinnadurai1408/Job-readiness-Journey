"""Candidate-owned canonical deliveries; token issuance belongs to the identity tier."""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time
from typing import Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from backend.app.core import get_session_factory
from backend.candidate.preferences import build_router
from db import schema_v1 as t

router = APIRouter(prefix="/candidate", tags=["candidate deliveries"])
AUDIENCE = "candidate-delivery"
MAX_TOKEN_SECONDS = 900


def _decode(value: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        raise ValueError
    return raw


def _claims(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def candidate_identity(request: Request, response: Response) -> UUID:
    """Verify a fixed-version HMAC token before any database access."""
    response.headers["Cache-Control"] = "no-store"
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() == "bearer" and token.startswith("s1."):
        from backend.journey.auth import authenticate_token

        user = authenticate_token(token)
        if user["role"] != "candidate" or user["candidate_id"] is None:
            raise HTTPException(403, "Candidate access required")
        return user["candidate_id"]
    secret = os.getenv("CANDIDATE_TOKEN_SECRET", "")
    if not secret.strip():
        raise HTTPException(
            503,
            "Candidate authentication is not configured",
            headers={"Cache-Control": "no-store"},
        )
    try:
        authorization = request.headers.get("authorization", "")
        if len(authorization) > 2048:
            raise ValueError
        scheme, token = authorization.split(" ")
        if scheme.lower() != "bearer":
            raise ValueError
        version, payload, signature = token.split(".")
        if version != "v1":
            raise ValueError
        expected = hmac.new(
            secret.encode(), f"v1.{payload}".encode(), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(_decode(signature), expected):
            raise ValueError
        claims = json.loads(_decode(payload), object_pairs_hook=_claims)
        if not isinstance(claims, dict) or set(claims) != {
            "aud",
            "candidate_id",
            "iat",
            "exp",
        }:
            raise ValueError
        issued, expiry = claims["iat"], claims["exp"]
        now = time.time()
        if (
            claims["aud"] != AUDIENCE
            or type(issued) is not int
            or type(expiry) is not int
            or not issued <= now < expiry
            or not 0 < expiry - issued <= MAX_TOKEN_SECONDS
        ):
            raise ValueError
        candidate_id = UUID(claims["candidate_id"])
        if str(candidate_id) != claims["candidate_id"]:
            raise ValueError
        with get_session_factory()() as db:
            erased = db.scalar(
                sa.select(t.candidate.c.name).where(t.candidate.c.id == candidate_id)
            )
            if erased == "Erased candidate":
                raise ValueError
        return candidate_id
    except (ValueError, TypeError, AttributeError, binascii.Error, UnicodeError):
        raise HTTPException(
            401,
            "Invalid candidate token",
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        ) from None


def _deliveries(candidate_id: UUID):
    return (
        sa.select(
            t.job_delivery.c.id,
            t.job_delivery.c.channel,
            t.job_delivery.c.sent_at,
            t.job_delivery.c.opened_at,
            t.job_delivery.c.clicked_at,
            t.job_delivery.c.applied,
            t.job_match.c.job_id,
            t.job_match.c.score,
            t.job_match.c.reason,
            t.job_match.c.gaps,
            t.job_posting.c.title,
            t.job_posting.c.company,
            t.job_posting.c.location,
            t.job_posting.c.url,
            t.job_posting.c.skills,
        )
        .select_from(t.job_delivery.join(t.job_match).join(t.job_posting))
        .where(t.job_match.c.candidate_id == candidate_id)
    )


def _one(db, candidate_id: UUID, delivery_id: UUID):
    row = (
        db.execute(_deliveries(candidate_id).where(t.job_delivery.c.id == delivery_id))
        .mappings()
        .first()
    )
    if row is None:
        raise HTTPException(
            404, "Delivery not found", headers={"Cache-Control": "no-store"}
        )
    return dict(row)


@router.get("/deliveries")
def list_deliveries(
    candidate_id: UUID = Depends(candidate_identity),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
):
    with get_session_factory()() as db:
        rows = (
            db.execute(
                _deliveries(candidate_id)
                .order_by(
                    t.job_delivery.c.created_at.desc(), t.job_delivery.c.id.desc()
                )
                .limit(limit)
                .offset(offset)
            )
            .mappings()
            .all()
        )
        return {"items": [dict(row) for row in rows], "limit": limit, "offset": offset}


@router.get("/deliveries/{delivery_id}")
def get_delivery(delivery_id: UUID, candidate_id: UUID = Depends(candidate_identity)):
    with get_session_factory()() as db:
        return _one(db, candidate_id, delivery_id)


@router.post("/deliveries/{delivery_id}/{event}")
def track_delivery(
    delivery_id: UUID,
    event: Literal["opened", "clicked", "applied"],
    candidate_id: UUID = Depends(candidate_identity),
):
    # Ownership is part of the UPDATE predicate, not just a prior read. COALESCE
    # preserves the first timestamp even when requests race on the same record.
    owned_matches = sa.select(t.job_match.c.id).where(
        t.job_match.c.candidate_id == candidate_id
    )
    if event == "applied":
        values = {"applied": True}
    else:
        column = t.job_delivery.c[f"{event}_at"]
        values = {column.name: sa.func.coalesce(column, t.now())}
    with get_session_factory().begin() as db:
        db.execute(
            t.job_delivery.update()
            .where(
                t.job_delivery.c.id == delivery_id,
                t.job_delivery.c.match_id.in_(owned_matches),
            )
            .values(**values)
        )
        return _one(db, candidate_id, delivery_id)


# Register after identity is defined; preferences injects rather than imports it.
router.include_router(build_router(candidate_identity))
