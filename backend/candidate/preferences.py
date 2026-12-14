"""Authenticated, candidate-owned preference replacement endpoints."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
    field_serializer,
)
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.app.core import get_session_factory
from db import schema_v1 as t

MAX_BODY = 16384
Location = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
Employment = Literal["full_time", "part_time", "contract", "internship"]


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    experience_months: Annotated[int, Field(ge=0, le=1200)] | None = None
    preferred_locations: Annotated[list[Location], Field(max_length=20)] = []
    employment_types: Annotated[list[Employment], Field(max_length=4)] = []
    minimum_salary: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)] | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None

    @field_serializer("minimum_salary")
    def salary_text(self, value):
        return format(value.normalize(), "f") if value is not None else None

    @model_validator(mode="after")
    def salary_currency(self):
        if (self.minimum_salary is None) != (self.currency is None):
            raise ValueError("Salary and currency must be supplied together")
        return self


def _error(status, detail):
    return HTTPException(status, detail, headers={"Cache-Control": "no-store"})


def _table():
    # Deferred so delivery-only integrations need not initialize preference storage.
    from db.schema_v5 import candidate_preference

    return candidate_preference


def _candidate(db, candidate_id):
    if (
        db.execute(
            sa.select(t.candidate.c.id).where(t.candidate.c.id == candidate_id)
        ).first()
        is None
    ):
        raise _error(404, "Candidate not found")


def build_router(candidate_identity):
    """Inject the established identity dependency without circular imports."""
    router = APIRouter(prefix="/preferences", tags=["candidate preferences"])

    async def payload(
        request: Request, candidate_id: UUID = Depends(candidate_identity)
    ):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise _error(413, "Preference request too large")
            body.extend(chunk)
        try:
            return Preferences.model_validate_json(bytes(body))
        except (ValidationError, ValueError):
            raise _error(422, "Invalid candidate preferences") from None

    @router.get("", response_model=Preferences)
    def get_preferences(candidate_id: UUID = Depends(candidate_identity)):
        table = _table()
        with get_session_factory()() as db:
            _candidate(db, candidate_id)
            row = (
                db.execute(sa.select(table).where(table.c.candidate_id == candidate_id))
                .mappings()
                .first()
            )
            if row is None:
                return Preferences()
            return {name: row[name] for name in Preferences.model_fields}

    @router.put("", response_model=Preferences)
    def put_preferences(
        values: Preferences = Depends(payload),
        candidate_id: UUID = Depends(candidate_identity),
    ):
        table = _table()
        try:
            with get_session_factory().begin() as db:
                _candidate(db, candidate_id)
                updated = db.execute(
                    table.update()
                    .where(table.c.candidate_id == candidate_id)
                    .values(**values.model_dump())
                )
                if updated.rowcount == 0:
                    db.execute(
                        table.insert().values(
                            candidate_id=candidate_id, **values.model_dump()
                        )
                    )
            return values
        except IntegrityError:
            raise _error(
                409, "Conflicting candidate preferences; retry the request"
            ) from None
        except OperationalError as exc:
            # SQLite busy / PostgreSQL serialization failures are safe to retry.
            code = getattr(exc.orig, "sqlstate", None)
            if code in {"40001", "40P01"} or "locked" in str(exc.orig).lower():
                raise _error(
                    409, "Concurrent preference update; retry the request"
                ) from None
            raise _error(503, "Preference storage temporarily unavailable") from None

    return router
