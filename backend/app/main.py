from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from app.agents import performance_review as review_agents


Status = str
STATE_DIR = Path(__file__).resolve().parents[1] / ".poc_state"
STATE_FILE = STATE_DIR / "workflows.json"

PROMPT = (
    "I'm preparing Maya Chen's mid-year performance review. Pull together her goals, "
    "1:1 notes, 360 feedback, recognition and learning activity, and draft a balanced "
    "review with evidence for each point."
)

PLANNED_STEPS = [
    {
        "key": "assess_query",
        "title": "Assessing query",
        "description": "Understand the request and plan the evidence-gathering workflow.",
        "depends_on": [],
    },
    {
        "key": "read_1on1_history",
        "title": "Reading 1:1 meeting history",
        "description": "Read recurring notes from manager 1:1s.",
        "depends_on": ["assess_query"],
    },
    {
        "key": "review_goal_progress",
        "title": "Reviewing goal progress",
        "description": "Evaluate progress against active goals.",
        "depends_on": ["assess_query"],
    },
    {
        "key": "check_feedback_themes",
        "title": "Checking for themes across feedback and 360 reviews",
        "description": "Cluster repeated feedback themes.",
        "depends_on": ["assess_query"],
    },
    {
        "key": "pull_workspace_data",
        "title": "Pulling performance data from your workspace",
        "description": "Collect supporting data from HR and collaboration systems.",
        "depends_on": ["assess_query"],
    },
    {
        "key": "evaluate_evidence_strength",
        "title": "Evaluating evidence strength",
        "description": "Check whether claims are backed by consistent evidence.",
        "depends_on": [
            "read_1on1_history",
            "review_goal_progress",
            "check_feedback_themes",
            "pull_workspace_data",
        ],
    },
    {
        "key": "manager_signoff",
        "title": "Manager sign-off",
        "description": "Wait for approval before drafting the review.",
        "depends_on": ["evaluate_evidence_strength"],
    },
    {
        "key": "draft_review_report",
        "title": "Draft review report",
        "description": "Generate the evidence-backed draft.",
        "depends_on": ["manager_signoff"],
    },
    {
        "key": "finalize",
        "title": "Finalize",
        "description": "Store final artifacts and complete the run.",
        "depends_on": ["draft_review_report"],
    },
]

app = FastAPI(title="Durable Workflow Chatbot POC")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_origin_regex=(
        r"https?://("
        r"localhost|127\.0\.0\.1|0\.0\.0\.0|"
        r"10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[0-1])\.\d+\.\d+"
        r")(:\d+)?"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

state_lock = asyncio.Lock()
subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
active_tasks: dict[str, asyncio.Task[None]] = {}
signoff_waits: dict[str, asyncio.Event] = {}
TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def empty_state() -> dict[str, Any]:
    return {"runs": {}, "events": {}, "artifacts": {}, "external_waits": {}}


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return empty_state()
    with STATE_FILE.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_file = STATE_FILE.with_suffix(".tmp")
    with tmp_file.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2)
    tmp_file.replace(STATE_FILE)


def build_step(run_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    now = utc_now()
    return {
        "id": str(uuid4()),
        "run_id": run_id,
        "key": spec["key"],
        "title": spec["title"],
        "description": spec.get("description"),
        "status": "blocked" if spec["depends_on"] else "pending",
        "depends_on": spec["depends_on"],
        "progress_pct": 0,
        "progress_label": None,
        "summary": None,
        "output": {},
        "error": None,
        "started_at": None,
        "finished_at": None,
        "created_at": now,
        "updated_at": now,
    }


def latest_seq(events: list[dict[str, Any]]) -> int:
    if not events:
        return 0
    return int(events[-1]["seq"])


def snapshot_from_state(state: dict[str, Any], run_id: str) -> dict[str, Any]:
    run = state["runs"].get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    return {
        "run": run["run"],
        "steps": list(run["steps"].values()),
        "artifacts": state["artifacts"].get(run_id, []),
        "last_seq": latest_seq(state["events"].get(run_id, [])),
    }


async def publish(run_id: str, event: dict[str, Any]) -> None:
    for queue in list(subscribers.get(run_id, set())):
        await queue.put(event)


async def append_event(
    run_id: str,
    event_type: str,
    payload: dict[str, Any],
    step_key: str | None = None,
) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        events = state["events"].setdefault(run_id, [])
        event = {
            "id": str(uuid4()),
            "run_id": run_id,
            "seq": latest_seq(events) + 1,
            "step_key": step_key,
            "type": event_type,
            "payload": payload,
            "created_at": utc_now(),
        }
        events.append(event)
        save_state(state)
    await publish(run_id, event)
    return event


async def mutate_run(run_id: str, patch: dict[str, Any], event_type: str = "run.status") -> None:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        if not run:
            return
        run["run"].update(patch)
        run["run"]["updated_at"] = utc_now()
        save_state(state)
    await append_event(run_id, event_type, patch)


def patch_is_cancel_state(patch: dict[str, Any]) -> bool:
    return patch.get("status") == "cancelled"


async def mutate_step(
    run_id: str,
    step_key: str,
    patch: dict[str, Any],
    event_type: str = "step.status",
) -> None:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        if not run:
            return
        if run["run"].get("status") == "cancelled" and not patch_is_cancel_state(patch):
            return
        step = run["steps"][step_key]
        if step.get("status") == "cancelled" and not patch_is_cancel_state(patch):
            return
        if "output" in patch:
            merged_output = {**step.get("output", {}), **patch["output"]}
            patch = {**patch, "output": merged_output}
        step.update(patch)
        step["updated_at"] = utc_now()
        save_state(state)
        event_payload = deepcopy(patch)
    await append_event(run_id, event_type, event_payload, step_key)


async def create_artifact(
    run_id: str,
    artifact_type: str,
    title: str,
    content_markdown: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    existing = await get_artifact_by_type(run_id, artifact_type)
    if existing:
        return existing
    artifact = {
        "id": str(uuid4()),
        "run_id": run_id,
        "artifact_type": artifact_type,
        "title": title,
        "content_markdown": content_markdown,
        "payload": payload,
        "created_at": utc_now(),
    }
    async with state_lock:
        state = load_state()
        state["artifacts"].setdefault(run_id, []).append(artifact)
        save_state(state)
    await append_event(
        run_id,
        "artifact.created",
        {
            "artifact_type": artifact_type,
            "title": title,
            "artifact": artifact,
        },
    )
    return artifact


async def is_cancelled(run_id: str) -> bool:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        return bool(run and run["run"]["status"] == "cancelled")


async def get_run_input(run_id: str) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        if not run:
            return {}
        return deepcopy(run["run"].get("input", {}))


async def get_step_output(run_id: str, step_key: str) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        if not run:
            return {}
        return deepcopy(run["steps"].get(step_key, {}).get("output", {}))


async def get_step_status(run_id: str, step_key: str) -> str | None:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        if not run:
            return None
        step = run["steps"].get(step_key)
        return step.get("status") if step else None


async def step_is_completed(run_id: str, step_key: str) -> bool:
    return await get_step_status(run_id, step_key) == "completed"


async def get_artifact_by_type(run_id: str, artifact_type: str) -> dict[str, Any] | None:
    async with state_lock:
        state = load_state()
        for artifact in state["artifacts"].get(run_id, []):
            if artifact.get("artifact_type") == artifact_type:
                return deepcopy(artifact)
    return None


async def ensure_external_wait(run_id: str) -> None:
    async with state_lock:
        state = load_state()
        waits = state["external_waits"].setdefault(run_id, [])
        for wait in waits:
            if wait["step_key"] == "manager_signoff" and wait["status"] == "open":
                return
        waits.append(
            {
                "id": str(uuid4()),
                "run_id": run_id,
                "step_key": "manager_signoff",
                "wait_type": "manager_signoff",
                "status": "open",
                "external_ref": "manager:priya-sharma",
                "payload": {"action": "signoff"},
                "created_at": utc_now(),
                "resolved_at": None,
            }
        )
        save_state(state)


async def build_evidence_bundle(run_id: str) -> dict[str, Any]:
    one_on_one = await get_step_output(run_id, "read_1on1_history")
    goals = await get_step_output(run_id, "review_goal_progress")
    themes = await get_step_output(run_id, "check_feedback_themes")
    workspace = await get_step_output(run_id, "pull_workspace_data")
    return {
        "one_on_ones": {
            "meeting_count": 54,
            "period": "Jan-Jun 2026",
            "manager": "Priya Sharma",
            "recurring_topics": ["EOFY workload", "delegation", "career path"],
            "summary": one_on_one.get("source", {}).get("meta"),
        },
        "goals": goals.get("goals", []),
        "themes": themes.get("themes", []),
        "workspace_sources": workspace.get("sources", []),
        "recognition": [
            "5 public shoutouts for EOFY calm execution",
            "Repeated praise for award interpretation accuracy",
        ],
        "learning": [
            "3 learning activities completed",
            "Mentoring playbook still in progress",
        ],
    }


async def step_started(run_id: str, step_key: str) -> None:
    await mutate_step(
        run_id,
        step_key,
        {"status": "running", "started_at": utc_now(), "progress_pct": 5},
        "step.status",
    )


async def step_progress(
    run_id: str,
    step_key: str,
    progress_pct: int,
    progress_label: str,
    output: dict[str, Any] | None = None,
) -> None:
    patch: dict[str, Any] = {"progress_pct": progress_pct, "progress_label": progress_label}
    if output:
        patch["output"] = output
    await mutate_step(run_id, step_key, patch, "step.progress")


async def step_completed(
    run_id: str,
    step_key: str,
    summary: str,
    output: dict[str, Any] | None = None,
) -> None:
    patch: dict[str, Any] = {
        "status": "completed",
        "progress_pct": 100,
        "progress_label": "Completed",
        "summary": summary,
        "finished_at": utc_now(),
    }
    if output:
        patch["output"] = output
    await mutate_step(run_id, step_key, patch, "step.status")


def split_progress_text(text: str) -> list[str]:
    parts = [part.strip() for part in text.replace("\n", " ").split(".") if part.strip()]
    if not parts:
        return [text]
    return [f"{part}." for part in parts]


def schedule_workflow(run_id: str) -> None:
    existing = active_tasks.get(run_id)
    if existing and not existing.done():
        return
    task = asyncio.create_task(run_performance_review(run_id))
    active_tasks[run_id] = task

    def cleanup(done_task: asyncio.Task[None]) -> None:
        if active_tasks.get(run_id) is done_task:
            active_tasks.pop(run_id, None)

    task.add_done_callback(cleanup)


async def run_collection_step(
    run_id: str,
    step_key: str,
    checkpoints: list[tuple[int, str, dict[str, Any] | None]],
    summary: str,
    final_output: dict[str, Any],
) -> None:
    if await step_is_completed(run_id, step_key):
        return
    await step_started(run_id, step_key)
    for progress_pct, label, output in checkpoints:
        if await is_cancelled(run_id):
            return
        await asyncio.sleep(0.65)
        await step_progress(run_id, step_key, progress_pct, label, output)
    await step_completed(run_id, step_key, summary, final_output)


async def run_performance_review(run_id: str) -> None:
    try:
        await mutate_run(run_id, {"status": "running"})
        if await is_cancelled(run_id):
            return
        if not await step_is_completed(run_id, "assess_query"):
            await step_started(run_id, "assess_query")
            run_input = await get_run_input(run_id)
            prompt = run_input.get("prompt", PROMPT)
            await step_progress(
                run_id,
                "assess_query",
                35,
                "Extracting employee, period and scope",
                {"agent": {"name": "PerformanceReviewWorkflowPlanner", "status": "running"}},
            )
            assessment = await review_agents.assess_query(prompt)
            assessment_payload = assessment.model_dump()
            await mutate_run(
                run_id,
                {
                    "input": {
                        **run_input,
                        "employee_name": assessment.employee_name,
                        "manager_name": assessment.manager_name,
                        "period": assessment.period,
                        "role": assessment.role,
                        "scope": assessment.scope,
                        "requested_outputs": assessment.requested_outputs,
                    }
                },
            )
            await append_event(
                run_id,
                "agent.completed",
                {
                    "agent": "PerformanceReviewWorkflowPlanner",
                    "llm_used": assessment.llm_used,
                    "provider": review_agents.PROVIDER_LABEL if assessment.llm_used else "fallback",
                    "model": review_agents.DEFAULT_MODEL if assessment.llm_used else "fallback",
                },
                "assess_query",
            )
            await step_progress(
                run_id,
                "assess_query",
                80,
                "Workflow parameters extracted",
                {"plan": assessment.plan, "assessment": assessment_payload},
            )
            await step_completed(
                run_id,
                "assess_query",
                "Workflow planned across HR evidence, feedback themes, workspace data and sign-off.",
                {"plan": assessment.plan, "assessment": assessment_payload},
            )
        if await is_cancelled(run_id):
            return

        collection_tasks = [
            run_collection_step(
                run_id,
                "read_1on1_history",
                [
                    (35, "Scanning recurring notes", None),
                    (
                        75,
                        "54 meetings indexed",
                        {
                            "source": {
                                "title": "1:1 - Priya Sharma x Maya Chen",
                                "meta": "54 meetings · Jan-Jun 2026 · recurring topics: EOFY workload, delegation, career path",
                                "duration": "1s",
                            }
                        },
                    ),
                ],
                "Found recurring themes around EOFY workload, delegation and career path.",
                {
                    "source": {
                        "title": "1:1 - Priya Sharma x Maya Chen",
                        "meta": "54 meetings · Jan-Jun 2026 · recurring topics: EOFY workload, delegation, career path",
                        "duration": "1s",
                    }
                },
            ),
            run_collection_step(
                run_id,
                "review_goal_progress",
                [
                    (40, "2 of 3 goals reviewed", None),
                    (
                        80,
                        "3 of 3 goals reviewed",
                        {
                            "goals": [
                                {"title": "Cut pay run processing 6h -> 3h", "pct": 80},
                                {"title": "Lead STP Phase 2 remediation", "pct": 100},
                                {"title": "Mentor 2 junior payroll officers", "pct": 60},
                            ]
                        },
                    ),
                ],
                "Goal evidence supports strong delivery with one mentoring goal still in progress.",
                {
                    "goals": [
                        {"title": "Cut pay run processing 6h -> 3h", "pct": 80},
                        {"title": "Lead STP Phase 2 remediation", "pct": 100},
                        {"title": "Mentor 2 junior payroll officers", "pct": 60},
                    ]
                },
            ),
            run_collection_step(
                run_id,
                "check_feedback_themes",
                [
                    (30, "Grouping feedback phrases", None),
                    (
                        90,
                        "6 themes identified",
                        {
                            "themes": [
                                "delegation",
                                "award interpretation",
                                "EOFY delivery",
                                "stakeholder comms",
                                "mentoring",
                                "accuracy under pressure",
                            ]
                        },
                    ),
                ],
                "Feedback themes are consistent across manager, peer and 360 sources.",
                {
                    "themes": [
                        "delegation",
                        "award interpretation",
                        "EOFY delivery",
                        "stakeholder comms",
                        "mentoring",
                        "accuracy under pressure",
                    ]
                },
            ),
            run_collection_step(
                run_id,
                "pull_workspace_data",
                [
                    (25, "Connecting to HR sources", None),
                    (
                        70,
                        "8 source groups loaded",
                        {
                            "sources": [
                                {"label": "360 Reviews", "meta": "6 responses", "tone": "purple"},
                                {"label": "Performance Review", "meta": "H2 2025", "tone": "purple"},
                                {"label": "9-Box Talent Grid", "meta": "", "tone": "green"},
                                {"label": "Feedback", "meta": "12 entries", "tone": "green"},
                                {"label": "Company Feed", "meta": "5 shoutouts", "tone": "gold"},
                                {"label": "Learning", "meta": "3 courses", "tone": "gold"},
                                {"label": "Company Values", "meta": "", "tone": "blue"},
                                {"label": "Goals (OKRs)", "meta": "3 active", "tone": "blue"},
                            ]
                        },
                    ),
                ],
                "Workspace evidence was collected from eight deterministic mock sources.",
                {
                    "sources": [
                        {"label": "360 Reviews", "meta": "6 responses", "tone": "purple"},
                        {"label": "Performance Review", "meta": "H2 2025", "tone": "purple"},
                        {"label": "9-Box Talent Grid", "meta": "", "tone": "green"},
                        {"label": "Feedback", "meta": "12 entries", "tone": "green"},
                        {"label": "Company Feed", "meta": "5 shoutouts", "tone": "gold"},
                        {"label": "Learning", "meta": "3 courses", "tone": "gold"},
                        {"label": "Company Values", "meta": "", "tone": "blue"},
                        {"label": "Goals (OKRs)", "meta": "3 active", "tone": "blue"},
                    ]
                },
            ),
        ]
        await asyncio.gather(*collection_tasks)
        if await is_cancelled(run_id):
            return

        if not await step_is_completed(run_id, "evaluate_evidence_strength"):
            await step_started(run_id, "evaluate_evidence_strength")
            await step_progress(
                run_id,
                "evaluate_evidence_strength",
                18,
                "Preparing evidence bundle",
            )
            run_input = await get_run_input(run_id)
            evidence_bundle = await build_evidence_bundle(run_id)
            await step_progress(
                run_id,
                "evaluate_evidence_strength",
                38,
                "Evaluating source consistency",
                {"evidence_bundle": evidence_bundle},
            )
            evaluation = await review_agents.evaluate_evidence_strength(run_input, evidence_bundle)
            await append_event(
                run_id,
                "agent.completed",
                {
                    "agent": "PerformanceEvidenceEvaluator",
                    "llm_used": evaluation.llm_used,
                    "provider": review_agents.PROVIDER_LABEL if evaluation.llm_used else "fallback",
                    "model": review_agents.DEFAULT_MODEL if evaluation.llm_used else "fallback",
                },
                "evaluate_evidence_strength",
            )
            evaluation_parts = split_progress_text(evaluation.streamed_text)
            paragraph = ""
            for index, part in enumerate(evaluation_parts, start=1):
                await asyncio.sleep(0.45)
                paragraph = f"{paragraph} {part}".strip()
                await step_progress(
                    run_id,
                    "evaluate_evidence_strength",
                    45 + round(index * (45 / max(len(evaluation_parts), 1))),
                    f"{index} of {len(evaluation_parts)} evidence checks complete",
                    {"streamed_text": paragraph, "evaluation": evaluation.model_dump()},
                )
            await step_completed(
                run_id,
                "evaluate_evidence_strength",
                "Evidence quality is strong enough to draft a balanced review.",
                {"streamed_text": paragraph, "evaluation": evaluation.model_dump()},
            )

        manager_status = await get_step_status(run_id, "manager_signoff")
        if manager_status != "completed":
            if manager_status != "waiting_external":
                await mutate_step(
                    run_id,
                    "manager_signoff",
                    {
                        "status": "waiting_external",
                        "started_at": utc_now(),
                        "progress_pct": 50,
                        "progress_label": "Waiting for manager sign-off",
                        "output": {
                            "approval": {
                                "title": "Manager sign-off required",
                                "body": "Review the evidence summary before generating the draft performance review.",
                            }
                        },
                    },
                    "step.waiting_external",
                )
                await ensure_external_wait(run_id)
            await mutate_run(run_id, {"status": "waiting_external"})
            signoff_event = signoff_waits.setdefault(run_id, asyncio.Event())
            await signoff_event.wait()

        if await is_cancelled(run_id):
            return
        await finish_after_signoff(run_id)
    finally:
        current_task = asyncio.current_task()
        if active_tasks.get(run_id) is current_task:
            active_tasks.pop(run_id, None)


async def finish_after_signoff(run_id: str) -> None:
    if await is_cancelled(run_id):
        return
    await mutate_run(run_id, {"status": "running"})
    if not await step_is_completed(run_id, "draft_review_report"):
        existing_artifact = await get_artifact_by_type(run_id, "performance_review_draft")
        if existing_artifact:
            await step_completed(
                run_id,
                "draft_review_report",
                "Draft performance review generated.",
                {"report": existing_artifact["payload"]},
            )
        else:
            await step_started(run_id, "draft_review_report")
            await step_progress(
                run_id,
                "draft_review_report",
                18,
                "Building structure from company values and rating scale",
            )
            run_input = await get_run_input(run_id)
            evidence_bundle = await build_evidence_bundle(run_id)
            evaluation_output = await get_step_output(run_id, "evaluate_evidence_strength")
            evaluation = evaluation_output.get("evaluation", {})
            await step_progress(
                run_id,
                "draft_review_report",
                42,
                "Writing evidence-backed strengths",
            )
            report = await review_agents.draft_review_report(run_input, evidence_bundle, evaluation)
            await append_event(
                run_id,
                "agent.completed",
                {
                    "agent": "PerformanceReviewReportAgent",
                    "llm_used": report.llm_used,
                    "provider": review_agents.PROVIDER_LABEL if report.llm_used else "fallback",
                    "model": review_agents.DEFAULT_MODEL if report.llm_used else "fallback",
                },
                "draft_review_report",
            )
            await step_progress(
                run_id,
                "draft_review_report",
                72,
                "Preparing report UI schema",
                {"report": report.model_dump()},
            )
            await asyncio.sleep(0.45)
            report_payload = report.model_dump()
            content_markdown = report.draft_markdown
            await step_completed(
                run_id,
                "draft_review_report",
                "Draft performance review generated.",
                {"report": report_payload},
            )
            await create_artifact(
                run_id,
                "performance_review_draft",
                "Draft mid-year performance review",
                content_markdown,
                report_payload,
            )

    if not await step_is_completed(run_id, "finalize"):
        await step_started(run_id, "finalize")
        await asyncio.sleep(0.5)
        await step_completed(
            run_id,
            "finalize",
            "Final draft stored and ready for manager review.",
            {"report_ready": True},
        )
    await mutate_run(run_id, {"status": "completed", "finished_at": utc_now()}, "run.completed")


@app.on_event("startup")
async def resume_incomplete_workflows() -> None:
    async with state_lock:
        state = load_state()
        run_ids = [
            run_id
            for run_id, record in state["runs"].items()
            if record["run"].get("status") not in TERMINAL_RUN_STATUSES
        ]
    for run_id in run_ids:
        schedule_workflow(run_id)


@app.post("/v1/workflow-runs/performance-review")
async def create_performance_review_run(
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    run_id = str(uuid4())
    now = utc_now()
    prompt = (body or {}).get("prompt") or PROMPT
    run_record = {
        "run": {
            "id": run_id,
            "workflow_type": "performance_review",
            "status": "created",
            "user_id": None,
            "org_id": None,
            "chat_session_id": None,
            "input": {
                "prompt": prompt,
                "employee_name": "Maya Chen",
                "manager_name": "Priya Sharma",
                "period": "Jan-Jun 2026",
                "role": "Senior Payroll Specialist",
            },
            "result": None,
            "engine_run_id": f"local-fake-{run_id}",
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
        },
        "steps": {spec["key"]: build_step(run_id, spec) for spec in PLANNED_STEPS},
    }
    async with state_lock:
        state = load_state()
        state["runs"][run_id] = run_record
        state["events"][run_id] = []
        state["artifacts"][run_id] = []
        save_state(state)
    await append_event(run_id, "run.created", {"run_id": run_id})
    await append_event(run_id, "steps.planned", {"steps": list(run_record["steps"].values())})
    schedule_workflow(run_id)
    async with state_lock:
        return snapshot_from_state(load_state(), run_id)


@app.get("/v1/workflow-runs/latest")
async def get_latest_workflow_run() -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        candidates = [
            (run_id, record)
            for run_id, record in state["runs"].items()
            if record["run"].get("status") not in TERMINAL_RUN_STATUSES
        ]
        if not candidates:
            candidates = list(state["runs"].items())
        if not candidates:
            raise HTTPException(status_code=404, detail="No workflow runs found")
        run_id, _ = max(candidates, key=lambda item: item[1]["run"].get("updated_at") or "")
        return snapshot_from_state(state, run_id)


@app.get("/v1/workflow-runs/{run_id}")
async def get_workflow_run(run_id: str) -> dict[str, Any]:
    async with state_lock:
        return snapshot_from_state(load_state(), run_id)


@app.get("/v1/workflow-runs/{run_id}/events")
async def stream_workflow_events(
    run_id: str,
    request: Request,
    from_seq: int | None = Query(default=None),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    async with state_lock:
        state = load_state()
        if run_id not in state["runs"]:
            raise HTTPException(status_code=404, detail="Workflow run not found")
        start_seq = from_seq
        if start_seq is None and last_event_id:
            start_seq = int(last_event_id) + 1
        if start_seq is None:
            start_seq = 1
        backlog = [event for event in state["events"].get(run_id, []) if event["seq"] >= start_seq]

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    subscribers.setdefault(run_id, set()).add(queue)

    async def event_generator():
        try:
            for event in backlog:
                yield format_sse(event)
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    yield format_sse(event)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            subscribers.get(run_id, set()).discard(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def format_sse(event: dict[str, Any]) -> str:
    data = json.dumps(
        {
            "seq": event["seq"],
            "type": event["type"],
            "step_key": event["step_key"],
            "payload": event["payload"],
            "created_at": event["created_at"],
        }
    )
    return f"id: {event['seq']}\nevent: workflow\ndata: {data}\n\n"


@app.post("/v1/workflow-runs/{run_id}/signals/signoff")
async def signal_signoff(run_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        run = state["runs"].get(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Workflow run not found")
        step = run["steps"]["manager_signoff"]
        if step["status"] == "completed":
            return snapshot_from_state(state, run_id)
        if step["status"] != "waiting_external":
            raise HTTPException(status_code=409, detail="Workflow is not waiting for sign-off")
        for wait in state["external_waits"].get(run_id, []):
            if wait["step_key"] == "manager_signoff" and wait["status"] == "open":
                wait["status"] = "resolved"
                wait["resolved_at"] = utc_now()
        save_state(state)

    decision = (body or {}).get("decision", "approved")
    await mutate_step(
        run_id,
        "manager_signoff",
        {
            "status": "completed",
            "progress_pct": 100,
            "progress_label": "Approved",
            "summary": "Manager approved evidence summary.",
            "finished_at": utc_now(),
            "output": {"decision": decision},
        },
        "step.status",
    )
    signoff_waits.setdefault(run_id, asyncio.Event()).set()
    task = active_tasks.get(run_id)
    if not task or task.done():
        schedule_workflow(run_id)
    async with state_lock:
        return snapshot_from_state(load_state(), run_id)


@app.post("/v1/workflow-runs/{run_id}/cancel")
async def cancel_workflow_run(run_id: str) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        if run_id not in state["runs"]:
            raise HTTPException(status_code=404, detail="Workflow run not found")
    await mutate_run(run_id, {"status": "cancelled", "finished_at": utc_now()}, "run.cancelled")
    task = active_tasks.pop(run_id, None)
    if task and not task.done():
        task.cancel()
    for step_key in [spec["key"] for spec in PLANNED_STEPS]:
        async with state_lock:
            state = load_state()
            step = state["runs"][run_id]["steps"][step_key]
            should_cancel = step["status"] in {"pending", "blocked", "running", "waiting_external"}
        if should_cancel:
            await mutate_step(
                run_id,
                step_key,
                {"status": "cancelled", "progress_label": "Cancelled", "finished_at": utc_now()},
                "step.status",
            )
    signoff_waits.setdefault(run_id, asyncio.Event()).set()
    async with state_lock:
        return snapshot_from_state(load_state(), run_id)
