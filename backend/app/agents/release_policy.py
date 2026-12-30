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
    return None
