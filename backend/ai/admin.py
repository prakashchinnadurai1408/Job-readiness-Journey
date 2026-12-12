"""Dedicated, fail-closed admin API; no credential values enter responses."""
import hmac
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from backend.ai.configuration import LLMConfig, load_config, save_config
from backend.app.core import get_session_factory


def admin_identity(request: Request):
    expected = os.environ.get("ADMIN_API_TOKEN", "")
    if not expected.strip():
        raise HTTPException(503, "Admin authentication is not configured")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(401, "Invalid admin authorization", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/admin/journey", tags=["admin"], dependencies=[Depends(admin_identity)])


@router.get("/llm-config", response_model=LLMConfig)
def get_config(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        with get_session_factory()() as db:
            return load_config(db)
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "LLM configuration unavailable") from None


@router.put("/llm-config", response_model=LLMConfig)
async def put_config(request: Request, response: Response):
    # Do not echo invalid credential values via FastAPI's default validation details.
    try:
        config = LLMConfig.model_validate_json(await request.body())
    except ValueError:
        raise HTTPException(422, "Invalid LLM configuration") from None
    response.headers["Cache-Control"] = "no-store"
    try:
        with get_session_factory()() as db:
            save_config(db, config)
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "LLM configuration unavailable") from None
    return config
