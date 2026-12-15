"""Transaction-local PostgreSQL scope, reset on every pooled transaction.

Only the backend holds database credentials. Internal workers run as service;
HTTP requests start anonymous and receive scope after credential verification.
RLS supplements, and does not replace, endpoint authorization.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import hmac
import os
from sqlalchemy import event, text
from sqlalchemy.orm import Session
from fastapi import HTTPException, Response

identity = ContextVar("database_identity", default={"role": "service"})


@contextmanager
def using(value):
    marker = identity.set(value)
    try:
        yield
    finally:
        identity.reset(marker)


@event.listens_for(Session, "after_begin")
def transaction_scope(session, transaction, connection):
    if connection.dialect.name != "postgresql":
        return
    values = identity.get()
    connection.execute(
        text(
            "SELECT set_config('journey.role', :role, true), set_config('journey.candidate', :candidate, true), set_config('journey.institution', :institution, true), set_config('journey.account', :account, true)"
        ),
        {
            "role": values.get("role", "anonymous"),
            "candidate": str(values.get("candidate_id") or ""),
            "institution": str(values.get("institution_id") or ""),
            "account": str(values.get("id") or ""),
        },
    )


def request_identity(request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        for name in ("ADMIN_API_TOKEN", "EVENT_PUBLISH_TOKEN"):
            expected = os.getenv(name, "")
            if expected and hmac.compare_digest(expected.encode(), token.encode()):
                return {"role": "service"}
        if token.startswith("s1."):
            from backend.journey.auth import authenticate_token

            return authenticate_token(token)
        if token.startswith("v1."):
            from backend.candidate.api import candidate_identity

            return {
                "role": "candidate",
                "candidate_id": candidate_identity(request, Response()),
            }
    if request.url.path == "/session/login":
        return {"role": "auth"}
    return {"role": "anonymous"}


async def middleware(request, call_next):
    try:
        with using({"role": "auth"}):
            value = request_identity(request)
    except HTTPException:
        # Keep endpoint-specific error responses and authentication semantics.
        value = {"role": "anonymous"}
    with using(value):
        return await call_next(request)


def trusted_callback():
    # Called only after successful HMAC validation, in the async dependency.
    identity.set({"role": "service"})
