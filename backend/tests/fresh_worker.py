"""Restart regression. Uses only a copied fixture database and mocked GitHub."""

import sys
from unittest.mock import AsyncMock, patch
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app import database
from app.config import settings
from app.workers.tasks import resume_workflow


def main(path, wid):
    database.engine = create_async_engine("sqlite+aiosqlite:///" + path)
    database.AsyncSessionLocal = async_sessionmaker(
        database.engine, expire_on_commit=False
    )
    settings.REQUIRE_EXECUTED_TESTS = False
    gh = AsyncMock()
    gh.get_default_branch_sha.return_value = "1" * 40
    gh.create_commit.return_value = "2" * 40
    gh.create_pull_request.return_value = {
        "number": 8,
        "html_url": "https://github.com/demo/project/pull/8",
    }
    with (
        patch("app.agents.github_agent.GitHubService", return_value=gh),
        patch("app.workers.tasks.os") as env,
    ):
        env.getenv.return_value = "fixture"
        assert resume_workflow.run(wid) == {"status": "COMPLETED"}
        assert resume_workflow.run(wid) == {"status": "ignored"}
        gh.create_pull_request.assert_awaited_once()


if __name__ == "__main__":
    main(*sys.argv[1:])
