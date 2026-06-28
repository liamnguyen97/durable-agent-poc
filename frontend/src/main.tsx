import React, { FormEvent, useCallback, useEffect, useMemo, useReducer, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  AlertCircle,
  ArrowUp,
  Check,
  Clock3,
  FileText,
  Link2,
  Loader2,
  Lock,
  MessageSquare,
  Pause,
  Play,
  RefreshCw,
  Search,
  Send,
  Square,
  X,
} from "lucide-react";
import {
  approveSignoff,
  cancelRun,
  createPerformanceReviewRun,
  getLatestWorkflowRun,
  getWorkflowRun,
  WorkflowArtifact,
  WorkflowEvent,
  workflowEventsUrl,
  WorkflowRun,
  WorkflowSnapshot,
  WorkflowStep,
} from "./api/workflows";
import "./styles.css";

const DEFAULT_PROMPT =
  "I'm preparing Maya Chen's mid-year performance review. Pull together her goals, 1:1 notes, 360 feedback, recognition and learning activity, and draft a balanced review with evidence for each point.";

type ViewState = {
  run?: WorkflowRun;
  steps: WorkflowStep[];
  artifacts: WorkflowArtifact[];
  lastSeq: number;
};

type Action =
  | { type: "hydrate"; snapshot: WorkflowSnapshot }
  | { type: "event"; event: WorkflowEvent }
  | { type: "reset" };

const initialState: ViewState = {
  steps: [],
  artifacts: [],
  lastSeq: 0,
};

const TERMINAL_RUN_STATUSES = new Set(["completed", "failed", "cancelled"]);
const ACTIVE_STEP_STATUSES = new Set(["running", "waiting_external"]);

function isTerminalRun(run: WorkflowRun) {
  return TERMINAL_RUN_STATUSES.has(run.status);
}

function reducer(state: ViewState, action: Action): ViewState {
  if (action.type === "reset") return initialState;
  if (action.type === "hydrate") {
    return {
      run: action.snapshot.run,
      steps: sortSteps(action.snapshot.steps),
      artifacts: action.snapshot.artifacts,
      lastSeq: action.snapshot.last_seq,
    };
  }

  const { event } = action;
  const lastSeq = Math.max(state.lastSeq, event.seq);

  if (event.type === "steps.planned" && Array.isArray(event.payload.steps)) {
    return { ...state, steps: sortSteps(event.payload.steps as WorkflowStep[]), lastSeq };
  }

  if (event.type.startsWith("run.") && state.run) {
    return {
      ...state,
      run: { ...state.run, ...event.payload, updated_at: event.created_at },
      lastSeq,
    };
  }

  if (event.type.startsWith("step.") && event.step_key) {
    const steps = state.steps.map((step) => {
      if (step.key !== event.step_key) return step;
      const output =
        event.payload.output && typeof event.payload.output === "object"
          ? { ...(step.output ?? {}), ...(event.payload.output as Record<string, unknown>) }
          : step.output;
      return { ...step, ...event.payload, output, updated_at: event.created_at } as WorkflowStep;
    });
    return { ...state, steps: sortSteps(steps), lastSeq };
  }

  if (event.type === "artifact.created" && event.payload.artifact) {
    const artifact = event.payload.artifact as WorkflowArtifact;
    if (state.artifacts.some((item) => item.id === artifact.id)) return { ...state, lastSeq };
    return { ...state, artifacts: [...state.artifacts, artifact], lastSeq };
  }

  return { ...state, lastSeq };
}

const STEP_ORDER = [
  "assess_query",
  "read_1on1_history",
  "review_goal_progress",
  "check_feedback_themes",
  "pull_workspace_data",
  "evaluate_evidence_strength",
  "manager_signoff",
  "draft_review_report",
  "finalize",
];

function sortSteps(steps: WorkflowStep[]) {
  return [...steps].sort((a, b) => STEP_ORDER.indexOf(a.key) - STEP_ORDER.indexOf(b.key));
}

function App() {
  const [state, dispatch] = useReducer(reducer, initialState);
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT);
  const [loading, setLoading] = useState(false);
  const [bootstrapping, setBootstrapping] = useState(true);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [connection, setConnection] = useState<"idle" | "connecting" | "live" | "closed">("idle");

  const hydrateSnapshot = useCallback((snapshot: WorkflowSnapshot) => {
    localStorage.setItem("poc.currentRunId", snapshot.run.id);
    dispatch({ type: "hydrate", snapshot });
    setPrompt(snapshot.run.input.prompt);
    setRestoreError(null);
    setError(null);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const loadSnapshot = async () => {
      const savedRunId = localStorage.getItem("poc.currentRunId");
      setLoading(true);
      try {
        let snapshot: WorkflowSnapshot | null = null;
        if (savedRunId) {
          try {
            snapshot = await getWorkflowRun(savedRunId);
          } catch {
            snapshot = null;
          }
        }
        if (!snapshot) {
          snapshot = await getLatestWorkflowRun();
        }
        if (!snapshot || cancelled) return;
        hydrateSnapshot(snapshot);
      } catch (err) {
        setRestoreError(err instanceof Error ? err.message : "Unable to restore workflow");
      } finally {
        if (!cancelled) {
          setLoading(false);
          setBootstrapping(false);
        }
      }
    };
    loadSnapshot();
    return () => {
      cancelled = true;
    };
  }, [hydrateSnapshot]);

  useEffect(() => {
    if (!state.run?.id) return;
    setConnection("connecting");
    const source = new EventSource(workflowEventsUrl(state.run.id, state.lastSeq + 1));
    source.addEventListener("workflow", (message) => {
      const event = JSON.parse((message as MessageEvent).data) as WorkflowEvent;
      dispatch({ type: "event", event });
      setConnection("live");
    });
    source.onopen = () => setConnection("live");
    source.onerror = () => setConnection("closed");
    return () => source.close();
  }, [state.run?.id]);

  const submitPrompt = async (event: FormEvent) => {
    event.preventDefault();
    if (!prompt.trim() || loading) return;
    setError(null);
    setLoading(true);
    try {
      const latest = await getLatestWorkflowRun();
      if (latest && !isTerminalRun(latest.run)) {
        hydrateSnapshot(latest);
        return;
      }
      const snapshot = await createPerformanceReviewRun(prompt.trim());
      hydrateSnapshot(snapshot);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to restore or start workflow");
    } finally {
      setLoading(false);
    }
  };

  const resetRun = () => {
    localStorage.removeItem("poc.currentRunId");
    dispatch({ type: "reset" });
    setConnection("idle");
    setPrompt(DEFAULT_PROMPT);
  };

  const cancelCurrentRun = async () => {
    if (!state.run?.id) return;
    const snapshot = await cancelRun(state.run.id);
    dispatch({ type: "hydrate", snapshot });
  };

  return (
    <AppShell>
      <main className="workspace">
        {(bootstrapping || restoreError) && !state.run ? (
          <RestoreWorkflow error={restoreError} loading={loading} onRetry={() => window.location.reload()} />
        ) : state.run ? (
          <WorkflowRunView
            state={state}
            connection={connection}
            onReset={resetRun}
            onCancel={cancelCurrentRun}
            onHydrate={(snapshot) => dispatch({ type: "hydrate", snapshot })}
          />
        ) : (
          <EmptyWorkflow prompt={prompt} loading={loading} error={error} onPromptChange={setPrompt} onSubmit={submitPrompt} />
        )}
      </main>
      {state.run && (
        <ChatInputBar
          prompt={prompt}
          disabled={loading}
          onPromptChange={setPrompt}
          onSubmit={submitPrompt}
        />
      )}
    </AppShell>
  );
}

function RestoreWorkflow({
  error,
  loading,
  onRetry,
}: {
  error: string | null;
  loading: boolean;
  onRetry: () => void;
}) {
  return (
    <section className="restore-panel">
      {loading ? <Loader2 className="spin" size={22} /> : <RefreshCw size={22} />}
      <span>{error ? "Could not restore workflow" : "Restoring workflow..."}</span>
      {error && <p>{error}</p>}
      {error && (
        <button type="button" onClick={onRetry}>
          <RefreshCw size={16} />
          Retry
        </button>
      )}
    </section>
  );
}

function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="app-shell">
      <div className="topbar">
        <div className="brand">
          <MessageSquare size={18} />
          <span>Workflow Chat</span>
        </div>
      </div>
      {children}
    </div>
  );
}

function EmptyWorkflow({
  prompt,
  loading,
  error,
  onPromptChange,
  onSubmit,
}: {
  prompt: string;
  loading: boolean;
  error: string | null;
  onPromptChange: (value: string) => void;
  onSubmit: (event: FormEvent) => void;
}) {
  return (
    <section className="starter">
      <div className="starter-panel">
        <div className="starter-heading">
          <span className="eyebrow">Performance workflow POC</span>
          <h1>Prepare Maya Chen's mid-year performance review</h1>
        </div>
        <form className="starter-form" onSubmit={onSubmit}>
          <textarea value={prompt} onChange={(event) => onPromptChange(event.target.value)} />
          <button type="submit" disabled={loading}>
            {loading ? <Loader2 className="spin" size={18} /> : <Play size={18} />}
            Start workflow
          </button>
        </form>
        {error && <p className="error-text">{error}</p>}
      </div>
    </section>
  );
}

function WorkflowRunView({
  state,
  connection,
  onReset,
  onCancel,
  onHydrate,
}: {
  state: ViewState;
  connection: "idle" | "connecting" | "live" | "closed";
  onReset: () => void;
  onCancel: () => void;
  onHydrate: (snapshot: WorkflowSnapshot) => void;
}) {
  const run = state.run;
  if (!run) return null;
  return (
    <>
      <ChatPromptHeader prompt={run.input.prompt} />
      <WorkflowSummary run={run} steps={state.steps} connection={connection} onReset={onReset} onCancel={onCancel} />
      <Timeline steps={state.steps} artifacts={state.artifacts} runId={run.id} onHydrate={onHydrate} />
    </>
  );
}

function ChatPromptHeader({ prompt }: { prompt: string }) {
  return (
    <section className="prompt-header">
      <p>{prompt}</p>
    </section>
  );
}

function WorkflowSummary({
  run,
  steps,
  connection,
  onReset,
  onCancel,
}: {
  run: WorkflowRun;
  steps: WorkflowStep[];
  connection: "idle" | "connecting" | "live" | "closed";
  onReset: () => void;
  onCancel: () => void;
}) {
  const completed = steps.filter((step) => step.status === "completed").length;
  const running = steps.find((step) => ACTIVE_STEP_STATUSES.has(step.status));
  const createdAt = useMemo(() => new Date(run.created_at).getTime(), [run.created_at]);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    if (run.status === "completed" || run.status === "cancelled") return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [run.status]);

  const seconds = Math.max(1, Math.round((now - createdAt) / 1000));
  return (
    <section className="summary-row">
      <div className="summary-primary">
        <button className="summary-caret" aria-label="Workflow details">
          <ArrowUp size={13} />
        </button>
        <span>Worked for {seconds}s</span>
        <span>8 sources</span>
        <span>14 documents read</span>
        <span>{completed}/{steps.length} steps complete</span>
      </div>
      <div className="summary-actions">
        <span className={`connection-pill ${connection}`}>{isTerminalRun(run) ? run.status : connection}</span>
        {running && <span className="active-step">{running.progress_label ?? running.title}</span>}
        {run.status !== "completed" && run.status !== "cancelled" && (
          <button className="icon-button" onClick={onCancel} aria-label="Cancel workflow" title="Cancel workflow">
            <Square size={15} />
          </button>
        )}
        <button className="icon-button" onClick={onReset} aria-label="New run" title="New run">
          <RefreshCw size={15} />
        </button>
      </div>
    </section>
  );
}

function Timeline({
  steps,
  artifacts,
  runId,
  onHydrate,
}: {
  steps: WorkflowStep[];
  artifacts: WorkflowArtifact[];
  runId: string;
  onHydrate: (snapshot: WorkflowSnapshot) => void;
}) {
  return (
    <section className="timeline">
      {steps.map((step, index) => (
        <TimelineStep
          key={step.key}
          step={step}
          isLast={index === steps.length - 1}
          artifacts={artifacts}
          runId={runId}
          onHydrate={onHydrate}
        />
      ))}
    </section>
  );
}

function TimelineStep({
  step,
  isLast,
  artifacts,
  runId,
  onHydrate,
}: {
  step: WorkflowStep;
  isLast: boolean;
  artifacts: WorkflowArtifact[];
  runId: string;
  onHydrate: (snapshot: WorkflowSnapshot) => void;
}) {
  const hasBody = step.status !== "pending" && step.status !== "blocked";
  const showProgress =
    hasBody && step.status !== "completed" && step.status !== "waiting_external" && step.status !== "cancelled";
  return (
    <article className={`timeline-step ${step.status}`}>
      <div className="rail">
        <StepStatusIcon status={step.status} />
        {!isLast && <div className="rail-line" />}
      </div>
      <div className="step-content">
        <header className="step-header">
          <h2>{step.title}</h2>
          {step.progress_label && <span>{step.progress_label}</span>}
        </header>
        {showProgress && <ProgressBar value={step.progress_pct} />}
        <StepBodyRenderer step={step} artifacts={artifacts} runId={runId} onHydrate={onHydrate} />
      </div>
    </article>
  );
}

function StepStatusIcon({ status }: { status: WorkflowStep["status"] }) {
  if (status === "completed") {
    return (
      <span className="status-icon completed">
        <Check size={13} />
      </span>
    );
  }
  if (status === "running") {
    return (
      <span className="status-icon running">
        <Loader2 className="spin" size={13} />
      </span>
    );
  }
  if (status === "waiting_external") {
    return (
      <span className="status-icon waiting">
        <Clock3 size={13} />
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="status-icon failed">
        <AlertCircle size={13} />
      </span>
    );
  }
  if (status === "blocked") {
    return (
      <span className="status-icon blocked">
        <Lock size={11} />
      </span>
    );
  }
  if (status === "cancelled") {
    return (
      <span className="status-icon failed">
        <X size={13} />
      </span>
    );
  }
  return <span className="status-icon pending" />;
}

function StepBodyRenderer({
  step,
  artifacts,
  runId,
  onHydrate,
}: {
  step: WorkflowStep;
  artifacts: WorkflowArtifact[];
  runId: string;
  onHydrate: (snapshot: WorkflowSnapshot) => void;
}) {
  const output = step.output ?? {};
  if (step.key === "assess_query") {
    return <p className="assistant-copy">{String(output.plan ?? step.summary ?? "")}</p>;
  }
  if (step.key === "read_1on1_history" && output.source) {
    return <SourceCard source={output.source as SourceOutput} />;
  }
  if (step.key === "review_goal_progress" && Array.isArray(output.goals)) {
    return <GoalProgressGrid goals={output.goals as GoalOutput[]} />;
  }
  if (step.key === "check_feedback_themes" && Array.isArray(output.themes)) {
    return <ThemeChipList themes={output.themes as string[]} />;
  }
  if (step.key === "pull_workspace_data" && Array.isArray(output.sources)) {
    return <DataSourceChipList sources={output.sources as DataSourceOutput[]} />;
  }
  if (step.key === "evaluate_evidence_strength") {
    return <p className="assistant-copy streaming">{String(output.streamed_text ?? step.summary ?? "")}</p>;
  }
  if (step.key === "manager_signoff") {
    return <ApprovalCard step={step} runId={runId} onHydrate={onHydrate} />;
  }
  if (step.key === "draft_review_report") {
    const artifact = artifacts.find((item) => item.artifact_type === "performance_review_draft");
    const report = (artifact?.payload ?? output.report) as ReportOutput | undefined;
    if (report) return <ReportPreviewCard report={report} />;
    return step.status === "running" ? <p className="assistant-copy">Drafting report with citations...</p> : null;
  }
  if (step.key === "finalize" && step.status === "completed") {
    return <p className="assistant-copy">{step.summary}</p>;
  }
  return step.status === "blocked" ? <p className="blocked-copy">Waiting on {step.depends_on.length} dependency steps.</p> : null;
}

type SourceOutput = {
  title: string;
  meta: string;
  duration: string;
};

function SourceCard({ source }: { source: SourceOutput }) {
  return (
    <div className="source-card">
      <div className="source-icon">
        <FileText size={18} />
      </div>
      <div>
        <strong>{source.title}</strong>
        <p>{source.meta}</p>
      </div>
      <span>{source.duration}</span>
    </div>
  );
}

type GoalOutput = {
  title: string;
  pct: number;
};

function GoalProgressGrid({ goals }: { goals: GoalOutput[] }) {
  return (
    <div className="goal-grid">
      {goals.map((goal) => (
        <div className="goal-card" key={goal.title}>
          <strong>{goal.title}</strong>
          <ProgressBar value={goal.pct} compact />
          <p>{goal.pct}% complete</p>
        </div>
      ))}
    </div>
  );
}

function ThemeChipList({ themes }: { themes: string[] }) {
  return (
    <div className="chip-list">
      {themes.map((theme) => (
        <span className="theme-chip" key={theme}>
          <Search size={13} />
          {theme}
        </span>
      ))}
    </div>
  );
}

type DataSourceOutput = {
  label: string;
  meta: string;
  tone: "purple" | "green" | "gold" | "blue";
};

function DataSourceChipList({ sources }: { sources: DataSourceOutput[] }) {
  return (
    <div className="chip-list source-chips">
      {sources.map((source) => (
        <span className={`source-chip ${source.tone}`} key={`${source.label}-${source.meta}`}>
          <i />
          <strong>{source.label}</strong>
          {source.meta && <em>{source.meta}</em>}
        </span>
      ))}
    </div>
  );
}

function ApprovalCard({
  step,
  runId,
  onHydrate,
}: {
  step: WorkflowStep;
  runId: string;
  onHydrate: (snapshot: WorkflowSnapshot) => void;
}) {
  const [submitting, setSubmitting] = useState(false);
  const approve = useCallback(async () => {
    setSubmitting(true);
    try {
      const snapshot = await approveSignoff(runId);
      onHydrate(snapshot);
    } finally {
      setSubmitting(false);
    }
  }, [runId, onHydrate]);

  if (step.status === "completed") {
    return <p className="assistant-copy">Approved. Continuing to report drafting.</p>;
  }

  return (
    <div className="approval-card">
      <div className="approval-icon">
        <Pause size={18} />
      </div>
      <div className="approval-body">
        <strong>Manager sign-off required</strong>
        <p>Review the evidence summary before generating the draft performance review.</p>
      </div>
      <div className="approval-actions">
        <button onClick={approve} disabled={submitting}>
          {submitting ? <Loader2 className="spin" size={16} /> : <Check size={16} />}
          Approve and continue
        </button>
        <button className="secondary" disabled={submitting}>
          <MessageSquare size={16} />
          Request changes
        </button>
      </div>
    </div>
  );
}

type ReportOutput = {
  employee_name: string;
  subtitle: string;
  summary: string;
  strengths: string[];
  development_areas: string[];
  evidence: string[];
  rating: string;
};

function ReportPreviewCard({ report }: { report: ReportOutput }) {
  return (
    <section className="report-card">
      <div className="report-topline" />
      <span className="report-label">Draft · Mid-year performance review</span>
      <h3>{report.employee_name}</h3>
      <p className="report-subtitle">{report.subtitle}</p>
      <div className="report-section">
        <h4>Summary</h4>
        <p>{report.summary}</p>
      </div>
      <div className="report-columns">
        <div className="report-section">
          <h4>Strengths</h4>
          <ul>
            {report.strengths.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
        <div className="report-section">
          <h4>Development Areas</h4>
          <ul>
            {report.development_areas.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      </div>
      <div className="evidence-row">
        {report.evidence.map((item) => (
          <span key={item}>
            <Link2 size={13} />
            {item}
          </span>
        ))}
      </div>
      <div className="rating-pill">{report.rating}</div>
    </section>
  );
}

function ProgressBar({ value, compact = false }: { value: number; compact?: boolean }) {
  return (
    <div className={`progress-track ${compact ? "compact" : ""}`} aria-label={`${value}% complete`}>
      <div style={{ width: `${Math.max(0, Math.min(value, 100))}%` }} />
    </div>
  );
}

function ChatInputBar({
  prompt,
  disabled,
  onPromptChange,
  onSubmit,
}: {
  prompt: string;
  disabled: boolean;
  onPromptChange: (value: string) => void;
  onSubmit: (event: FormEvent) => void;
}) {
  return (
    <form className="chat-input" onSubmit={onSubmit}>
      <button type="button" className="files-button">
        <FileText size={16} />
        Files
      </button>
      <textarea value={prompt} onChange={(event) => onPromptChange(event.target.value)} rows={1} />
      <button type="submit" className="send-button" disabled={disabled || !prompt.trim()} aria-label="Start new workflow">
        {disabled ? <Loader2 className="spin" size={18} /> : <Send size={18} />}
      </button>
    </form>
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
