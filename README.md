# Durable Workflow Chatbot POC

POC for a chat-first long-running workflow UI. It shows planned workflow steps immediately, streams progress through SSE, pauses for manager sign-off, resumes after approval, and keeps run state after browser refresh.

This implements Phase 1 and Phase 2 from `implement-detail.md`:

- React + TypeScript + Vite frontend.
- FastAPI backend with Pydantic-style JSON responses.
- Server-Sent Events backed by an append-only event log.
- Deterministic mocked workflow data for Maya Chen's mid-year review.
- File-backed persistence in `backend/.poc_state/workflows.json` for local durability.
- OpenAI Agents SDK adapters for LLM-shaped steps, with deterministic fallback when no API key is configured.
- Local resume on backend restart: unfinished runs are loaded from `workflows.json` and scheduled again.

DBOS and PostgreSQL are intentionally left as the next integration layer. The POC keeps the event contract and endpoint shape compatible with that migration.

## Run Locally

Backend:

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

To use LiteLLM-backed agent output, edit `backend/.env`:

```env
LITELLM_API_KEY=...
LITELLM_BASE_URL=https://litellm.staging.ehrocks.com
LITELLM_MODEL=gemini-2.5-flash
LITELLM_TIMEOUT_SECONDS=20
```

Then restart the backend. If `LITELLM_API_KEY` is empty, the backend can optionally fall back to direct OpenAI via `OPENAI_API_KEY`; if both are empty, it uses deterministic fallback output.

The agent-backed steps are:

- `assess_query`: parses the user prompt into workflow parameters such as employee, period, role, scope, and requested outputs.
- `evaluate_evidence_strength`: evaluates the mock evidence bundle produced by the data collection steps.
- `draft_review_report`: drafts the report and returns a `report_ui` object that can later be mapped to OpenUI-style report components.

Frontend:

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`.

## API

```text
POST   /v1/workflow-runs/performance-review
GET    /v1/workflow-runs/{run_id}
GET    /v1/workflow-runs/{run_id}/events?from_seq=1
POST   /v1/workflow-runs/{run_id}/signals/signoff
POST   /v1/workflow-runs/{run_id}/cancel
```

The SSE stream emits events in this format:

```text
id: 42
event: workflow
data: {"seq":42,"type":"step.progress","step_key":"review_goal_progress","payload":{"progress_pct":80}}
```

## Demo Flow

1. Submit the default chat prompt.
2. Watch planned steps move through `blocked`, `running`, `completed`, and `waiting_external`.
3. When `Manager sign-off` pauses, click `Approve and continue`.
4. The workflow resumes, streams draft generation progress, and renders the report preview.
5. Refresh the browser at any point; the frontend reloads the current run from the backend snapshot and reconnects from the latest event sequence.

## Local Resume Behavior

This POC still uses `backend/.poc_state/workflows.json`, not PostgreSQL.

On backend startup, the app scans saved workflow runs and resumes any run whose status is not `completed`, `failed`, or `cancelled`. Each workflow step is idempotent at the POC level:

- Completed steps are skipped.
- Collection steps reuse their saved step output.
- Agent-backed steps check saved step output before calling the agent again.
- `draft_review_report` checks for an existing `performance_review_draft` artifact before calling the report agent.
- `manager_signoff` can remain paused across browser close or backend restart.

This is intentionally a local stand-in for the production DBOS behavior described in `implement-detail.md`.

## Production Migration Notes

Replace the file-backed store with PostgreSQL tables from `implement-detail.md`, then move `run_performance_review` into a DBOS workflow. Keep OpenAI Agents SDK calls inside idempotent workflow steps, and continue emitting the same append-only workflow events so the frontend contract does not change.
