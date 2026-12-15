"""Authenticated automation boundary; authentication has no receipt side effects."""

import hashlib
import hmac
import os
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.app.core import get_session_factory
from backend.automation.service import AutomationService
from backend.automation.ai import execute_integrated
from backend.ai.api import get_ai_client

router = APIRouter(prefix="/automation", tags=["automation"])
MAX_BODY = 262144


class AutomationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    event: StrictStr
    journey_id: UUID | None
    data: dict


async def signed_payload(request: Request) -> AutomationRequest:
    secret = os.getenv("WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "Webhook authentication is not configured")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "Automation request too large")
        body.extend(chunk)
    timestamp = request.headers.get("x-webhook-timestamp", "")
    request_id = request.headers.get("x-webhook-request-id", "")
    signature = request.headers.get("x-webhook-signature", "")
    try:
        if str(UUID(request_id)) != request_id:
            raise ValueError
        if abs(time.time() - int(timestamp)) > 300:
            raise ValueError
    except ValueError:
        raise HTTPException(401, "Invalid webhook signature") from None
    content = request.url.path.encode() + b"." + bytes(body)
    message = timestamp.encode() + b"." + request_id.encode() + b"." + content
    expected = (
        "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise HTTPException(401, "Invalid webhook signature")
    request.state.automation_request_id = request_id
    request.state.automation_request_hash = hashlib.sha256(content).hexdigest()
    from backend.governance.access import trusted_callback

    trusted_callback()
    try:
        return AutomationRequest.model_validate_json(bytes(body))
    except (ValidationError, ValueError):
        raise HTTPException(422, "Invalid automation request envelope") from None


@router.post("/{workflow_id}")
def execute_workflow(
    workflow_id: str,
    request: Request,
    payload: AutomationRequest = Depends(signed_payload),
):
    if workflow_id not in AutomationService.EVENTS:
        raise HTTPException(404, "Unknown workflow ID")
    try:
        status, response = execute_integrated(
            get_session_factory(),
            get_ai_client,
            request.state.automation_request_id,
            request.state.automation_request_hash,
            workflow_id,
            payload,
        )
        return JSONResponse(status_code=status, content=response)
    except IntegrityError:
        raise HTTPException(409, "Conflicting canonical record") from None
    except OperationalError:
        raise HTTPException(
            503, "Database temporarily unavailable", headers={"Retry-After": "2"}
        ) from None
