# POC Implementation Detail: Durable Workflow Chatbot

## 1. Goal

Build a POC chatbot app that looks and behaves like the uploaded reference: a chat surface where a long-running workflow is visible step by step, with realtime progress inside each step, blocked/pending states, external approval waits, and durable resume after the user closes and reopens the app.

Primary demo scenario: "Prepare Maya Chen's mid-year performance review" by collecting HR data, evaluating evidence, waiting for sign-off, and generating a final draft report.

Success criteria:

- User submits a chat request and immediately sees all planned workflow steps.
- Steps update in realtime as `pending`, `blocked`, `running`, `waiting_external`, `completed`, or `failed`.
- Step cards show live sub-progress such as fetched sources, document counts, progress bars, theme chips, and streamed agent text.
- The workflow can pause for external sign-off and resume from an API trigger.
- User can close the browser, reopen the app, and see the same run state without losing progress.
- Final step renders a report preview at the bottom of the timeline.

## 2. Recommended Stack

Use this stack for the POC:

- UI: React + TypeScript + Vite.
- Styling: Tailwind CSS + shadcn/Radix primitives + Lucide icons.
- Backend: FastAPI + Pydantic + SQLAlchemy/SQLModel.
- Database: PostgreSQL.
- Realtime: Server-Sent Events (SSE) backed by an append-only event log.
- Durable workflow: DBOS Transact Python.
- Agents: OpenAI Agents SDK for agent-based steps and report generation.
- Local dev: Docker Compose for Postgres, Python backend with uv, Vite frontend.

Why this stack:

- Vite is simpler than Next.js for a POC because the app is a realtime authenticated tool, not an SSR/content site.
- FastAPI matches the existing HeroAI backend style and works well with async SSE.
- PostgreSQL is already required by HeroAI and can store workflow state plus event history.
- DBOS is a good POC fit because it is Python-native, Postgres-backed, and supports durable workflows, step recovery, events, and message-based resume.
- Temporal is the better production option if the team needs multi-service workflows, mature operator UI, advanced versioning, and long-lived workflows at scale.

Important principle: OpenAI Agents SDK should execute individual intelligent steps. It should not be the durable workflow runtime.

## 3. Target App Structure

Create the POC outside the HeroAI repo:

```text
POC/
  README.md
  docker-compose.yml
  backend/
    pyproject.toml
    app/
      main.py
      api/
      db/
      workflow/
      agents/
      schemas/
  frontend/
    package.json
    index.html
    src/
      main.tsx
      App.tsx
      api/
      components/
      styles/
```

Suggested ports:

- Frontend: `http://localhost:5173`
- Backend: `http://localhost:8000`
- Postgres: `localhost:5437`

## 4. Backend Design

### 4.1 API Endpoints

Implement these endpoints:

```text
POST   /v1/workflow-runs/performance-review
GET    /v1/workflow-runs/{run_id}
GET    /v1/workflow-runs/{run_id}/events
POST   /v1/workflow-runs/{run_id}/signals/signoff
POST   /v1/workflow-runs/{run_id}/cancel
```

Endpoint behavior:

- `POST /performance-review`: creates a workflow run, creates all planned steps in DB, starts the DBOS workflow, returns the initial snapshot.
- `GET /{run_id}`: returns current run, steps, latest artifacts, and last event sequence.
- `GET /{run_id}/events`: SSE stream. Accept `Last-Event-ID` or query param `from_seq` so the UI can reconnect without missing events.
- `POST /signals/signoff`: marks approval as received and sends a DBOS message/signal to the waiting workflow.
- `POST /cancel`: requests cancellation and emits cancellation events.

### 4.2 Data Model

Use these tables.

`workflow_runs`:

```text
id UUID primary key
workflow_type text
status text
user_id text nullable
org_id text nullable
chat_session_id UUID nullable
input jsonb
result jsonb nullable
engine_run_id text nullable
created_at timestamptz
updated_at timestamptz
finished_at timestamptz nullable
```

`workflow_steps`:

```text
id UUID primary key
run_id UUID foreign key
key text
title text
description text nullable
status text
depends_on jsonb
progress_pct int
progress_label text nullable
summary text nullable
output jsonb nullable
error jsonb nullable
started_at timestamptz nullable
finished_at timestamptz nullable
created_at timestamptz
updated_at timestamptz
unique(run_id, key)
```

`workflow_events`:

```text
id UUID primary key
run_id UUID foreign key
seq bigint
step_key text nullable
type text
payload jsonb
created_at timestamptz
unique(run_id, seq)
```

`workflow_external_waits`:

```text
id UUID primary key
run_id UUID foreign key
step_key text
wait_type text
status text
external_ref text nullable
payload jsonb
created_at timestamptz
resolved_at timestamptz nullable
```

`workflow_artifacts`:

```text
id UUID primary key
run_id UUID foreign key
artifact_type text
title text
content_markdown text nullable
payload jsonb
created_at timestamptz
```

Status enum values:

```text
pending
blocked
running
waiting_external
completed
failed
cancelled
```

### 4.3 Event Contract

All state changes should write an append-only event and update the snapshot tables in the same transaction.

Event examples:

```json
{
  "type": "run.created",
  "payload": {
    "run_id": "..."
  }
}
```

```json
{
  "type": "step.progress",
  "step_key": "review_goals",
  "payload": {
    "progress_pct": 60,
    "progress_label": "2 of 3 goals reviewed"
  }
}
```

```json
{
  "type": "step.blocked",
  "step_key": "draft_report",
  "payload": {
    "blocked_by": ["evaluate_evidence"]
  }
}
```

```json
{
  "type": "step.waiting_external",
  "step_key": "manager_signoff",
  "payload": {
    "label": "Waiting for manager sign-off",
    "action": "signoff"
  }
}
```

```json
{
  "type": "artifact.created",
  "payload": {
    "artifact_type": "performance_review_draft",
    "title": "Draft mid-year performance review"
  }
}
```

SSE format:

```text
id: 42
event: workflow
data: {"seq":42,"type":"step.progress","step_key":"review_goals","payload":{"progress_pct":60}}
```

### 4.4 Workflow Definition

Create a DBOS workflow named `performance_review_workflow`.

Planned steps:

1. `assess_query`
2. `read_1on1_history`
3. `review_goal_progress`
4. `check_feedback_themes`
5. `pull_workspace_data`
6. `evaluate_evidence_strength`
7. `manager_signoff`
8. `draft_review_report`
9. `finalize`

Dependency graph:

```text
assess_query
  -> read_1on1_history
  -> review_goal_progress
  -> check_feedback_themes
  -> pull_workspace_data
  -> evaluate_evidence_strength
  -> manager_signoff
  -> draft_review_report
  -> finalize
```

For a richer demo, run these after `assess_query` in parallel:

```text
read_1on1_history
review_goal_progress
check_feedback_themes
pull_workspace_data
```

Then block `evaluate_evidence_strength` until all four finish.

Step implementation guidance:

- Each DBOS step must be idempotent.
- Each step emits `step.started`, multiple `step.progress`, and terminal `step.completed` or `step.failed`.
- For deterministic demo data, use local mocked datasets first.
- For agent steps, call OpenAI Agents SDK inside a DBOS step and forward agent stream events into workflow events.
- Store large outputs as artifacts, not only in event payloads.

### 4.5 OpenAI Agents SDK Usage

Create a `ReportAgent` for `draft_review_report`.

Inputs:

- Employee name.
- Review period.
- Evidence summaries from prior steps.
- Company values and rating scale.
- User instructions from the original chat request.

Output:

- Structured draft review.
- Evidence-backed bullet points.
- Development themes.
- Suggested rating.
- Citation/evidence references.

For POC, keep model output JSON-shaped:

```json
{
  "employee_name": "Maya Chen",
  "summary": "...",
  "strengths": [],
  "development_areas": [],
  "evidence": [],
  "draft_markdown": "..."
}
```

If using streamed agent output, translate it to these workflow events:

```text
agent.token
agent.tool.started
agent.tool.completed
step.progress
artifact.updated
```

## 5. UI Design

The UI should match the uploaded reference: a clean chat-first workflow timeline with a vertical progress rail, compact step titles, rich inline step content, and a report preview card near the bottom.

### 5.1 Page Layout

Desktop layout:

```text
┌──────────────────────────────────────────────────────────┐
│ App shell                                                 │
│                                                          │
│  ┌────────────────────────────────────────────────────┐  │
│  │ User prompt text                                   │  │
│  └────────────────────────────────────────────────────┘  │
│                                                          │
│  Workflow summary row                                   │
│  Worked for 42s · 8 sources · 14 documents read          │
│                                                          │
│  Vertical timeline                                      │
│  ○ Assessing query                                      │
│  │  Assistant explanation                              │
│  ○ Reading 1:1 meeting history                          │
│  │  Source card with duration badge                    │
│  ○ Reviewing goal progress                              │
│  │  Goal progress cards                                │
│  ○ Checking themes                                      │
│  │  Search/theme chips                                 │
│  ○ Pulling performance data                             │
│  │  Data source chips                                  │
│  ○ Evaluating evidence strength                         │
│  │  Streaming paragraph                                │
│  ○ Manager sign-off                                     │
│  │  Approval card when waiting                         │
│  ○ Draft review report                                  │
│     Report preview card                                │
│                                                          │
│  Fixed chat input                                       │
└──────────────────────────────────────────────────────────┘
```

Mobile layout:

- Same vertical timeline.
- Step content becomes one column.
- Input bar fixed at bottom.
- Report preview takes full width.

### 5.2 Visual Style

Use a restrained workplace product UI:

- Background: `#F7F7F8`
- Main text: `#19171C`
- Muted text: `#6F6A76`
- Border: `#E7E3EA`
- Card background: `#FFFFFF`
- Accent purple: `#7C3AED`
- Accent purple light: `#E9D5FF`
- Success: `#059669`
- Warning/waiting: `#B7791F`
- Error: `#DC2626`

Avoid a one-color purple page. Purple is only for progress, active nodes, and primary action.

Typography:

- Font: Inter or system sans-serif.
- App max width: `920px`.
- Prompt font: `22px` desktop, `18px` mobile.
- Step title: `15px`, weight `650`.
- Body: `14px`.
- Chips: `13px`.

### 5.3 Components

Implement these frontend components:

```text
AppShell
ChatPromptHeader
WorkflowRunView
WorkflowSummary
Timeline
TimelineStep
StepStatusIcon
StepBodyRenderer
ProgressBar
SourceCard
GoalProgressCard
ThemeChipList
DataSourceChipList
ApprovalCard
ReportPreviewCard
ChatInputBar
```

`TimelineStep` props:

```ts
type StepStatus =
  | "pending"
  | "blocked"
  | "running"
  | "waiting_external"
  | "completed"
  | "failed"
  | "cancelled";

type WorkflowStep = {
  key: string;
  title: string;
  description?: string;
  status: StepStatus;
  depends_on: string[];
  progress_pct: number;
  progress_label?: string;
  summary?: string;
  output?: Record<string, unknown>;
};
```

Status icon behavior:

- `pending`: hollow circle.
- `blocked`: hollow circle with muted border and small lock icon.
- `running`: purple ring with spinner.
- `waiting_external`: amber ring with pause/clock icon.
- `completed`: purple filled check.
- `failed`: red alert icon.

### 5.4 Step Content Renderers

Each step should render specialized content by `step.key`.

`assess_query`:

- Show one short assistant paragraph explaining the plan.

`read_1on1_history`:

- Show a source card:

```text
1:1 - Priya Sharma x Maya Chen
54 meetings · Jan-Jun 2026 · recurring topics: EOFY workload, delegation, career path
1s
```

`review_goal_progress`:

- Show three mini cards with progress bars:

```text
Cut pay run processing 6h -> 3h      80% complete
Lead STP Phase 2 remediation         100% complete
Mentor 2 junior payroll officers     60% complete
```

`check_feedback_themes`:

- Show chips:

```text
delegation
award interpretation
EOFY delivery
stakeholder comms
mentoring
accuracy under pressure
```

`pull_workspace_data`:

- Show data source chips:

```text
360 Reviews · 6 responses
Performance Review · H2 2025
9-Box Talent Grid
Feedback · 12 entries
Company Feed · 5 shoutouts
Learning · 3 courses
Company Values
Goals (OKRs) · 3 active
```

`evaluate_evidence_strength`:

- Show a streamed paragraph that grows as events arrive.

`manager_signoff`:

- If `waiting_external`, show approval card with buttons:
  - `Approve and continue`
  - `Request changes`
- Button calls `POST /v1/workflow-runs/{run_id}/signals/signoff`.

`draft_review_report`:

- Show a report preview card:

```text
DRAFT · MID-YEAR PERFORMANCE REVIEW
Maya Chen

Summary
...

Strengths
...

Development Areas
...

Evidence
...
```

### 5.5 Frontend State Management

Keep state simple for POC:

- Use TanStack Query or a small custom hook.
- On page load, call `GET /workflow-runs/{run_id}`.
- Open `EventSource` to `/events?from_seq={last_seq + 1}`.
- Apply incoming events to local state.
- If SSE disconnects, reconnect and pass the latest sequence.

Reducer rules:

- `run.created`: set run metadata.
- `steps.planned`: insert all steps.
- `step.status`: update status.
- `step.progress`: update progress fields.
- `step.output`: merge output into step.
- `artifact.created`: add artifact.
- `run.completed`: mark run completed.
- `run.failed`: mark run failed.

## 6. Demo Data

Use deterministic mock data for the first POC so the UI and workflow behavior are stable.

Mock employee:

```json
{
  "employee_name": "Maya Chen",
  "manager_name": "Priya Sharma",
  "period": "Jan-Jun 2026",
  "role": "Senior Payroll Specialist"
}
```

Mock data sources:

- 54 1:1 meetings.
- 3 goals.
- 6 360 review responses.
- 12 feedback entries.
- 5 recognition shoutouts.
- 3 learning activities.
- Company values.
- 9-box talent grid.

## 7. Local Development Commands

Backend:

```bash
cd POC/backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

Frontend:

```bash
cd POC/frontend
npm install
npm run dev
```

Database:

```bash
cd POC
docker compose up -d postgres
```

Environment variables:

```text
DATABASE_URL=postgresql+asyncpg://poc:poc@localhost:5437/poc
OPENAI_API_KEY=...
DBOS_DATABASE_URL=postgresql://poc:poc@localhost:5437/poc
```

## 8. Implementation Phases

Phase 1: UI-only mock

- Build the React layout and timeline components.
- Use static mock events to drive the UI.
- Verify desktop and mobile layouts.

Phase 2: Backend event log

- Add FastAPI endpoints.
- Add Postgres tables.
- Implement snapshot fetch and SSE stream.
- Use a fake async workflow that sleeps and emits progress.

Phase 3: Durable workflow

- Replace fake workflow runner with DBOS.
- Ensure completed steps are not re-run after worker restart.
- Add external sign-off wait/resume.

Phase 4: Agent step

- Add OpenAI Agents SDK `ReportAgent`.
- Stream agent progress into workflow events.
- Persist final report as an artifact.

Phase 5: Hardening

- Add retry/cancel.
- Add error UI.
- Add tests for reducer, API snapshots, event ordering, reconnect, and sign-off resume.

## 9. Test Plan

Backend tests:

- Creating a run creates all planned steps.
- Event sequence is monotonic per run.
- Snapshot returns latest step states and artifacts.
- SSE can replay from `from_seq`.
- Sign-off endpoint resumes a waiting workflow.
- Failed step emits `step.failed` and marks run failed.

Frontend tests:

- Timeline renders all initial steps.
- Reducer updates progress without duplicating steps.
- Blocked steps become running when dependencies complete.
- Waiting step shows approval card.
- Report artifact renders final preview.
- Reconnect resumes from latest sequence.

Manual acceptance scenarios:

- Start workflow and watch all steps update.
- Refresh browser mid-run and confirm state resumes.
- Close browser during `manager_signoff`, trigger sign-off, reopen and confirm workflow continued.
- Simulate backend restart after completed steps and confirm workflow does not restart from the beginning.

## 10. Production Notes

Keep DBOS for the POC unless there is a strong reason to introduce Temporal now.

Move to Temporal when:

- Workflows run for days or weeks.
- Multiple services must participate.
- Operators need a mature workflow UI.
- Workflow versioning and replay compatibility become important.
- Signals, queries, updates, retries, cancellation, and timers become product-critical.

Avoid building durability only with Celery/Kafka for this use case. It is fine for background jobs, but the app needs first-class workflow state, external waits, resume, ordered events, and reliable recovery.

