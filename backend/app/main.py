"""FastAPI application entry point for Job Readiness Journey (F3)."""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api import router as api_router
from backend.ai.api import router as ai_router
from backend.ai.admin import router as llm_admin_router
from backend.events.api import router as events_router
from backend.events.admin import router as event_admin_router
from backend.automation.api import router as automation_router
from backend.candidate.api import router as candidate_router
from backend.jobs.api import router as jobs_router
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

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Configure appropriately for production
    allow_credentials=True,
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


@app.get("/health")
def health_check():
    """Health check endpoint."""
    return {"status": "healthy", "service": "job-readiness-journey"}


@app.get("/")
def root():
    """Root endpoint."""
    return {"message": "Job Readiness Journey API", "version": "1.0.0", "docs": "/docs"}
