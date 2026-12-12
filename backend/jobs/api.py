"""Machine-authenticated licensed job push endpoint; never fetches URLs."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.app.core import get_session_factory
from backend.automation.api import AutomationRequest, signed_payload
from backend.jobs.contracts import Feed
from backend.jobs.service import ingest, license_reference

router = APIRouter(prefix="/jobs", tags=["licensed job feeds"])


@router.post("/feeds")
def ingest_feed(request: Request, payload: AutomationRequest = Depends(signed_payload)):
    if payload.event != "jobs.ingested" or payload.journey_id is not None:
        raise HTTPException(422, "Expected jobs.ingested with null journey_id")
    try:
        feed = Feed.model_validate(payload.data)
    except (ValidationError, ValueError):
        raise HTTPException(422, "Invalid job feed batch") from None
    reference = license_reference(feed.source)
    try:
        with get_session_factory()() as db:
            return ingest(db, feed, request.state.automation_request_id,
                          request.state.automation_request_hash, reference)
    except IntegrityError:
        raise HTTPException(409, "Conflicting job feed record") from None
    except OperationalError:
        raise HTTPException(503, "Database temporarily unavailable",
                            headers={"Retry-After": "2"}) from None
