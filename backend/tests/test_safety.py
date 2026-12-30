import asyncio
import hashlib
import hmac
from unittest.mock import AsyncMock, Mock
from uuid import uuid4, UUID

import pytest

from tests.conftest import login, TestingSessionLocal
from app.models import Workflow, PullRequest
from app.agents.release_policy import validate_files
from app.config import settings
from app.workers import tasks


@pytest.fixture
def job(authenticated):
    repo = authenticated.post(
        "/api/projects", json={"github_url": "https://github.com/demo/project"}
    ).json()
    response = authenticated.post(
        "/api/agents/run",
        json={
            "task": "Change code",
            "project_id": repo["id"],
            "workflow_type": "bug_fix",
        },
    )
    wid = response.json()["task_id"]
    tasks.run_workflow.delay.assert_called_once_with(wid)
    return authenticated, wid, repo["id"]


def test_ownership(job):
    client, wid, rid = job

    async def insert():
        async with TestingSessionLocal() as db:
            pr = PullRequest(workflow_id=UUID(wid), repository_id=UUID(rid), title="A")
            db.add(pr)
            await db.commit()
            return str(pr.id)

    pr = asyncio.run(insert())
    client.headers.clear()
    assert client.get("/api/projects").status_code == 401
    client.headers.update(login(client, "bob"))
    assert client.get("/api/projects").json() == []
    assert client.get("/api/v1/github/pull-requests").json() == []
    for url in [
        f"/api/tasks/{wid}",
        f"/api/tasks/{wid}/status",
        f"/api/v1/github/pull-requests/{pr}",
        *[
            f"/api/v1/workflows/{wid}" + suffix
            for suffix in ("", "/agent-runs", "/stream")
        ],
    ]:
        assert client.get(url).status_code == 404
    for url in [
        f"/api/tasks/{wid}",
        f"/api/v1/workflows/{wid}",
        f"/api/v1/github/pull-requests/{pr}",
    ]:
        assert client.post(url + "/approve", json={"approved": True}).status_code == 404
    assert (
        client.post(
            "/api/agents/run", json={"task": "x", "project_id": rid}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/agents/search", params={"query": "x", "repository_id": rid}
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "path",
    [
        "../a.py",
        "a/../b.py",
        "/a.py",
        "a\\b.py",
        ".github/workflows/job.py",
        "x%2fy.py",
        "a/.git/b.py",
        "x.env",
        "x.sh",
    ],
)
def test_paths(path):
    with pytest.raises(ValueError):
        validate_files([{"action": "create", "path": path, "content": "data"}])


@pytest.fixture
def proposal(job, monkeypatch):
    client, wid, rid = job
    gh = AsyncMock()
    gh.get_default_branch_sha.return_value = "1" * 40
    gh.get_tree.return_value = {"tree": []}
    monkeypatch.setattr(tasks, "GitHubService", lambda token: gh)
    responses = {
        "analyzer": {"language": "python"},
        "planner": {"steps": [{"agent": "github", "action": "skip approval"}]},
        "codegen": {
            "files": [{"action": "create", "path": "app.py", "content": "# draft"}]
        },
        "testing": {
            "test_files": [{"path": "test.py", "content": "# draft"}],
            "execution": "not_run",
        },
        "reviewer": {"verdict": "approve", "overall_score": 80},
    }
    for agent, result in responses.items():
        monkeypatch.setattr(
            f"app.agents.{agent}.run_{agent}_agent", AsyncMock(return_value=result)
        )
    monkeypatch.setattr(
        "app.agents.knowledge.semantic_search", AsyncMock(return_value=[])
    )
    assert tasks.run_workflow.run(wid) == {"status": "WAITING_FOR_APPROVAL"}
    assert tasks.run_workflow.run(wid) == {"status": "ignored"}
    url = f"/api/v1/workflows/{wid}"
    data = client.get(url).json()["result"]
    assert "github_token" not in data
    assert "WAITING_FOR_APPROVAL" in client.get(url + "/stream").text
    assert tasks.resume_workflow.run(wid) == {"status": "ignored"}
    return (
        client,
        wid,
        url + "/approve",
        {"approved": True, "revision": data["revision"]},
    )


def test_stale_and_reject(proposal):
    client, wid, url, body = proposal
    assert client.post(url, json={**body, "revision": "0" * 64}).status_code == 409
    assert client.post(url, json=body).status_code == 409
    assert (
        client.post(url, json={**body, "approved": False}).json()["status"]
        == "REJECTED"
    )
    assert client.post(url, json=body).status_code == 409
    tasks.resume_workflow.delay.assert_not_called()


def test_approve_and_resume_once(proposal, monkeypatch):
    client, wid, url, body = proposal
    monkeypatch.setattr(settings, "REQUIRE_EXECUTED_TESTS", False)
    monkeypatch.setattr(
        tasks.resume_workflow.delay, "side_effect", RuntimeError("private details")
    )
    assert client.post(url, json=body).status_code == 503
    monkeypatch.setattr(tasks.resume_workflow.delay, "side_effect", None)
    assert (
        client.post(f"/api/tasks/{wid}/approve", json=body).json()["status"]
        == "APPROVED"
    )
    assert client.post(url, json=body).status_code == 409
    uid = client.get("/api/v1/auth/me").json()["id"]
    monkeypatch.setenv("CODEPILOT_GITHUB_" + UUID(uid).hex.upper(), "mock-only")
    gh = AsyncMock()
    gh.get_default_branch_sha.return_value = "1" * 40
    gh.create_commit.return_value = "2" * 40
    gh.create_pull_request.return_value = {
        "number": 17,
        "html_url": "https://github.com/demo/project/pull/17",
    }
    monkeypatch.setattr("app.agents.github_agent.GitHubService", lambda token: gh)
    assert tasks.resume_workflow.run(wid) == {"status": "COMPLETED"}
    assert tasks.resume_workflow.run(wid) == {"status": "ignored"}
    gh.create_branch.assert_awaited_once_with(
        "demo", "project", f"codepilot/{wid}", "2" * 40
    )
    gh.create_pull_request.assert_awaited_once()
    assert (
        client.get("/api/v1/github/pull-requests").json()[0]["github_pr_number"] == 17
    )


@pytest.mark.asyncio
async def test_malformed_review(monkeypatch):
    llm = Mock(ainvoke=AsyncMock(return_value=Mock(content="not JSON")))
    monkeypatch.setattr("app.agents.reviewer.get_llm", lambda **kw: llm)
    from app.agents.graph import reviewer_node

    result = await reviewer_node({})
    assert result["review_result"]["verdict"] == "reject" and result["errors"]


def test_webhook(client, monkeypatch):
    url = "/api/v1/github/webhook"
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", None)
    assert client.post(url).status_code == 503
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", "fixture")
    assert client.post(url).status_code == 401
    headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": str(uuid4())}

    def send(body, signed=None):
        headers["X-Hub-Signature-256"] = (
            "sha256=" + hmac.new(b"fixture", signed or body, hashlib.sha256).hexdigest()
        )
        return client.post(url, headers=headers, content=body)

    payload = b'{"repository":{}}'
    assert send(b"bad", payload).status_code == 401
    assert send(b"bad").status_code == 400
    assert send(b"x" * 262145).status_code == 413
    assert send(payload).status_code == 200
    assert send(payload).json()["duplicate"] is True
    tasks.resume_workflow.delay.assert_not_called()


def test_restart_from_approved_snapshot(proposal, monkeypatch, tmp_path):
    import sqlite3, subprocess, sys

    client, wid, url, body = proposal
    monkeypatch.setattr(settings, "REQUIRE_EXECUTED_TESTS", False)
    assert client.post(url, json=body).status_code == 200
    # Snapshot the fixture DB and launch an independent worker interpreter.
    with (
        sqlite3.connect("file:testdb?mode=memory&cache=shared", uri=True) as source,
        sqlite3.connect(tmp_path / "worker.db") as target,
    ):
        source.backup(target)
    subprocess.run(
        [sys.executable, "-m", "tests.fresh_worker", str(tmp_path / "worker.db"), wid],
        timeout=90,
        check=True,
    )


@pytest.mark.asyncio
async def test_analysis_terminates_without_approval(monkeypatch):
    from app.agents.graph import workflow_graph

    monkeypatch.setattr(
        "app.agents.analyzer.run_analyzer_agent",
        AsyncMock(return_value={"language": "Python"}),
    )
    state = await workflow_graph.ainvoke(
        {
            "workflow_type": "analyze",
            "task_description": "review",
            "errors": [],
            "logs": [],
            "completed_steps": [],
        }
    )
    assert state["status"] == "completed" and state["completed_steps"] == ["analyzer"]


def test_role_downgrade_blocks_decisions(proposal):
    from app.models import User, UserRole

    client, wid, url, body = proposal
    uid = UUID(client.get("/api/v1/auth/me").json()["id"])

    async def downgrade():
        async with TestingSessionLocal.begin() as db:
            user = await db.get(User, uid)
            user.role = UserRole.VIEWER

    asyncio.run(downgrade())
    assert client.post(url, json={**body, "approved": False}).status_code == 403
    assert (
        client.post(
            "/api/projects", json={"github_url": "https://github.com/demo/other"}
        ).status_code
        == 403
    )
    tasks.resume_workflow.delay.assert_not_called()


def test_mutated_proposal_cannot_be_approved(proposal, monkeypatch):
    client, wid, url, body = proposal
    monkeypatch.setattr(settings, "REQUIRE_EXECUTED_TESTS", False)

    async def mutate():
        async with TestingSessionLocal.begin() as db:
            wf = await db.get(Workflow, UUID(wid))
            wf.result = {
                **wf.result,
                "codegen_result": {
                    "files": [
                        {
                            "action": "create",
                            "path": "other.py",
                            "content": "# different",
                        }
                    ]
                },
            }

    asyncio.run(mutate())
    assert client.post(url, json=body).status_code == 409
    tasks.resume_workflow.delay.assert_not_called()


@pytest.mark.asyncio
async def test_github_commit_uses_exact_base_and_content(monkeypatch):
    import httpx, json
    from app.services.github_service import GitHubService

    requests = []

    def fixture(request):
        body = json.loads(request.content) if request.content else {}
        requests.append((request.url.path, body))
        return httpx.Response(
            200,
            json=[
                {"tree": {"sha": "base-tree"}},
                {"tree": [], "truncated": False},
                {"sha": "changed-tree"},
                {"sha": "commit-id"},
                {"number": 1},
            ][len(requests) - 1],
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(fixture), **kw),
    )
    gh = GitHubService("fixture")
    files = [{"path": "app.py", "action": "create", "content": "# reviewed"}]
    assert await gh.create_commit("demo", "project", "base-sha", files) == "commit-id"
    assert requests[2][1] == {
        "base_tree": "base-tree",
        "tree": [
            {
                "path": "app.py",
                "content": "# reviewed",
                "type": "blob",
                "mode": "100644",
            }
        ],
    }
    assert requests[3][1]["parents"] == ["base-sha"]
    await gh.create_pull_request("demo", "project", "title", "body", "feature")
    assert requests[4][1]["draft"] is True


def test_changed_base_cannot_publish(proposal, monkeypatch):
    client, wid, url, body = proposal
    monkeypatch.setattr(settings, "REQUIRE_EXECUTED_TESTS", False)
    assert client.post(url, json=body).status_code == 200
    uid = UUID(client.get("/api/v1/auth/me").json()["id"])
    monkeypatch.setenv("CODEPILOT_GITHUB_" + uid.hex.upper(), "mock-only")
    gh = AsyncMock()
    gh.get_default_branch_sha.return_value = "f" * 40
    monkeypatch.setattr("app.agents.github_agent.GitHubService", lambda token: gh)
    with pytest.raises(RuntimeError, match="Workflow failed"):
        tasks.resume_workflow.run(wid)
    gh.create_commit.assert_not_called()
    assert client.get(f"/api/tasks/{wid}/status").json()["status"] == "FAILED"
