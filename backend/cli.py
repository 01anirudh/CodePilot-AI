import argparse
import asyncio
import uuid
import sys

from app.agents.graph import workflow_graph


async def main():
    parser = argparse.ArgumentParser(description="CodePilot AI CLI")
    parser.add_argument(
        "--task",
        type=str,
        required=True,
        help="Task description (e.g., 'Fix the login bug')",
    )
    parser.add_argument(
        "--repo", type=str, default="local/repo", help="Repository format owner/repo"
    )

    args = parser.parse_args()

    owner = args.repo.split("/")[0] if "/" in args.repo else ""
    repo_name = args.repo.split("/")[1] if "/" in args.repo else args.repo

    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    initial_state = {
        "workflow_id": thread_id,
        "repository_id": args.repo,
        "task_description": args.task,
        "workflow_type": "full",
        "owner": owner,
        "repo": repo_name,
        "completed_steps": [],
        "errors": [],
        "logs": [],
        "human_approved": False,
    }

    print(f"\n🚀 Starting CodePilot Workflow for task: '{args.task}'")
    print("-" * 60)

    result = await workflow_graph.ainvoke(initial_state, config)
    print("Local preview:", result["status"])
    if result["status"] == "awaiting_approval":
        print(
            "Publication requires a workflow created and reviewed in the authenticated API."
        )
    if result.get("errors"):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
