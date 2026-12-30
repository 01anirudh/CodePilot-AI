"""
Workflows router — create, monitor, approve, and stream workflow executions.
"""

import uuid
import json
import asyncio
from typing import AsyncGenerator
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from app.core.rbac import check_permission
from app.database import get_db
from app.models import Workflow, WorkflowStatus, WorkflowType, AgentRun, Repository
from app.schemas.auth import (
    WorkflowCreate,
    WorkflowResponse,
    AgentRunResponse,
    PRApproval,
)
from app.routers.auth import get_current_user
from app.models import User
from app.core.audit import log_action

router = APIRouter(prefix="/workflows", tags=["Workflows"])


@router.get("/", response_model=list[WorkflowResponse])
async def list_workflows(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    skip: int = 0,
    limit: int = 20,
):
    result = await db.execute(
        select(Workflow)
        .where(Workflow.created_by == current_user.id)
        .offset(skip)
        .limit(limit)
        .order_by(Workflow.created_at.desc())
    )
    return result.scalars().all()


@router.post("/", response_model=WorkflowResponse, status_code=201)
async def create_workflow(
    data: WorkflowCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_permission(current_user.role, "workflows:write")
    # Validate repository access
    repo_result = await db.execute(
        select(Repository).where(
            Repository.id == data.repository_id,
            Repository.owner_id == current_user.id,
        )
    )
    repo = repo_result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    try:
        wf_type = WorkflowType(data.workflow_type)
    except ValueError:
        raise HTTPException(422, "Unknown workflow type")

    workflow = Workflow(
        id=uuid.uuid4(),
        repository_id=data.repository_id,
        created_by=current_user.id,
        type=wf_type,
        status=WorkflowStatus.QUEUED,
        task_description=data.task_description,
    )
    db.add(workflow)
    await db.flush()
    await log_action(
        db,
        "workflow.created",
        str(current_user.id),
        "workflow",
        str(workflow.id),
        {"type": data.workflow_type},
    )
    from app.workers.tasks import run_workflow

    await dispatch(db, workflow, run_workflow)
    return workflow


async def dispatch(db, wf, task):
    # Commit before enqueue. Only undo an unclaimed dispatch on ambiguous failure.
    await db.commit()
    try:
        job = await asyncio.to_thread(task.delay, str(wf.id))
    except Exception:
        retry = wf.status == WorkflowStatus.APPROVED
        await db.execute(
            update(Workflow)
            .where(Workflow.id == wf.id, Workflow.status == wf.status)
            .values(
                status=WorkflowStatus.WAITING_FOR_APPROVAL
                if retry
                else WorkflowStatus.FAILED,
                result={
                    k: v
                    for k, v in (wf.result or {}).items()
                    if k not in ("approved_revision", "approved_by", "human_approved")
                },
                error_message="Queue unavailable",
            )
        )
        await db.commit()
        raise HTTPException(503, "Queue unavailable. Refresh before retrying.")
    wf.celery_task_id = job.id
    await db.commit()


@router.get("/{workflow_id}", response_model=WorkflowResponse)
async def get_workflow(
    workflow_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(
            Workflow.id == workflow_id,
            Workflow.created_by == current_user.id,
        )
    )
    workflow = result.scalar_one_or_none()
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return workflow


@router.get("/{workflow_id}/agent-runs", response_model=list[AgentRunResponse])
async def get_agent_runs(
    workflow_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await get_workflow(workflow_id, db, current_user)
    result = await db.execute(
        select(AgentRun)
        .where(AgentRun.workflow_id == workflow_id)
        .order_by(AgentRun.created_at.asc())
    )
    return result.scalars().all()


@router.get("/{workflow_id}/stream")
async def stream_workflow_logs(
    workflow_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Server-Sent Events endpoint for real-time workflow log streaming."""

    await get_workflow(workflow_id, db, current_user)
    uid = current_user.id
    await db.commit()

    async def event_generator() -> AsyncGenerator[str, None]:
        from app.database import AsyncSessionLocal

        prev_count = 0
        max_polls = 120  # 2 minutes max streaming

        for _ in range(max_polls):
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Workflow).where(
                        Workflow.id == workflow_id, Workflow.created_by == uid
                    )
                )
                workflow = result.scalar_one_or_none()
                if not workflow:
                    yield f"data: {json.dumps({'error': 'Workflow not found'})}\n\n"
                    break

                # Send workflow status
                logs = (workflow.result or {}).get("logs", [])
                if len(logs) > prev_count:
                    for log_entry in logs[prev_count:]:
                        yield f"data: {json.dumps(log_entry)}\n\n"
                    prev_count = len(logs)

                # Check terminal states
                if workflow.status in (
                    WorkflowStatus.COMPLETED,
                    WorkflowStatus.FAILED,
                    WorkflowStatus.WAITING_FOR_APPROVAL,
                    WorkflowStatus.REJECTED,
                ):
                    yield f"data: {json.dumps({'status': workflow.status.value, 'done': True})}\n\n"
                    break

            await asyncio.sleep(2)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{workflow_id}/approve", response_model=WorkflowResponse)
async def approve_workflow(
    workflow_id: uuid.UUID,
    approval: PRApproval,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_permission(current_user.role, "workflows:approve")
    from app.agents.release_policy import check_proposal, release_blocker
    from app.workers.tasks import resume_workflow
    from app.config import settings

    wf = await get_workflow(workflow_id, db, current_user)
    state = wf.result or {}
    if (
        wf.status != WorkflowStatus.WAITING_FOR_APPROVAL
        or not approval.revision
        or approval.revision != state.get("revision")
    ):
        raise HTTPException(409, "Refresh the pending proposal")
    target = WorkflowStatus.REJECTED
    if approval.approved:
        repo = await db.get(Repository, wf.repository_id)
        if not repo or repo.owner_id != current_user.id:
            raise HTTPException(404, "Repository not found")
        try:
            check_proposal(state, wf, repo)
        except (ValueError, KeyError, TypeError):
            raise HTTPException(409, "Stale proposal")
        state = {
            **state,
            "human_approved": True,
            "approved_by": str(current_user.id),
            "approved_revision": approval.revision,
        }
        if release_blocker(state) or settings.REQUIRE_EXECUTED_TESTS:
            raise HTTPException(
                409, "Review or isolated test execution requirements unsatisfied"
            )
        target = WorkflowStatus.APPROVED
    result = await db.execute(
        update(Workflow)
        .where(
            Workflow.id == workflow_id,
            Workflow.created_by == current_user.id,
            Workflow.status == WorkflowStatus.WAITING_FOR_APPROVAL,
            Workflow.result["revision"].as_string() == approval.revision,
        )
        .values(status=target, result=state, error_message=None)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise HTTPException(409, "Already decided")
    await db.refresh(wf)
    await log_action(
        db,
        "workflow." + target.value.lower(),
        str(current_user.id),
        "workflow",
        str(wf.id),
        {"revision": approval.revision},
    )
    if approval.approved:
        await dispatch(db, wf, resume_workflow)
    else:
        await db.commit()
    return wf
