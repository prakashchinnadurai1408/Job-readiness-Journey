"""Short-lived signed sessions; role and scope are reloaded on every request."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import timedelta, timezone
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from backend.app.core import get_session_factory
from db.schema_v8 import account
from backend.governance.crypto import email_lookup

router = APIRouter(prefix="/session", tags=["identity"])


def secret():
    value = os.getenv("SESSION_TOKEN_SECRET", "")
    if len(value) < 32:
        raise HTTPException(503, "Session authentication is not configured")
    return value.encode()


def encode(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def password_hash(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt:{encode(salt)}:{encode(digest)}"


def password_ok(password, stored):
    try:
        kind, salt, expected = stored.split(":")
        if kind != "scrypt":
            return False
        raw = base64.urlsafe_b64decode(salt + "=" * (-len(salt) % 4))
        actual = hashlib.scrypt(
            password.encode(), salt=raw, n=16384, r=8, p=1, dklen=32
        )
        return hmac.compare_digest(encode(actual), expected)
    except (ValueError, TypeError):
        return False


def issue(row):
    now = int(time.time())
    body = encode(
        json.dumps(
            dict(
                sub=str(row["id"]),
                ver=row["version"],
                iat=now,
                exp=now + 900,
                aud="journey-session",
            ),
            separators=(",", ":"),
        ).encode()
    )
    return f"s1.{body}.{encode(hmac.new(secret(), ('s1.'+body).encode(), hashlib.sha256).digest())}"


def authenticate_token(token):
    key = secret()
    try:
        if len(token) > 2048:
            raise ValueError
        version, body, signature = token.split(".")
        expected = encode(
            hmac.new(key, (version + "." + body).encode(), hashlib.sha256).digest()
        )
        if version != "s1" or not hmac.compare_digest(signature, expected):
            raise ValueError
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if set(claims) != {"sub", "ver", "iat", "exp", "aud"}:
            raise ValueError
        if (
            claims["aud"] != "journey-session"
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
            or type(claims["ver"]) is not int
            or not claims["iat"] <= time.time() < claims["exp"]
            or not 0 < claims["exp"] - claims["iat"] <= 900
        ):
            raise ValueError
        user_id = UUID(claims["sub"])
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(
            401, "Invalid session", headers={"WWW-Authenticate": "Bearer"}
        ) from None
    with get_session_factory()() as db:
        row = (
            db.execute(
                sa.select(account).where(
                    account.c.id == user_id,
                    account.c.active.is_(True),
                    account.c.version == claims["ver"],
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise HTTPException(401, "Session revoked")
    return dict(row)


def principal(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        raise HTTPException(401, "Sign in required")
    return authenticate_token(token)


def candidate(request: Request, response: Response):
    user = principal(request, response)
    if user["role"] != "candidate" or user["candidate_id"] is None:
        raise HTTPException(403, "Candidate access required")
    return user["candidate_id"]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


@router.post("/login")
def login(value: Credentials, response: Response):
    secret()
    response.headers["Cache-Control"] = "no-store"
    from db.schema_v1 import now

    with get_session_factory().begin() as db:
        row = (
            db.execute(
                sa.select(account)
                .where(account.c.email == email_lookup(value.email))
                .with_for_update()
            )
            .mappings()
            .first()
        )
        until = row["locked_until"] if row else None
        if until and until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if until and until > now():
            raise HTTPException(429, "Try again later", headers={"Retry-After": "900"})
        valid = password_ok(
            value.password,
            row["password_hash"] if row else "scrypt:c3ludGhldGljLWR1bW15MQ:invalid",
        )
        if not row or not valid or not row["active"]:
            if row:
                failures = row["failures"] + 1
                db.execute(
                    account.update()
                    .where(account.c.id == row["id"])
                    .values(
                        failures=failures,
                        locked_until=(
                            now() + timedelta(minutes=15) if failures >= 5 else None
                        ),
                    )
                )
            result = None
        else:
            db.execute(
                account.update()
                .where(account.c.id == row["id"])
                .values(failures=0, locked_until=None)
            )
            result = dict(
                access_token=issue(row),
                token_type="bearer",
                expires_in=900,
                role=row["role"],
            )
    if result is None:
        raise HTTPException(401, "Invalid email or password")
    return result


@router.get("/me")
def me(user=Depends(principal)):
    return {
        name: user[name] for name in ("id", "role", "candidate_id", "institution_id")
    }


@router.post("/logout")
def logout(user=Depends(principal)):
    with get_session_factory().begin() as db:
        db.execute(
            account.update()
            .where(account.c.id == user["id"])
            .values(version=account.c.version + 1)
        )
    return {"status": "signed_out"}
