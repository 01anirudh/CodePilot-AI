"""
LangGraph Workflow Orchestration — wires all 9 agents into a StateGraph
with human-in-the-loop checkpoint and streaming support.
"""

from typing import TypedDict, Annotated
from langgraph.graph import StateGraph, END

import operator
from app.agents.supervisor import run_supervisor_agent


class WorkflowState(TypedDict):
    """Shared state flowing through the agent pipeline."""

    # Input
    workflow_id: str
    repository_id: str
    task_description: str
    workflow_type: str
    owner: str
    repo: str
    base_sha: str
    base_branch: str
    source_files: list
    route: str

    # Repository data
    repo_data: dict
    file_tree: list
    readme: str

    # Agent outputs
    analysis_result: dict
    knowledge_result: dict
    plan: dict
    codegen_result: dict
    refactor_result: dict
    testing_result: dict
    review_result: dict
    docs_result: dict
    github_result: dict

    # Control flow
    current_agent: str
    completed_steps: Annotated[list, operator.add]
    errors: Annotated[list, operator.add]
    human_approved: bool
    status: str
    logs: Annotated[list, operator.add]


# ─── Node Functions ──────────────────────────────────────────────────────────


async def analyzer_node(state: WorkflowState) -> dict:
    from app.agents.analyzer import run_analyzer_agent

    try:
        result = await run_analyzer_agent(
            repo_data=state.get("repo_data", {}),
            tree=state.get("file_tree", []),
            readme=state.get("readme", ""),
        )
        return {
            "analysis_result": result,
            "current_agent": "knowledge",
            "completed_steps": ["analyzer"],
            "logs": [
                {
                    "agent": "analyzer",
                    "status": "completed",
                    "message": f"Analyzed repo: {result.get('language', '?')} / {result.get('framework', '?')}",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "analyzer", "error": "Agent failed"}],
            "logs": [
                {"agent": "analyzer", "status": "error", "message": "Agent failed"}
            ],
            "current_agent": "planner",  # Continue with defaults
            "completed_steps": ["analyzer"],
            "analysis_result": {},
        }


async def knowledge_node(state: WorkflowState) -> dict:
    from app.agents.knowledge import run_knowledge_agent

    try:
        files = state.get("source_files", [])
        if not files:
            return {
                "completed_steps": ["knowledge"],
                "logs": [
                    {
                        "agent": "knowledge",
                        "status": "skipped",
                        "message": "No source sample",
                    }
                ],
            }
        result = await run_knowledge_agent(
            repository_id=state["repository_id"],
            files=files,
        )
        return {
            "knowledge_result": result,
            "current_agent": "planner",
            "completed_steps": ["knowledge"],
            "logs": [
                {
                    "agent": "knowledge",
                    "status": "completed",
                    "message": f"Embedded {result.get('chunks_embedded', 0)} chunks",
                }
            ],
        }
    except Exception:
        return {
            "completed_steps": ["knowledge"],
            "logs": [
                {
                    "agent": "knowledge",
                    "status": "skipped",
                    "message": "Optional embeddings unavailable",
                }
            ],
        }


async def planner_node(state: WorkflowState) -> dict:
    from app.agents.planner import run_planner_agent

    try:
        plan = await run_planner_agent(
            task_description=state["task_description"],
            repo_analysis=state.get("analysis_result", {}),
            workflow_type=state.get("workflow_type", "full"),
        )
        return {
            "plan": plan,
            "current_agent": "codegen",
            "completed_steps": ["planner"],
            "logs": [
                {
                    "agent": "planner",
                    "status": "completed",
                    "message": f"Plan created: {len(plan.get('steps', []))} steps",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "planner", "error": "Agent failed"}],
            "logs": [
                {"agent": "planner", "status": "error", "message": "Agent failed"}
            ],
            "current_agent": "codegen",
            "completed_steps": ["planner"],
            "plan": {},
        }


async def codegen_node(state: WorkflowState) -> dict:
    from app.agents.codegen import run_codegen_agent
    from app.agents.knowledge import semantic_search

    try:
        # Get relevant code snippets
        relevant_code = [
            {"payload": {"file_path": f["path"], "content": f["content"]}}
            for f in state.get("source_files", [])
        ]
        try:
            relevant_code = relevant_code + await semantic_search(
                state["task_description"],
                state["repository_id"],
                limit=5,
            )
        except Exception:
            pass

        plan_steps = state.get("plan", {}).get("steps", [])
        codegen_step = next(
            (s for s in plan_steps if s.get("agent") == "codegen"),
            {"action": "Generate code", "output": "code_files"},
        )

        result = await run_codegen_agent(
            task_description=state["task_description"],
            plan_step=codegen_step,
            repo_analysis=state.get("analysis_result", {}),
            relevant_code=relevant_code,
        )
        from app.agents.release_policy import validate_files

        validate_files(result.get("files"))
        return {
            "codegen_result": result,
            "current_agent": "testing",
            "completed_steps": ["codegen"],
            "logs": [
                {
                    "agent": "codegen",
                    "status": "completed",
                    "message": f"Generated {len(result.get('files', []))} files",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "codegen", "error": "Agent failed"}],
            "logs": [
                {"agent": "codegen", "status": "error", "message": "Agent failed"}
            ],
            "current_agent": "testing",
            "completed_steps": ["codegen"],
            "codegen_result": {"files": []},
        }


async def testing_node(state: WorkflowState) -> dict:
    from app.agents.testing import run_testing_agent

    try:
        result = await run_testing_agent(
            generated_code=(
                state.get("codegen_result") or {"files": state.get("source_files", [])}
            ),
            repo_analysis=state.get("analysis_result", {}),
            task_description=state["task_description"],
        )
        return {
            "testing_result": result,
            "current_agent": "reviewer",
            "completed_steps": ["testing"],
            "logs": [
                {
                    "agent": "testing",
                    "status": "completed",
                    "message": f"Generated {len(result['test_files'])} test files, not executed",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "testing", "error": "Agent failed"}],
            "logs": [
                {"agent": "testing", "status": "error", "message": "Agent failed"}
            ],
            "current_agent": "reviewer",
            "completed_steps": ["testing"],
            "testing_result": {},
        }


async def refactor_node(state: WorkflowState) -> dict:
    from app.agents.refactor import run_refactor_agent

    try:
        files = (
            state.get("codegen_result") or {"files": state.get("source_files", [])}
        ).get("files", [])
        result = await run_refactor_agent(
            files=files,
            repo_analysis=state.get("analysis_result", {}),
        )
        return {
            "refactor_result": result,
            "completed_steps": ["refactor"],
            "logs": [
                {
                    "agent": "refactor",
                    "status": "completed",
                    "message": f"Found {len(result.get('issues', []))} issues, quality improved {result.get('quality_score_before', 0)} → {result.get('quality_score_after', 0)}",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "refactor", "error": "Agent failed"}],
            "logs": [
                {"agent": "refactor", "status": "error", "message": "Agent failed"}
            ],
            "completed_steps": ["refactor"],
            "refactor_result": {},
        }


async def reviewer_node(state: WorkflowState) -> dict:
    from app.agents.reviewer import run_reviewer_agent

    try:
        result = await run_reviewer_agent(
            generated_code=(
                state.get("codegen_result") or {"files": state.get("source_files", [])}
            ),
            test_results=state.get("testing_result", {}),
            repo_analysis=state.get("analysis_result", {}),
        )
        return {
            "review_result": result,
            "current_agent": "docs",
            "completed_steps": ["reviewer"],
            "logs": [
                {
                    "agent": "reviewer",
                    "status": "completed",
                    "message": f"Review: {result.get('verdict', 'unknown')} (score: {result.get('overall_score', 0)}/100)",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "reviewer", "error": "Agent failed"}],
            "logs": [
                {"agent": "reviewer", "status": "error", "message": "Agent failed"}
            ],
            "current_agent": "docs",
            "completed_steps": ["reviewer"],
            "review_result": {"overall_score": 0, "verdict": "reject"},
        }


async def docs_node(state: WorkflowState) -> dict:
    from app.agents.docs import run_docs_agent

    try:
        result = await run_docs_agent(
            generated_code=(
                state.get("codegen_result") or {"files": state.get("source_files", [])}
            ),
            repo_analysis=state.get("analysis_result", {}),
            task_description=state["task_description"],
        )
        return {
            "docs_result": result,
            "current_agent": "human_approval",
            "completed_steps": ["docs"],
            "logs": [
                {
                    "agent": "docs",
                    "status": "completed",
                    "message": "Documentation generated",
                }
            ],
        }
    except Exception:
        return {
            "errors": [{"agent": "docs", "error": "Agent failed"}],
            "logs": [{"agent": "docs", "status": "error", "message": "Agent failed"}],
            "current_agent": "human_approval",
            "completed_steps": ["docs"],
            "docs_result": {},
        }


async def supervisor_node(state: WorkflowState) -> dict:
    result = await run_supervisor_agent(
        state["task_description"],
        state["completed_steps"],
        state.get("plan", {}),
        state["errors"],
        workflow_type=state["workflow_type"],
    )
    route = result["next"]
    # Publication is a separate worker operation, never a graph destination.
    if result.get("blocked") or route == "github":
        return {
            "route": "finish",
            "status": "failed",
            "errors": [{"agent": "supervisor", "error": result["reason"]}],
        }
    if route == "human_approval":
        if state.get("review_result", {}).get("verdict") != "approve":
            return {
                "route": "finish",
                "status": "failed",
                "errors": [{"agent": "reviewer", "error": "Review did not approve"}],
            }
        return {
            "route": "finish",
            "status": "awaiting_approval",
            "current_agent": "human_approval",
        }
    if route == "finish":
        return {"route": "finish", "status": "completed"}
    return {
        "route": route,
        "current_agent": route,
        "logs": [
            {
                "agent": "supervisor",
                "status": "routed",
                "message": f"Routing to {route}",
            }
        ],
    }


def build_workflow_graph():
    graph = StateGraph(WorkflowState)
    graph.add_node("supervisor", supervisor_node)
    nodes = {
        "analyzer": analyzer_node,
        "knowledge": knowledge_node,
        "planner": planner_node,
        "codegen": codegen_node,
        "testing": testing_node,
        "refactor": refactor_node,
        "reviewer": reviewer_node,
        "docs": docs_node,
    }
    for name, node in nodes.items():
        graph.add_node(name, node)
        graph.add_edge(name, "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        lambda state: state["route"],
        {**{name: name for name in nodes}, "finish": END},
    )
    graph.set_entry_point("supervisor")
    return graph.compile()


workflow_graph = build_workflow_graph()
