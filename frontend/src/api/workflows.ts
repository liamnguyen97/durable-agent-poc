export type StepStatus =
  | "pending"
  | "blocked"
  | "running"
  | "waiting_external"
  | "completed"
  | "failed"
  | "cancelled";

export type WorkflowStep = {
  id: string;
  run_id: string;
  key: string;
  title: string;
  description?: string;
  status: StepStatus;
  depends_on: string[];
  progress_pct: number;
  progress_label?: string | null;
  summary?: string | null;
  output?: Record<string, unknown>;
  error?: Record<string, unknown> | null;
  started_at?: string | null;
  finished_at?: string | null;
  created_at: string;
  updated_at: string;
};

export type WorkflowArtifact = {
  id: string;
  run_id: string;
  artifact_type: string;
  title: string;
  content_markdown?: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};

export type WorkflowRun = {
  id: string;
  workflow_type: string;
  status: StepStatus | "created";
  input: {
    prompt: string;
    employee_name: string;
    manager_name: string;
    period: string;
    role: string;
  };
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
};

export type WorkflowSnapshot = {
  run: WorkflowRun;
  steps: WorkflowStep[];
  artifacts: WorkflowArtifact[];
  last_seq: number;
};

export type WorkflowEvent = {
  seq: number;
  type: string;
  step_key?: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

async function parseResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const message = await response.text();
    throw new Error(message || `Request failed with ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export async function createPerformanceReviewRun(prompt: string): Promise<WorkflowSnapshot> {
  const response = await fetch(`${API_BASE}/v1/workflow-runs/performance-review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt }),
  });
  return parseResponse<WorkflowSnapshot>(response);
}

export async function getWorkflowRun(runId: string): Promise<WorkflowSnapshot> {
  const response = await fetch(`${API_BASE}/v1/workflow-runs/${runId}`);
  return parseResponse<WorkflowSnapshot>(response);
}

export async function getLatestWorkflowRun(): Promise<WorkflowSnapshot | null> {
  const response = await fetch(`${API_BASE}/v1/workflow-runs/latest`);
  if (response.status === 404) return null;
  return parseResponse<WorkflowSnapshot>(response);
}

export function workflowEventsUrl(runId: string, fromSeq: number): string {
  const url = new URL(`${API_BASE}/v1/workflow-runs/${runId}/events`);
  url.searchParams.set("from_seq", String(fromSeq));
  return url.toString();
}

export async function approveSignoff(runId: string): Promise<WorkflowSnapshot> {
  const response = await fetch(`${API_BASE}/v1/workflow-runs/${runId}/signals/signoff`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision: "approved" }),
  });
  return parseResponse<WorkflowSnapshot>(response);
}

export async function cancelRun(runId: string): Promise<WorkflowSnapshot> {
  const response = await fetch(`${API_BASE}/v1/workflow-runs/${runId}/cancel`, {
    method: "POST",
  });
  return parseResponse<WorkflowSnapshot>(response);
}
