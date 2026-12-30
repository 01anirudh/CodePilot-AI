"""Contention regression for an isolated loopback Postgres service."""

import asyncio
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import database
from app.agents.release_policy import revision
from app.agents.supervisor import pipeline_map
from app.config import settings
from app.models import Repository, User, Workflow, WorkflowStatus, WorkflowType
from app.routers.workflows import approve_workflow
from app.schemas.auth import PRApproval
from app.workers import tasks


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.environ.get("CP_TEST_PG_PASSWORD"),
    reason="disposable Postgres not configured",
)
async def test_simultaneous_approvals_and_worker_claims(monkeypatch):
    url = URL.create(
        "postgresql+asyncpg",
        username="cp_test",
        password=os.environ["CP_TEST_PG_PASSWORD"],
        host="127.0.0.1",
        port=int(os.environ.get("CP_TEST_PG_PORT", "55439")),
        database="postgres",
    )
    schema = "cp_test_" + uuid4().hex
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema}}
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(settings, "REQUIRE_EXECUTED_TESTS", False)
    uid, rid, wid = uuid4(), uuid4(), uuid4()
    state = {
        "workflow_id": str(wid),
        "repository_id": str(rid),
        "workflow_type": "bug_fix",
        "task_description": "fixture",
        "owner": "demo",
        "repo": "example",
        "base_branch": "main",
        "base_sha": "a" * 40,
        "completed_steps": pipeline_map["bug_fix"][:-2],
        "errors": [],
        "review_result": {"verdict": "approve", "overall_score": 80},
        "testing_result": {"execution": "not_run"},
        "codegen_result": {
            "files": [{"path": "demo.py", "action": "create", "content": "# fixture"}]
        },
    }
    state["revision"] = revision(state)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.run_sync(database.Base.metadata.create_all)
        async with sessions.begin() as session:
            session.add_all(
                [
                    User(
                        id=uid,
                        email="fixture@example.com",
                        username="alice",
                        hashed_password="unused",
                    ),
                    Repository(
                        id=rid, name="example", full_name="demo/example", owner_id=uid
                    ),
                    Workflow(
                        id=wid,
                        repository_id=rid,
                        created_by=uid,
                        task_description="fixture",
                        status=WorkflowStatus.WAITING_FOR_APPROVAL,
                        type=WorkflowType.BUG_FIX,
                        result=state,
                    ),
                ]
            )
        barrier = asyncio.Barrier(2)

        async def decide():
            async with sessions() as db:
                user = await db.get(User, uid)
                await barrier.wait()
                try:
                    await approve_workflow(
                        wid,
                        PRApproval(approved=True, revision=state["revision"]),
                        db,
                        user,
                    )
                except HTTPException as exc:
                    return exc.status_code
                return 200

        assert sorted(await asyncio.gather(decide(), decide())) == [200, 409]
        tasks.resume_workflow.delay.assert_called_once_with(str(wid))
        mock = AsyncMock()
        mock.get_default_branch_sha.return_value = "a" * 40
        mock.create_commit.return_value = "b" * 40
        mock.create_pull_request.return_value = {
            "number": 1,
            "html_url": "https://github.com/demo/example/pull/1",
        }
        monkeypatch.setattr("app.agents.github_agent.GitHubService", lambda token: mock)
        monkeypatch.setenv("CODEPILOT_GITHUB_" + uid.hex.upper(), "fixture")
        workers = await asyncio.gather(
            tasks.process(str(wid), True), tasks.process(str(wid), True)
        )
        assert sorted(r["status"] for r in workers) == ["COMPLETED", "ignored"]
        mock.create_pull_request.assert_awaited_once()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()
