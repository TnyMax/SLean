import { EVENT_TYPES } from "./types";
import { llmConfig } from "./settings";
import type {
  JobResponse,
  LeanStatement,
  PagesResponse,
  ProgressEvent,
  StepsResponse,
  VerificationProgress,
  VerificationReport,
} from "./types";

const API_BASE = "/api/v1";

export async function fetchDefaultPreamble(): Promise<string> {
  const res = await fetch(`${API_BASE}/preamble/default`);
  if (!res.ok) throw new Error("Failed to fetch default preamble");
  return res.text();
}

export async function listJobs(): Promise<JobResponse[]> {
  const res = await fetch(`${API_BASE}/jobs`);
  if (!res.ok) throw new Error("Failed to fetch jobs");
  return res.json();
}

/** Start a job from photos/scans OR a typed solution, plus the official problem. */
export async function createJob(
  input: { problemStatement: string; files?: File[]; typedSolution?: string },
  config: {
    model?: string;
    api_key?: string;
    max_retries?: number;
    dpi?: number;
    preamble?: string;
  },
): Promise<JobResponse> {
  const form = new FormData();
  form.append("problem_statement", input.problemStatement);
  for (const file of input.files ?? []) {
    form.append("files", file);
  }
  if (input.typedSolution) {
    form.append("typed_solution", input.typedSolution);
  }
  form.append("config", JSON.stringify(config));

  const res = await fetch(`${API_BASE}/jobs`, { method: "POST", body: form });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Failed to create job");
  }
  return res.json();
}

export async function getJob(jobId: string): Promise<JobResponse> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}`);
  if (!res.ok) throw new Error("Failed to fetch job");
  return res.json();
}

export async function fetchTexSource(jobId: string): Promise<string> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/download/output.tex`);
  if (!res.ok) throw new Error("Failed to fetch .tex source");
  return res.text();
}

export async function getJobPages(jobId: string): Promise<PagesResponse> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/pages`);
  if (!res.ok) throw new Error("Failed to fetch page info");
  return res.json();
}

export function subscribeToJob(
  jobId: string,
  onEvent: (event: ProgressEvent) => void,
  onDone?: () => void,
  onError?: (err: Error) => void,
): () => void {
  const source = new EventSource(`${API_BASE}/jobs/${jobId}/events`);

  const handler = (e: MessageEvent) => {
    const data: ProgressEvent = JSON.parse(e.data);
    onEvent(data);
    if (
      data.event_type === "job_completed" ||
      data.event_type === "job_failed" ||
      data.event_type === "awaiting_confirmation"
    ) {
      source.close();
      onDone?.();
    }
  };

  for (const type of EVENT_TYPES) {
    source.addEventListener(type, handler);
  }

  source.onerror = () => {
    source.close();
    onError?.(new Error("SSE connection lost"));
  };

  return () => source.close();
}

export function downloadUrl(
  jobId: string,
  filename: string,
  forceDownload = false,
): string {
  const base = `${API_BASE}/jobs/${jobId}/download/${filename}`;
  return forceDownload ? `${base}?download=true` : base;
}

export async function getPageLatex(
  jobId: string,
  pageNumber: number,
): Promise<{ job_id: string; page_number: number; latex: string }> {
  const res = await fetch(
    `${API_BASE}/jobs/${jobId}/pages/${pageNumber}/latex`,
  );
  if (!res.ok) throw new Error("Failed to fetch page LaTeX");
  return res.json();
}

export function pageImageUrl(jobId: string, pageNumber: number): string {
  return `${API_BASE}/jobs/${jobId}/pages/${pageNumber}/image`;
}

export async function getSteps(jobId: string): Promise<StepsResponse> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/steps`);
  if (!res.ok) throw new Error("Failed to fetch steps");
  return res.json();
}

/** The confirmation gate: send the steps exactly as the student approved them. */
export async function confirmSteps(
  jobId: string,
  steps: { page: number; latex: string }[],
): Promise<StepsResponse> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ steps }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Failed to confirm steps");
  }
  return res.json();
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Request failed (${res.status})`);
  }
  return res.json();
}

/** Start translating the locked problem into a Lean theorem. */
export function startFormalization(jobId: string): Promise<JobResponse> {
  return postJson(`/jobs/${jobId}/statement/formalize`, llmConfig());
}

export async function getStatement(jobId: string): Promise<LeanStatement> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/statement`);
  if (!res.ok) throw new Error("Failed to fetch the Lean statement");
  return res.json();
}

/** The second gate: lock the (possibly edited) Lean statement and start verification. */
export function confirmStatement(
  jobId: string,
  binders: string,
  goal: string,
): Promise<LeanStatement> {
  return postJson(`/jobs/${jobId}/statement/confirm`, {
    binders,
    goal,
    config: llmConfig(),
  });
}

export async function getReport(jobId: string): Promise<VerificationReport> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/report`);
  if (!res.ok) throw new Error("Failed to fetch the verification report");
  return res.json();
}

/** Each step's live stage while Lean is verifying. */
export async function getProgress(
  jobId: string,
): Promise<VerificationProgress> {
  const res = await fetch(`${API_BASE}/jobs/${jobId}/verification/progress`);
  if (!res.ok) throw new Error("Failed to fetch verification progress");
  return res.json();
}

export function reverifyAll(jobId: string): Promise<JobResponse> {
  return postJson(`/jobs/${jobId}/reverify-all`, llmConfig());
}

/** Replace one step and verify it and every later step again. */
export function reverifyFrom(
  jobId: string,
  fromStep: number,
  latex: string,
): Promise<JobResponse> {
  return postJson(`/jobs/${jobId}/reverify`, {
    from_step: fromStep,
    latex,
    config: llmConfig(),
  });
}

/** Download links for the report: the standalone .lean file and a Markdown summary. */
export const leanDownloadUrl = (jobId: string) =>
  `${API_BASE}/jobs/${jobId}/report/lean`;
export const markdownDownloadUrl = (jobId: string) =>
  `${API_BASE}/jobs/${jobId}/report/markdown`;
