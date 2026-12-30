"""The planner may propose work, but only the server chooses transitions."""

from typing import Any
from app.config import settings

pipeline_map = {
    "analyze": ["analyzer"],
    "code_review": ["analyzer", "reviewer"],
    "generate_tests": ["analyzer", "testing", "reviewer"],
    "generate_docs": ["analyzer", "docs"],
    "refactor": ["analyzer", "refactor", "testing", "reviewer"],
    "bug_fix": [
        "analyzer",
        "knowledge",
        "planner",
        "codegen",
        "testing",
        "reviewer",
        "human_approval",
        "github",
    ],
    "full": [
        "analyzer",
        "knowledge",
        "planner",
        "codegen",
        "refactor",
        "testing",
        "reviewer",
        "docs",
        "human_approval",
        "github",
    ],
}


async def run_supervisor_agent(
    task_description: str,
    completed_steps: list[str],
    current_plan: dict[str, Any],
    errors: list[dict[str, Any]],
    human_approved: bool = False,
    workflow_type: str = "full",
) -> dict[str, Any]:
    steps = pipeline_map.get(workflow_type)
    if len(completed_steps) >= settings.AGENT_MAX_ITERATIONS:
        return {"next": "finish", "reason": "Iteration limit reached", "blocked": True}
    if errors or not steps or completed_steps != steps[: len(completed_steps)]:
        return {
            "next": "finish",
            "reason": "Invalid transition or agent failure",
            "blocked": True,
        }
    if len(steps) == len(completed_steps):
        return {"next": "finish", "reason": "Complete"}
    target = steps[len(completed_steps)]
    if target == "github" and human_approved is not True:
        return {"next": "finish", "reason": "Missing approval", "blocked": True}
    return {"next": target, "reason": "Next authorized step"}
