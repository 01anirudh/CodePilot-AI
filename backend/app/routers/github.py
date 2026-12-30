"""
GitHub router — webhook receiver and PR management.
"""

import hashlib
import hmac
import json
import uuid
from fastapi import APIRouter, Depends, HTTPException, Request, Header
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.rbac import check_permission
from app.database import get_db
from app.models import PullRequest, PRStatus
from app.schemas.auth import PullRequestResponse, PRApproval
from app.routers.auth import get_current_user
from app.models import User, Workflow, Repository
from app.models.webhook import Delivery
from sqlalchemy.exc import IntegrityError
from app.config import settings
from app.core.audit import log_action

router = APIRouter(prefix="/github", tags=["GitHub"])


def owned(uid):
    return (
        select(PullRequest)
        .join(Workflow, Workflow.id == PullRequest.workflow_id)
        .join(Repository, Repository.id == PullRequest.repository_id)
        .where(
            Workflow.created_by == uid,
            Repository.owner_id == uid,
            Workflow.repository_id == Repository.id,
        )
    )


@router.get("/pull-requests", response_model=list[PullRequestResponse])
async def list_pull_requests(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    skip: int = 0,
    limit: int = 20,
):
    result = await db.execute(
        owned(current_user.id)
        .offset(skip)
        .limit(limit)
        .order_by(PullRequest.created_at.desc())
    )
    return result.scalars().all()


@router.get("/pull-requests/{pr_id}", response_model=PullRequestResponse)
async def get_pull_request(
    pr_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(owned(current_user.id).where(PullRequest.id == pr_id))
    pr = result.scalar_one_or_none()
    if not pr:
        raise HTTPException(status_code=404, detail="Pull request not found")
    return pr


@router.post("/pull-requests/{pr_id}/approve", response_model=PullRequestResponse)
async def approve_pull_request(
    pr_id: uuid.UUID,
    approval: PRApproval,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    check_permission(current_user.role, "workflows:approve")
    result = await db.execute(
        owned(current_user.id).where(PullRequest.id == pr_id).with_for_update()
    )
    pr = result.scalar_one_or_none()
    if not pr:
        raise HTTPException(status_code=404, detail="Pull request not found")

    if pr.status != PRStatus.PENDING_APPROVAL:
        raise HTTPException(409, "PR is not awaiting local review")
    if approval.approved:
        pr.status = PRStatus.APPROVED
        pr.approved_by_id = current_user.id
        await log_action(
            db,
            "pr.approved",
            str(current_user.id),
            "pull_request",
            str(pr_id),
            {"comment": approval.comment},
        )
    else:
        pr.status = PRStatus.REJECTED
        await log_action(
            db,
            "pr.rejected",
            str(current_user.id),
            "pull_request",
            str(pr_id),
            {"comment": approval.comment},
        )

    return pr


@router.post("/webhook")
async def github_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_hub_signature_256: str = Header(None),
):
    """Acknowledge audit-only notifications after the unique receipt and audit commit."""
    secret = settings.GITHUB_WEBHOOK_SECRET
    if not secret:
        raise HTTPException(503, "Webhook disabled")
    if not x_hub_signature_256:
        raise HTTPException(401, "Missing signature")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 262144:
            raise HTTPException(413, "Payload too large")
        body.extend(chunk)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), x_hub_signature_256.encode()):
        raise HTTPException(401, "Invalid signature")
    event = request.headers.get("X-GitHub-Event")
    if event not in ("ping", "push", "pull_request"):
        raise HTTPException(400, "Unsupported event")
    try:
        delivery = str(uuid.UUID(request.headers.get("X-GitHub-Delivery", "")))
        payload = json.loads(body)
        if not isinstance(payload, dict) or (
            event != "ping" and not isinstance(payload.get("repository"), dict)
        ):
            raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid delivery")
    db.add(Delivery(id=delivery))
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        if await db.get(Delivery, delivery):
            return {"received": True, "duplicate": True}
        raise
    await log_action(db, f"github.webhook.{event}", None, "github", delivery)
    await db.commit()
    return {"received": True, "event": event}
