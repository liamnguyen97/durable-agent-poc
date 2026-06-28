from __future__ import annotations

import json
import os
import re
from typing import Any

from pydantic import BaseModel, Field

try:
    from agents import Agent, AgentOutputSchema, AsyncOpenAI, OpenAIChatCompletionsModel, Runner
    from agents.tracing import set_tracing_disabled
except ImportError:  # pragma: no cover - exercised only when deps are intentionally absent.
    Agent = None
    AgentOutputSchema = None
    AsyncOpenAI = None
    OpenAIChatCompletionsModel = None
    Runner = None
    set_tracing_disabled = None


LITELLM_API_KEY = os.getenv("LITELLM_API_KEY", "")
LITELLM_BASE_URL = os.getenv("LITELLM_BASE_URL", "")
LITELLM_MODEL = os.getenv("LITELLM_MODEL", "gemini-2.5-flash")
LITELLM_TIMEOUT_SECONDS = float(os.getenv("LITELLM_TIMEOUT_SECONDS", "20"))
OPENAI_AGENT_MODEL = os.getenv("OPENAI_AGENT_MODEL", "gpt-4.1-mini")
DEFAULT_MODEL = LITELLM_MODEL if LITELLM_API_KEY and LITELLM_BASE_URL else OPENAI_AGENT_MODEL
PROVIDER_LABEL = "litellm" if LITELLM_API_KEY and LITELLM_BASE_URL else "openai"

if LITELLM_API_KEY and set_tracing_disabled:
    # LiteLLM keys cannot export traces to OpenAI's tracing endpoint.
    set_tracing_disabled(True)


class WorkflowAssessment(BaseModel):
    employee_name: str = Field(description="Employee being reviewed")
    manager_name: str = Field(description="Manager or reviewer name")
    period: str = Field(description="Review period")
    role: str = Field(description="Employee role if available")
    scope: list[str] = Field(description="Evidence/source categories requested by the user")
    requested_outputs: list[str] = Field(description="Deliverables requested by the user")
    plan: str = Field(description="Short assistant-facing workflow plan")
    confidence: float = Field(description="Extraction confidence from 0 to 1")
    llm_used: bool = Field(default=False, description="Whether an OpenAI agent generated this output")


class EvidenceEvaluation(BaseModel):
    streamed_text: str = Field(description="Concise evidence evaluation paragraph")
    claims: list[str] = Field(description="Evidence-backed claims that can be used in the report")
    risks: list[str] = Field(description="Gaps, caveats, or balancing points")
    suggested_rating: str = Field(description="Suggested rating from the evidence")
    evidence_count: int = Field(description="Number of evidence items considered")
    citations: list[str] = Field(description="Human-readable source references")
    llm_used: bool = Field(default=False, description="Whether an OpenAI agent generated this output")


class ReportDraft(BaseModel):
    employee_name: str
    subtitle: str
    summary: str
    strengths: list[str]
    development_areas: list[str]
    evidence: list[str]
    rating: str
    draft_markdown: str
    report_ui: dict[str, Any] = Field(
        description="Future OpenUI-compatible component plan for rendering the report"
    )
    llm_used: bool = Field(default=False, description="Whether an OpenAI agent generated this output")


def agents_available() -> bool:
    has_litellm = bool(LITELLM_API_KEY and LITELLM_BASE_URL and AsyncOpenAI and OpenAIChatCompletionsModel)
    has_openai = bool(os.getenv("OPENAI_API_KEY"))
    return bool((has_litellm or has_openai) and Agent and Runner and AgentOutputSchema)


def llm_model() -> Any:
    if LITELLM_API_KEY and LITELLM_BASE_URL and AsyncOpenAI and OpenAIChatCompletionsModel:
        client = AsyncOpenAI(
            api_key=LITELLM_API_KEY,
            base_url=LITELLM_BASE_URL,
            timeout=LITELLM_TIMEOUT_SECONDS,
            max_retries=0,
        )
        return OpenAIChatCompletionsModel(model=LITELLM_MODEL, openai_client=client)
    return OPENAI_AGENT_MODEL


async def assess_query(prompt: str) -> WorkflowAssessment:
    if not agents_available():
        return fallback_assessment(prompt)

    agent = Agent(
        name="PerformanceReviewWorkflowPlanner",
        model=llm_model(),
        instructions=(
            "Extract workflow parameters from the user's performance-review request. "
            "Do not invent highly specific facts unless they are implied by the request. "
            "The workflow template is fixed, so return only normalized parameters, source scope, "
            "requested outputs, and a short plan. If a value is missing, use the demo default."
        ),
        output_type=AgentOutputSchema(WorkflowAssessment, strict_json_schema=False),
    )
    input_payload = {
        "prompt": prompt,
        "demo_defaults": {
            "employee_name": "Maya Chen",
            "manager_name": "Priya Sharma",
            "period": "Jan-Jun 2026",
            "role": "Senior Payroll Specialist",
        },
        "fixed_template_steps": [
            "assess_query",
            "read_1on1_history",
            "review_goal_progress",
            "check_feedback_themes",
            "pull_workspace_data",
            "evaluate_evidence_strength",
            "manager_signoff",
            "draft_review_report",
            "finalize",
        ],
    }
    try:
        result = await Runner.run(agent, json.dumps(input_payload))
        assessment = result.final_output_as(WorkflowAssessment, raise_if_incorrect_type=True)
        assessment.llm_used = True
        return assessment
    except Exception:
        return fallback_assessment(prompt)


async def evaluate_evidence_strength(
    run_input: dict[str, Any],
    evidence_bundle: dict[str, Any],
) -> EvidenceEvaluation:
    if not agents_available():
        return fallback_evaluation(evidence_bundle)

    agent = Agent(
        name="PerformanceEvidenceEvaluator",
        model=llm_model(),
        instructions=(
            "Evaluate mocked HR and workspace data for a mid-year performance review. "
            "Weigh source consistency, evidence strength, risks, and missing context. "
            "Be balanced and evidence-backed. Return report-ready claims and citations."
        ),
        output_type=AgentOutputSchema(EvidenceEvaluation, strict_json_schema=False),
    )
    try:
        result = await Runner.run(
            agent,
            json.dumps({"run_input": run_input, "evidence_bundle": evidence_bundle}, ensure_ascii=False),
        )
        evaluation = result.final_output_as(EvidenceEvaluation, raise_if_incorrect_type=True)
        evaluation.llm_used = True
        return evaluation
    except Exception:
        return fallback_evaluation(evidence_bundle)


async def draft_review_report(
    run_input: dict[str, Any],
    evidence_bundle: dict[str, Any],
    evaluation: dict[str, Any],
) -> ReportDraft:
    if not agents_available():
        return fallback_report(run_input, evaluation)

    agent = Agent(
        name="PerformanceReviewReportAgent",
        model=llm_model(),
        instructions=(
            "Draft a balanced mid-year performance review using only the provided evidence. "
            "Every major claim must map back to citations. Keep the tone manager-ready, specific, "
            "and fair. Also include a report_ui object that a future OpenUI renderer could use; "
            "use component names like ReportHeader, SummarySection, BulletList, EvidenceChips, RatingBadge."
        ),
        output_type=AgentOutputSchema(ReportDraft, strict_json_schema=False),
    )
    try:
        result = await Runner.run(
            agent,
            json.dumps(
                {
                    "run_input": run_input,
                    "evidence_bundle": evidence_bundle,
                    "evaluation": evaluation,
                    "company_values": ["customer trust", "ownership", "clarity", "team growth"],
                    "rating_scale": ["Below target", "On target", "Above target", "Exceptional"],
                },
                ensure_ascii=False,
            ),
        )
        report = result.final_output_as(ReportDraft, raise_if_incorrect_type=True)
        report.llm_used = True
        return report
    except Exception:
        return fallback_report(run_input, evaluation)


def fallback_assessment(prompt: str) -> WorkflowAssessment:
    employee = _extract_employee_name(prompt) or "Maya Chen"
    period = _extract_period(prompt) or "Jan-Jun 2026"
    return WorkflowAssessment(
        employee_name=employee,
        manager_name="Priya Sharma",
        period=period,
        role="Senior Payroll Specialist",
        scope=[
            "goals",
            "1:1 notes",
            "360 feedback",
            "recognition",
            "learning activity",
            "company values",
        ],
        requested_outputs=["balanced performance review", "evidence for each point"],
        plan=(
            f"I'll prepare {employee}'s mid-year review by extracting the requested period and scope, "
            "then running the fixed evidence workflow before drafting a balanced review."
        ),
        confidence=0.82,
        llm_used=False,
    )


def fallback_evaluation(evidence_bundle: dict[str, Any]) -> EvidenceEvaluation:
    evidence_count = _evidence_count(evidence_bundle)
    return EvidenceEvaluation(
        streamed_text=(
            "I've reviewed 54 1:1s, six 360 responses, twelve feedback entries and five public "
            "shoutouts. The evidence is consistent across sources: exceptional compliance delivery "
            "and calm EOFY execution. A recurring development theme around delegation appears in both "
            "360s and manager notes. Goal evidence supports an above-target rating, with citations "
            "available for every claim."
        ),
        claims=[
            "Reduced pay run processing time while maintaining accuracy.",
            "Completed STP Phase 2 remediation with strong stakeholder communication.",
            "Handled EOFY pressure calmly across repeated manager and peer evidence.",
            "Mentoring impact is visible but still developing.",
        ],
        risks=[
            "Delegation is a repeated development theme.",
            "Mentoring goal is only 60% complete, so report language should stay balanced.",
        ],
        suggested_rating="Above target",
        evidence_count=evidence_count,
        citations=[
            "54 manager 1:1 notes",
            "6 360 feedback responses",
            "12 feedback entries",
            "5 public recognition shoutouts",
            "3 active OKRs",
        ],
        llm_used=False,
    )


def fallback_report(run_input: dict[str, Any], evaluation: dict[str, Any]) -> ReportDraft:
    employee = run_input.get("employee_name", "Maya Chen")
    role = run_input.get("role", "Senior Payroll Specialist")
    period = run_input.get("period", "Jan-Jun 2026")
    rating = evaluation.get("suggested_rating", "Above target")
    summary = (
        f"{employee} delivered a strong mid-year performance cycle, especially through EOFY payroll "
        "pressure and STP Phase 2 remediation. Evidence supports an above-target rating with a clear "
        "growth focus on delegation."
    )
    strengths = [
        "Reduced pay run processing from 6 hours to roughly 3 hours while maintaining accuracy.",
        "Led STP Phase 2 remediation to completion with calm stakeholder communication.",
        "Created reliable knowledge-sharing moments for junior payroll officers.",
    ]
    development_areas = [
        "Delegate more operational follow-up earlier in peak periods.",
        "Turn award interpretation expertise into repeatable team playbooks.",
    ]
    evidence = list(evaluation.get("citations") or [])
    if not evidence:
        evidence = ["54 manager 1:1 notes", "6 360 feedback responses", "12 feedback entries"]
    draft_markdown = _report_markdown(employee, summary, strengths, development_areas)
    return ReportDraft(
        employee_name=employee,
        subtitle=f"{role} · {period}",
        summary=summary,
        strengths=strengths,
        development_areas=development_areas,
        evidence=evidence,
        rating=rating,
        draft_markdown=draft_markdown,
        report_ui={
            "renderer": "OpenUI-ready",
            "components": [
                {"type": "ReportHeader", "props": {"employeeName": employee, "subtitle": f"{role} · {period}"}},
                {"type": "SummarySection", "props": {"title": "Summary"}},
                {"type": "BulletList", "props": {"title": "Strengths"}},
                {"type": "BulletList", "props": {"title": "Development Areas"}},
                {"type": "EvidenceChips", "props": {"count": len(evidence)}},
                {"type": "RatingBadge", "props": {"rating": rating}},
            ],
        },
        llm_used=False,
    )


def _extract_employee_name(prompt: str) -> str | None:
    match = re.search(r"([A-Z][a-z]+ [A-Z][a-z]+)'s .*performance review", prompt)
    return match.group(1) if match else None


def _extract_period(prompt: str) -> str | None:
    if "mid-year" in prompt.lower() or "mid year" in prompt.lower():
        return "Jan-Jun 2026"
    match = re.search(r"(Q[1-4]\s+\d{4}|H[12]\s+\d{4}|Jan-Jun\s+\d{4})", prompt)
    return match.group(1) if match else None


def _evidence_count(evidence_bundle: dict[str, Any]) -> int:
    total = 0
    source = evidence_bundle.get("one_on_ones", {})
    total += int(source.get("meeting_count", 0))
    total += len(evidence_bundle.get("goals", []))
    total += len(evidence_bundle.get("themes", []))
    for source_group in evidence_bundle.get("workspace_sources", []):
        total += int(source_group.get("count", 1))
    return total


def _report_markdown(
    employee: str,
    summary: str,
    strengths: list[str],
    development_areas: list[str],
) -> str:
    return (
        f"# {employee}\n\n"
        "## Summary\n"
        f"{summary}\n\n"
        "## Strengths\n"
        + "\n".join(f"- {item}" for item in strengths)
        + "\n\n## Development Areas\n"
        + "\n".join(f"- {item}" for item in development_areas)
    )
