"""
Production API endpoints for CodePilot AI:
- POST /api/projects
- GET  /api/projects
- POST /api/agents/run
- GET  /api/tasks/{task_id}
- GET  /api/tasks/{task_id}/status
- POST /api/tasks/{task_id}/approve
- GET  /api/health
"""

import uuid
import logging
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app.database import get_db
from app.models import WorkflowStatus, User
from app.config import settings

from app.routers.auth import get_current_user
from app.routers import workflows, repositories
from app.schemas.auth import PRApproval, WorkflowCreate, RepositoryCreate


logger = logging.getLogger(__name__)

router = APIRouter(tags=["Production Tasks & Projects API"])


# ─── Schemas ──────────────────────────────────────────────────────────────────


class ProjectCreateRequest(BaseModel):
    name: Optional[str] = None
    github_url: str = Field(..., description="GitHub repository URL")
    description: Optional[str] = None
    default_branch: Optional[str] = "main"


class ProjectResponse(BaseModel):
    id: uuid.UUID
    name: str
    full_name: Optional[str]
    github_url: Optional[str]
    description: Optional[str]
    status: str
    default_branch: str
    created_at: datetime


class AgentRunRequest(BaseModel):
    project_id: Optional[uuid.UUID] = None
    repository_id: Optional[uuid.UUID] = None
    task: Optional[str] = Field(None, max_length=4000)
    task_description: Optional[str] = Field(None, max_length=4000)
    workflow_type: Optional[str] = "full"
    model_config = {"extra": "forbid"}


class AgentRunResponse(BaseModel):
    task_id: str
    repository: str
    status: str
    current_agent: str
    iteration: int
    created_at: str


class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    current_agent: str
    iteration: int
    completed: bool


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    environment: str
    database: str
    redis: str
    qdrant: str


@router.post("/api/projects", response_model=ProjectResponse, status_code=201)
async def create_project(
    data: ProjectCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await repositories.create_repository(
        RepositoryCreate(**data.model_dump()), db, user
    )


@router.get("/api/projects", response_model=list[ProjectResponse])
async def projects(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    skip: int = 0,
    limit: int = 20,
):
    return await repositories.list_repositories(db, user, skip, limit)


@router.post("/api/agents/run", response_model=AgentRunResponse, status_code=202)
async def run_agent_workflow(
    data: AgentRunRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rid = data.project_id or data.repository_id
    task = data.task or data.task_description
    if (
        not rid
        or not task
        or not task.strip()
        or (
            data.project_id
            and data.repository_id
            and data.project_id != data.repository_id
        )
    ):
        raise HTTPException(422, "One project and a task are required")
    repo = await repositories.get_repository(rid, db, user)
    wf = await workflows.create_workflow(
        WorkflowCreate(
            repository_id=rid,
            task_description=task,
            workflow_type=data.workflow_type or "full",
        ),
        db,
        user,
    )
    return AgentRunResponse(
        task_id=str(wf.id),
        repository=repo.full_name or repo.name,
        status=wf.status.value,
        current_agent=wf.current_agent,
        iteration=wf.iteration,
        created_at=wf.created_at.isoformat(),
    )


@router.get("/api/tasks/{task_id}")
async def details(
    task_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    wf = await workflows.get_workflow(task_id, db, user)
    await db.refresh(wf, ["repository"])
    return {**wf.to_structured_state(), "revision": (wf.result or {}).get("revision")}


@router.get("/api/tasks/{task_id}/status", response_model=TaskStatusResponse)
async def status(
    task_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    wf = await workflows.get_workflow(task_id, db, user)
    return TaskStatusResponse(
        task_id=str(wf.id),
        status=wf.status.value,
        current_agent=wf.current_agent,
        iteration=wf.iteration,
        completed=wf.status
        in (WorkflowStatus.COMPLETED, WorkflowStatus.FAILED, WorkflowStatus.REJECTED),
    )


@router.post("/api/tasks/{task_id}/approve")
async def approve(
    task_id: uuid.UUID,
    approval: PRApproval,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    wf = await workflows.approve_workflow(task_id, approval, db, user)
    return wf.to_structured_state()


@router.get("/api/health", response_model=HealthResponse)
async def api_health_check(db: AsyncSession = Depends(get_db)):
    """GET /api/health — System health check verifying DB, Redis, and Qdrant."""
    db_status = "connected"
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        db_status = "disconnected"

    redis_status = "not_configured"
    if settings.REDIS_URL:
        try:
            import redis.asyncio as aioredis

            r = aioredis.from_url(settings.REDIS_URL, socket_timeout=1.0)
            try:
                await r.ping()
            finally:
                await r.aclose()
            redis_status = "connected"
        except Exception:
            redis_status = "unreachable"

    qdrant_status = "not_configured"
    if settings.QDRANT_URL:
        try:
            from app.services.qdrant_service import get_qdrant_client

            client = get_qdrant_client()
            await client.get_collections()
            qdrant_status = "connected"
        except Exception:
            qdrant_status = "unreachable"

    overall_status = (
        "healthy"
        if db_status == "connected" and redis_status == "connected"
        else "degraded"
    )

    return HealthResponse(
        status=overall_status,
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.ENVIRONMENT,
        database=db_status,
        redis=redis_status,
        qdrant=qdrant_status,
    )


@router.get("/ready", tags=["System"])
async def ready(db: AsyncSession = Depends(get_db)):
    health = await api_health_check(db)
    if health.status != "healthy":
        raise HTTPException(503, "Database or queue unavailable")
    return health
