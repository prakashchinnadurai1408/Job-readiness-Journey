"""HMAC-authenticated n8n endpoint; provider access is disabled by default."""

import hashlib
import hmac
import os
import time
from typing import Annotated
from uuid import UUID

from fastapi.responses import JSONResponse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, ValidationError

from sqlalchemy.exc import SQLAlchemyError

from backend.ai.configuration import configured_client
from backend.ai.contracts import Contract
from backend.ai.idempotency import claim, finish
from backend.ai.registry import get_prompt
from backend.ai.service import AIExecutionError, AIService
from backend.app.core import get_session_factory

router = APIRouter(prefix="/ai", tags=["ai"])
MAX_BODY = 262144


class AIRequest(Contract):
    input: dict
    journey_id: UUID | None = None
    workflow: Annotated[str, Field(min_length=1, max_length=100)] | None = None


def get_ai_client():
    try:
        with get_session_factory()() as db:
            return configured_client(db)
    except (ValueError, SQLAlchemyError):
        raise HTTPException(
            503, "AI provider configuration unavailable or disabled"
        ) from None


async def signed_payload(request: Request) -> AIRequest:
    secret = os.getenv("WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "Webhook authentication is not configured")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            raise HTTPException(413, "AI request too large")
    timestamp = request.headers.get("x-webhook-timestamp", "")
    signature = request.headers.get("x-webhook-signature", "")
    request_id = request.headers.get("x-webhook-request-id", "")
    try:
        if str(UUID(request_id)) != request_id:
            raise ValueError
        if abs(time.time() - int(timestamp)) > 300:
            raise ValueError
    except ValueError:
        raise HTTPException(401, "Invalid webhook signature") from None
    # Bind the ID, endpoint, and exact bytes; retries may refresh the timestamp.
    content = request.url.path.encode() + b"." + bytes(body)
    message = timestamp.encode() + b"." + request_id.encode() + b"." + content
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode(), ("sha256=" + expected).encode()):
        raise HTTPException(401, "Invalid webhook signature")
    request.state.ai_request_id = request_id
    request.state.ai_request_hash = hashlib.sha256(content).hexdigest()
    from backend.governance.access import trusted_callback

    trusted_callback()
    try:
        return AIRequest.model_validate_json(bytes(body))
    except (ValidationError, ValueError):
        raise HTTPException(422, "Invalid AI request envelope") from None


@router.post("/{prompt_id}")
def execute_prompt(
    prompt_id: str,
    request: Request,
    payload: AIRequest = Depends(signed_payload),
    client=Depends(get_ai_client),
):
    try:
        get_prompt(prompt_id)
    except ValueError:
        raise HTTPException(404, "Unknown prompt ID") from None
    with get_session_factory()() as db:
        if prompt_id == "P4" and payload.journey_id is None:
            raise HTTPException(
                422,
                "Interview scoring requires a journey_id for private-data ownership",
            )
        request_id = request.state.ai_request_id
        cached = claim(
            db, request_id, request.state.ai_request_hash, payload.journey_id
        )
        if cached is not None:
            return JSONResponse(status_code=cached[0], content=cached[1])
        status = 200
        try:
            response = AIService(db, client).execute(
                prompt_id,
                payload.input,
                payload.workflow,
                journey_id=payload.journey_id,
            )
        except AIExecutionError as exc:
            status = 502
            response = {
                "detail": {
                    "error": "AI execution failed",
                    "route": "WF-14",
                    "run_ids": exc.run_ids,
                }
            }
        except ValueError:
            status = 422
            response = {"detail": "Input does not match the prompt contract"}
        finish(db, request_id, status, response)
        return JSONResponse(status_code=status, content=response)
