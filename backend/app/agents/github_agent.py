"""Exclusive publication boundary. Only called after an atomic database claim."""

from app.agents.release_policy import check_proposal, release_blocker
from app.services.github_service import GitHubService
from app.config import settings


async def run_github_agent(workflow, repository, token):
    state = workflow.result
    check_proposal(state, workflow, repository)
    if (
        release_blocker(state)
        or state.get("approved_revision") != state["revision"]
        or state.get("approved_by") != str(workflow.created_by)
        or not token
    ):
        raise ValueError("Publication denied")
    if settings.REQUIRE_EXECUTED_TESTS:
        raise ValueError("Isolated test execution unavailable")
    client = GitHubService(token)
    owner, repo, base = state["owner"], state["repo"], state["base_branch"]
    branch = f"codepilot/{workflow.id}"
    if await client.get_default_branch_sha(owner, repo, base) != state["base_sha"]:
        raise ValueError("Base moved")
    commit = await client.create_commit(
        owner, repo, state["base_sha"], state["codegen_result"]["files"]
    )
    await client.create_branch(owner, repo, branch, commit)
    title = f"CodePilot proposal {str(workflow.id)[:8]}"
    pr = await client.create_pull_request(
        owner,
        repo,
        title,
        f"Reviewed proposal {state['revision']}. Generated tests were not executed.",
        branch,
        base,
    )
    return {
        "branch_name": branch,
        "pr_title": title,
        "pr_url": pr["html_url"],
        "pr_number": pr["number"],
    }
