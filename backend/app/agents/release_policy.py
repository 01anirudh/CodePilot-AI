import hashlib
import json
import re

"""Deterministic safety gate for GitHub side effects.

The LLM supervisor is advisory; it cannot authorize a repository write.
An AI review is not a substitute for executing tests.
"""


def release_blocker(state):
    if state.get("human_approved") is not True:
        return "Explicit human approval is required"
    if state.get("errors"):
        return "Workflow contains unresolved errors"
    review = state.get("review_result")
    if not isinstance(review, dict) or review.get("verdict") != "approve":
        return "An explicit successful review is required"
    code = state.get("codegen_result")
    if not isinstance(code, dict) or not code.get("files"):
        return "No generated files to publish"
    try:
        validate_files(code["files"])
    except ValueError:
        return "Invalid file proposal"
    return None


def validate_files(files):
    if not isinstance(files, list) or not 1 <= len(files) <= 8:
        raise ValueError("Expected 1–8 files")
    seen = set()
    total = 0
    for file in files:
        if not isinstance(file, dict) or file.get("action") not in ("create", "modify"):
            raise ValueError("Only explicit create and modify are supported")
        path, content = file.get("path"), file.get("content")
        if (
            not isinstance(path, str)
            or len(path) > 200
            or not isinstance(content, str)
            or not content.strip()
            or "\0" in content
        ):
            raise ValueError("Invalid path or content")
        parts = path.lower().split("/")
        if any(
            not re.fullmatch(r"[a-z0-9_][a-z0-9_.-]*", part) or part.endswith(".")
            for part in parts
        ):
            raise ValueError("Invalid path component")
        if not path.lower().endswith(
            (".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".go", ".rs", ".css", ".md")
        ):
            raise ValueError("Disallowed file type")
        total += len(content.encode())
        if path.lower() in seen or total > 16000:
            raise ValueError("Duplicate path or oversized proposal")
        seen.add(path.lower())


def revision(state):
    # Bind all displayed artifacts and the immutable base to this workflow.
    proposal = {
        k: state[k]
        for k in (
            "workflow_id",
            "repository_id",
            "workflow_type",
            "task_description",
            "owner",
            "repo",
            "base_branch",
            "base_sha",
            "codegen_result",
            "testing_result",
            "review_result",
            "completed_steps",
            "errors",
        )
    }
    for key in ("plan", "refactor_result", "docs_result"):
        proposal[key] = state.get(key)
    return hashlib.sha256(
        json.dumps(
            proposal, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def check_proposal(state, workflow, repository):
    from app.agents.supervisor import pipeline_map

    kind = workflow.type.value
    if (
        kind not in ("full", "bug_fix")
        or state.get("workflow_type") != kind
        or state.get("workflow_id") != str(workflow.id)
        or state.get("repository_id") != str(repository.id)
        or repository.owner_id != workflow.created_by
        or f"{state.get('owner')}/{state.get('repo')}" != repository.full_name
        or state.get("base_branch") != repository.default_branch
        or not re.fullmatch("[a-f0-9]{40}", state.get("base_sha", ""))
        or state.get("completed_steps") != pipeline_map[kind][:-2]
        or state.get("revision") != revision(state)
    ):
        raise ValueError("Invalid or stale proposal")
    validate_files(state["codegen_result"]["files"])
