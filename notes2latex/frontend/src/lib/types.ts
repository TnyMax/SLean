export type JobStatus =
  | "pending"
  | "processing"
  | "awaiting_confirmation"
  | "confirmed"
  | "formalizing"
  | "awaiting_statement"
  | "verifying"
  | "completed"
  | "failed";

export type InputMode = "photo" | "text";

export const EVENT_TYPES = [
  "job_started",
  "page_generating",
  "page_compiling",
  "page_compiled_ok",
  "page_fix_attempt",
  "page_fix_rejected",
  "page_done",
  "finalizing",
  "awaiting_confirmation",
  "job_completed",
  "job_failed",
] as const;

export type EventType = (typeof EVENT_TYPES)[number];

export interface ProgressEvent {
  event_type: EventType;
  page: number;
  total_pages: number;
  retry: number;
  max_retries: number;
  message: string;
}

export interface PageInfo {
  page_number: number;
  has_content: boolean;
}

export interface PagesResponse {
  total_pages: number;
  pages: PageInfo[];
}

export interface JobResponse {
  job_id: string;
  status: JobStatus;
  model: string;
  total_pages: number;
  created_at: string | null;
  completed_at: string | null;
  error_message: string | null;
  input_filenames: string[];
  has_pdf: boolean;
  has_tex: boolean;
  input_mode: InputMode;
  problem_statement: string;
  has_report: boolean;
}

export interface Step {
  number: number;
  page: number;
  latex: string;
}

export interface StepsResponse {
  job_id: string;
  status: JobStatus;
  input_mode: InputMode;
  problem_statement: string;
  typed_solution: string | null;
  total_pages: number;
  confirmed: boolean;
  steps: Step[];
}

export type Verdict = "VERIFIED" | "ERROR_FOUND" | "UNDECIDED";

/** The problem as a Lean theorem: `theorem problem <binders> : <goal>`. */
export interface LeanStatement {
  binders: string;
  goal: string;
  signature: string;
  compiles: boolean;
  errors: string[];
  locked: boolean;
}

export interface StepVerdict {
  number: number; // 0 for the conclusion
  verdict: Verdict;
  feedback: string;
  lean: string;
  counterexample?: Record<string, string>; // values Lean checked, for ERROR_FOUND
  assumes?: string[]; // WLOG assumptions this step makes (not proved)
}

/** What the verifier is doing with a step right now. */
export type Stage = "formalizing" | "proving" | "counterexamples" | "done";

export interface VerificationProgress {
  stages: Record<string, Stage>; // keyed by step number
}

export interface VerificationReport {
  statement: { binders: string; goal: string };
  steps: StepVerdict[];
  conclusion: StepVerdict;
  proof_verified: boolean;
  lean_source: string;
  assumptions?: string[]; // WLOG assumptions made anywhere in the solution
  verified_assuming?: boolean; // every step proved, but only under those assumptions
}
