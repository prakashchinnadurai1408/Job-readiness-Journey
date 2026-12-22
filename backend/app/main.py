"""FastAPI application entry point for Job Readiness Journey (F3)."""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import os
from sqlalchemy.exc import IntegrityError

from backend.app.api import router as api_router
from backend.ai.api import router as ai_router
from backend.ai.admin import router as llm_admin_router
from backend.events.api import router as events_router
from backend.events.admin import router as event_admin_router
from backend.automation.api import router as automation_router
from backend.candidate.api import router as candidate_router
from backend.jobs.api import router as jobs_router
from backend.journey.auth import router as session_router
from backend.journey.admin import router as journey_admin_router, staff_router
from backend.journey.candidate import router as journey_candidate_router
from backend.journey.reports import router as reports_router
from backend.journey.integrations import router as integrations_router
from backend.journey.portal import router as portal_router
from backend.governance.api import router as governance_router
from backend.governance.media import router as media_router
from backend.governance.access import middleware as access_middleware
from backend.app.core import init_db
from backend.app.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    # Startup
    init_db()
    yield
    # Shutdown (if needed)


settings = get_settings()

app = FastAPI(
    title="Job Readiness Journey API",
    description="Backend API for the Job Readiness Journey platform (F3)",
    version="1.0.0",
    lifespan=lifespan,
)
app.middleware("http")(access_middleware)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        v.strip()
        for v in os.getenv(
            "CORS_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000"
        ).split(",")
        if v.strip()
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API routes
app.include_router(api_router)
app.include_router(ai_router)
app.include_router(llm_admin_router)
app.include_router(events_router)
app.include_router(event_admin_router)
app.include_router(automation_router)
app.include_router(candidate_router)
app.include_router(jobs_router)
app.include_router(session_router)
app.include_router(journey_admin_router)
app.include_router(staff_router)
app.include_router(journey_candidate_router)
app.include_router(reports_router)
app.include_router(portal_router)
app.include_router(governance_router)
app.include_router(integrations_router)
app.include_router(media_router)


@app.exception_handler(IntegrityError)
async def integrity_error(request, exc):
    return JSONResponse(
        {"detail": "The change conflicts with an existing or referenced record"},
        status_code=409,
    )


frontend = Path(__file__).resolve().parents[2] / "frontend"
if frontend.is_dir():
    app.mount("/assets", StaticFiles(directory=frontend), name="assets")


@app.middleware("http")
async def security_headers(request, call_next):
    length = request.headers.get("content-length", "0")
    if not length.isdigit() or int(length) > 262144:
        return JSONResponse({"detail": "Request too large"}, status_code=413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith(
        ("/candidate", "/session", "/staff", "/admin", "/api", "/governance")
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
def health_check():
    """Health check endpoint."""
    return {"status": "healthy", "service": "job-readiness-journey"}


@app.get("/")
def root():
    """Root endpoint."""
    return FileResponse(frontend / "journey.html")


@app.get("/admin")
def admin_page():
    return FileResponse(frontend / "admin.html")
