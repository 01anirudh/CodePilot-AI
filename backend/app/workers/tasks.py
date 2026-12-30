"""Database claims are the authority. Broker messages carry only object IDs."""

import os
import asyncio
import logging
import re
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update

from app.core.rbac import check_permission
from app import database
from app.agents.release_policy import revision
from app.config import settings
from app.models import (
    AgentRun,
    AgentStatus,
    AgentType,
    Repository,
    RepositoryStatus,
    Workflow,
    WorkflowStatus as Status,
    User,
    PullRequest,
)
from app.services.github_service import GitHubService
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def run_async(coro):
    async def execute():
        try:
            return await coro
        finally:
            if database.engine.name == "postgresql":
                await database.engine.dispose()

    return asyncio.run(execute())


async def _repository(db, repo_id, owner_id=None, *, resume=False):
    query = (
        select(Repository, User)
        .join(User, Repository.owner_id == User.id)
        .where(Repository.id == repo_id, User.is_active.is_(True))
    )
    if owner_id is not None:
        query = query.where(User.id == owner_id)
    repo, user = (await db.execute(query)).one()
    check_permission(user.role, "workflows:write" if owner_id else "repositories:write")
    if resume:
        check_permission(user.role, "workflows:approve")
    if not re.fullmatch(
        r"[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repo.full_name or ""
    ):
        raise ValueError("Invalid repository")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo.default_branch or ""):
        raise ValueError("Invalid branch")
    # A per-user secret mount is optional. Never fall back to a global admin token.
    return repo, os.environ.get(f"CODEPILOT_GITHUB_{user.id.hex.upper()}")


@celery_app.task(time_limit=300)
def analyze_repository(repository_id):
    async def analyze():
        async with database.AsyncSessionLocal() as db:
            rid = UUID(repository_id)
            try:
                from app.agents.analyzer import run_analyzer_agent

                repo, token = await _repository(db, rid)
                owner, name = repo.full_name.split("/")
                await db.commit()
                gh = GitHubService(token)
                metadata = await gh.get_repository(owner, name)
                repo.default_branch = metadata["default_branch"]
                tree = (await gh.get_tree(owner, name))["tree"][:100]
                try:
                    readme = (await gh.get_file_content(owner, name, "README.md"))[
                        :8000
                    ]
                except Exception:
                    readme = ""
                analysis = await run_analyzer_agent(
                    repo_data=metadata, tree=tree, readme=readme
                )
                repo.status = RepositoryStatus.ANALYZED
                repo.folder_structure = {"tree": tree}
                repo.analysis_result = analysis
                repo.language, repo.framework = (
                    analysis.get("language"),
                    analysis.get("framework"),
                )
                await db.commit()
            except Exception:
                await db.rollback()
                await db.execute(
                    update(Repository)
                    .where(Repository.id == rid)
                    .values(status=RepositoryStatus.ERROR)
                )
                await db.commit()
                raise RuntimeError("Repository analysis failed") from None

    return run_async(analyze())


async def _prepare(wf, repo, token):
    owner, name = repo.full_name.split("/")
    gh = GitHubService(token)
    sha = await gh.get_default_branch_sha(owner, name, repo.default_branch)
    tree = (await gh.get_tree(owner, name, sha))["tree"][:200]
    files = []
    for item in tree:
        path = item["path"]
        if (
            item.get("mode") == "100644"
            and 0 < item.get("size", 0) <= 4000
            and re.fullmatch(
                r"(?:[\w-]+/)*[\w-]+\.(?:py|java|go|ts|js|tsx|jsx|rs)", path
            )
            and not re.search(r"secret|credential|config|private", path, re.I)
        ):
            files.append(
                {
                    "path": path,
                    "content": (await gh.get_file_content(owner, name, path, sha))[
                        :4000
                    ],
                }
            )
            if len(files) == 3:
                break
    if not files and wf.type.value in ("code_review", "refactor", "generate_tests"):
        raise ValueError("No source sample available")
    return {
        "workflow_id": str(wf.id),
        "repository_id": str(repo.id),
        "workflow_type": wf.type.value,
        "task_description": wf.task_description,
        "owner": owner,
        "repo": name,
        "base_sha": sha,
        "base_branch": repo.default_branch,
        "file_tree": tree,
        "repo_data": {"name": name, "language": repo.language or ""},
        "readme": "",
        "source_files": files,
        "completed_steps": [],
        "errors": [],
        "logs": [],
        "human_approved": False,
    }


async def _generate(db, wf, repo, token):
    from app.agents.graph import workflow_graph

    initial = await _prepare(wf, repo, token)
    previous = 0
    async for state in workflow_graph.astream(initial, stream_mode="values"):
        if len(state["completed_steps"]) <= previous:
            continue
        previous += 1
        agent = state["completed_steps"][-1]
        wf.iteration = previous
        wf.current_agent = agent
        wf.messages = list(state["logs"])
        wf.result = {"logs": wf.messages}
        db.add(
            AgentRun(
                workflow_id=wf.id,
                agent_type=AgentType(agent),
                status=AgentStatus.FAILED
                if state["errors"]
                else (
                    AgentStatus.SKIPPED
                    if state["logs"][-1]["status"] == "skipped"
                    else AgentStatus.COMPLETED
                ),
                iteration=previous,
                completed_at=datetime.utcnow(),
            )
        )
        await db.commit()
    wf.plan = state.get("plan")
    wf.files_changed = (state.get("codegen_result") or {}).get("files", [])
    wf.errors = state["errors"]
    result = {
        k: v
        for k, v in state.items()
        if k not in ("repo_data", "readme", "file_tree", "source_files")
    }
    if state["status"] == "awaiting_approval" and not wf.errors:
        result["revision"] = revision(result)
        result["execution_required"] = settings.REQUIRE_EXECUTED_TESTS
        wf.status = Status.WAITING_FOR_APPROVAL
        wf.current_agent = "human_approval"
    else:
        wf.status = (
            Status.COMPLETED
            if state["status"] == "completed" and not wf.errors
            else Status.FAILED
        )
        wf.completed_at = datetime.utcnow()
        wf.current_agent = wf.status.value.lower()
    wf.result = result


async def process(workflow_id, resume=False):
    from app.agents.github_agent import run_github_agent

    wid = UUID(workflow_id)
    expected = Status.APPROVED if resume else Status.QUEUED
    async with database.AsyncSessionLocal() as db:
        claimed = await db.execute(
            update(Workflow)
            .where(Workflow.id == wid, Workflow.status == expected)
            .values(
                status=Status.RUNNING,
                current_agent="github" if resume else "supervisor",
            )
        )
        await db.commit()
        if claimed.rowcount != 1:
            return {"status": "ignored"}
        try:
            wf = await db.get(Workflow, wid)
            repo, token = await _repository(
                db, wf.repository_id, wf.created_by, resume=resume
            )
            wf.started_at = wf.started_at or datetime.utcnow()
            await db.commit()
            async with asyncio.timeout(settings.AGENT_TIMEOUT_SECONDS):
                if resume:
                    pr = await run_github_agent(wf, repo, token)
                    wf.result = {
                        **wf.result,
                        "github_result": pr,
                        "status": "completed",
                    }
                    wf.status = Status.COMPLETED
                    wf.completed_at = datetime.utcnow()
                    wf.current_agent = "completed"
                    db.add(
                        PullRequest(
                            workflow_id=wid,
                            repository_id=repo.id,
                            title=pr["pr_title"],
                            branch_name=pr["branch_name"],
                            base_branch=repo.default_branch,
                            github_pr_number=pr["pr_number"],
                            github_pr_url=pr["pr_url"],
                            approved_by_id=wf.created_by,
                        )
                    )
                else:
                    await _generate(db, wf, repo, token)
            await db.commit()
            return {"status": wf.status.value}
        except Exception as exc:
            await db.rollback()
            logger.error(
                "workflow_failed workflow=%s stage=%s kind=%s",
                wid,
                expected.name,
                type(exc).__name__,
            )
            await db.execute(
                update(Workflow)
                .where(Workflow.id == wid, Workflow.status == Status.RUNNING)
                .values(
                    status=Status.FAILED,
                    error_message="Worker failed. Check provider and repository configuration.",
                    completed_at=datetime.utcnow(),
                )
            )
            await db.commit()
            raise RuntimeError("Workflow failed") from None


@celery_app.task(time_limit=600)
def run_workflow(workflow_id):
    return run_async(process(workflow_id))


@celery_app.task(time_limit=600)
def resume_workflow(workflow_id):
    return run_async(process(workflow_id, resume=True))


@celery_app.task(
    name="app.workers.tasks.generate_embeddings",
    bind=True,
    max_retries=3,
)
def generate_embeddings(self, repository_id: str, files: list[dict]):
    """Celery task: generate and store code embeddings in Qdrant."""

    async def _run():
        from app.agents.knowledge import run_knowledge_agent

        try:
            result = await run_knowledge_agent(
                repository_id=repository_id,
                files=files,
            )
            return result
        finally:
            from app.database import engine

            if getattr(engine, "name", "") == "postgresql":
                await engine.dispose()

    return run_async(_run())
