"""
Planner Agent — receives a task description and decomposes it into
a structured execution plan with sub-tasks assigned to specific agents.
"""

import json
from typing import Any
from langchain_core.messages import HumanMessage, SystemMessage
from app.services.llm_service import get_llm

SYSTEM_PROMPT = """You are a senior software engineering lead AI. You receive a task request and a repository analysis, 
and you create a detailed execution plan for a team of specialized AI agents.

Available agents:
- analyzer: Analyzes repository structure and architecture
- knowledge: Searches code knowledge base semantically
- codegen: Generates new code (classes, functions, APIs)
- refactor: Refactors and improves existing code
- testing: Writes unit and integration tests
- reviewer: Reviews code for quality, security, performance
- docs: Generates documentation, README, UML diagrams
- github: Creates branches, commits, and pull requests

Return a JSON object with:
{
  "task_summary": "brief description of what needs to be done",
  "steps": [
    {
      "step": 1,
      "agent": "agent_name",
      "action": "specific action description",
      "input": "what data this step needs",
      "output": "what this step should produce",
      "depends_on": []
    }
  ],
  "estimated_duration_minutes": number,
  "complexity": "low|medium|high",
  "agents_required": ["list", "of", "agent", "names"],
  "risk_assessment": "brief risk notes",
  "success_criteria": "how to know if the task succeeded"
}

Return ONLY valid JSON."""


async def run_planner_agent(
    task_description: str,
    repo_analysis: dict[str, Any],
    workflow_type: str = "full",
) -> dict[str, Any]:
    """
    Decompose a developer task into a multi-agent execution plan.

    Args:
        task_description: Natural language task (e.g. "Fix the login bug")
        repo_analysis: Analysis result from analyzer agent
        workflow_type: Type of workflow

    Returns:
        Structured plan dict
    """
    llm = get_llm(temperature=0.2)

    context = f"""
Task: {task_description}
Workflow Type: {workflow_type}

Repository Analysis:
- Language: {repo_analysis.get("language", "Unknown")}
- Framework: {repo_analysis.get("framework", "Unknown")}
- Architecture: {repo_analysis.get("architecture_pattern", "Unknown")}
- Tech Stack: {", ".join(repo_analysis.get("tech_stack", []))}
- Complexity Score: {repo_analysis.get("complexity_score", 5)}/10
- Services: {", ".join(repo_analysis.get("services", [])[:5])}
- APIs: {", ".join(repo_analysis.get("apis", [])[:5])}
- Issues Detected: {", ".join(repo_analysis.get("issues_detected", [])[:3])}
"""

    messages = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=f"Create an execution plan for:\n{context}"),
    ]

    response = await llm.ainvoke(messages)
    content = response.content.strip()

    if content.startswith("```"):
        content = content.split("```")[1]
        if content.startswith("json"):
            content = content[4:]

    result = json.loads(content)
    if not isinstance(result, dict):
        raise ValueError("Expected an object")
    return result
