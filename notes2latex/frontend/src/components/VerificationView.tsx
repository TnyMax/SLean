import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  CheckCircle2,
  CircleHelp,
  CircleX,
  Download,
  FileText,
  Loader2,
  Lock,
  Pencil,
  RotateCcw,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { MathPreview } from "@/components/MathPreview";
import {
  confirmStatement,
  getProgress,
  getReport,
  getStatement,
  getSteps,
  leanDownloadUrl,
  markdownDownloadUrl,
  reverifyAll,
  reverifyFrom,
  startFormalization,
} from "@/lib/api";
import type {
  LeanStatement,
  Stage,
  Step,
  StepsResponse,
  StepVerdict,
  Verdict,
  VerificationReport,
} from "@/lib/types";

export type VerificationStatus =
  | "confirmed"
  | "formalizing"
  | "awaiting_statement"
  | "verifying"
  | "completed";

const VERDICTS: Record<
  Verdict,
  { label: string; className: string; Icon: typeof CheckCircle2 }
> = {
  VERIFIED: {
    label: "Verified",
    className: "text-green-700 border-green-300 bg-green-50",
    Icon: CheckCircle2,
  },
  ERROR_FOUND: {
    label: "Counterexample Found", // "False" when Lean refuted it without values
    className: "text-red-700 border-red-300 bg-red-50",
    Icon: CircleX,
  },
  UNDECIDED: {
    label: "Undecided",
    className: "text-slate-600 border-slate-300 bg-slate-50",
    Icon: CircleHelp,
  },
};

const message = (err: unknown) =>
  err instanceof Error ? err.message : "Something went wrong";

const STAGES: Record<Stage, string> = {
  formalizing: "Formalizing",
  proving: "Proving in Lean",
  counterexamples: "Testing counterexamples",
  done: "Checked",
};

const hasValues = (v?: Record<string, string>) =>
  v !== undefined && Object.keys(v).length > 0;

const showValues = (values: Record<string, string>) =>
  Object.entries(values)
    .map(([name, value]) => `${name} = ${value}`)
    .join(", ");

function VerdictBadge({ verdict }: { verdict: StepVerdict }) {
  const { label, className, Icon } = VERDICTS[verdict.verdict];
  const assumption =
    verdict.verdict === "UNDECIDED" && (verdict.assumes?.length ?? 0) > 0;
  const shown =
    verdict.verdict === "ERROR_FOUND" && !hasValues(verdict.counterexample)
      ? "False"
      : assumption
        ? "Assumed (WLOG)"
        : label;
  return (
    <Badge variant="outline" className={className}>
      <Icon className="mr-1 h-3 w-3" />
      {shown}
    </Badge>
  );
}

function StageBadge({ stage }: { stage: Stage }) {
  return (
    <Badge
      variant="outline"
      className="text-blue-700 border-blue-300 bg-blue-50"
    >
      {stage === "done" ? (
        <CheckCircle2 className="mr-1 h-3 w-3" />
      ) : (
        <Loader2 className="mr-1 h-3 w-3 animate-spin" />
      )}
      {STAGES[stage]}
    </Badge>
  );
}

/** One step: its LaTeX, then its live stage or its verdict, feedback and Lean. */
function StepRow({
  step,
  verdict,
  stage,
  canEdit,
  onReverify,
}: {
  step: Step;
  verdict?: StepVerdict;
  stage?: Stage;
  canEdit: boolean;
  onReverify: (latex: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [latex, setLatex] = useState(step.latex);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      await onReverify(latex);
      setEditing(false);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="rounded-md border px-3 py-2 space-y-1">
      <div className="flex items-start gap-3">
        <span className="text-sm font-semibold w-14 shrink-0">
          Step {step.number}
        </span>
        <MathPreview latex={editing ? latex : step.latex} className="flex-1" />
        {stage ? (
          <StageBadge stage={stage} />
        ) : (
          verdict && <VerdictBadge verdict={verdict} />
        )}
      </div>
      {verdict && !stage && (
        <div className="pl-[4.25rem] space-y-1">
          <p className="text-sm text-muted-foreground">{verdict.feedback}</p>
          {hasValues(verdict.counterexample) && (
            <p className="text-sm rounded-md border border-red-200 bg-red-50 text-red-800 px-2 py-1 font-mono">
              Counterexample: {showValues(verdict.counterexample!)}
            </p>
          )}
          {verdict.lean && (
            <code className="block text-xs font-mono text-muted-foreground">
              {verdict.lean}
            </code>
          )}
          {canEdit && !editing && (
            <Button
              variant="ghost"
              size="sm"
              className="-ml-2"
              onClick={() => setEditing(true)}
            >
              <Pencil className="mr-1 h-3 w-3" />
              Edit this step
            </Button>
          )}
          {editing && (
            <div className="space-y-2 pt-1">
              <Textarea
                autoFocus
                value={latex}
                onChange={(e) => setLatex(e.target.value)}
                rows={Math.min(6, latex.split("\n").length + 1)}
                className="font-mono text-xs"
                aria-label={`LaTeX for step ${step.number}`}
              />
              <p className="text-xs text-muted-foreground">
                Steps before this one keep their verdicts. This step and every
                step after it are checked again.
              </p>
              {error && <p className="text-sm text-destructive">{error}</p>}
              <div className="flex gap-2">
                <Button
                  size="sm"
                  onClick={submit}
                  disabled={
                    busy || !latex.trim() || latex.trim() === step.latex
                  }
                >
                  {busy ? (
                    <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                  ) : (
                    <RotateCcw className="mr-1 h-3 w-3" />
                  )}
                  Re-verify from here
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setEditing(false);
                    setLatex(step.latex);
                  }}
                  disabled={busy}
                >
                  Cancel
                </Button>
              </div>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

/** Download the checked Lean file (open it in VS Code) or a Markdown summary. */
function Downloads({ jobId, children }: { jobId: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap gap-2">
      {children}
      <Button variant="outline" asChild>
        <a href={leanDownloadUrl(jobId)} download>
          <Download className="mr-2 h-4 w-4" />
          Download .lean file
        </a>
      </Button>
      <Button variant="outline" asChild>
        <a href={markdownDownloadUrl(jobId)} download>
          <FileText className="mr-2 h-4 w-4" />
          Download report (.md)
        </a>
      </Button>
      <p className="text-xs text-muted-foreground basis-full">
        Save the .lean file in your lean_verifier folder and open it in VS Code
        to step through every proof in the Lean InfoView.
      </p>
    </div>
  );
}

function Spinner({ text }: { text: string }) {
  return (
    <p className="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="h-4 w-4 animate-spin" />
      {text}
    </p>
  );
}

/** Shows the proposed Lean statement; the student may edit it, then confirms it. */
function StatementEditor({
  jobId,
  statement,
  onConfirmed,
  onRetranslate,
}: {
  jobId: string;
  statement: LeanStatement;
  onConfirmed: () => void;
  onRetranslate: () => void;
}) {
  const [binders, setBinders] = useState(statement.binders);
  const [goal, setGoal] = useState(statement.goal);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const edited = binders !== statement.binders || goal !== statement.goal;
  const preview = ["theorem problem", binders.trim(), ":", goal.trim()]
    .filter(Boolean)
    .join(" ");

  const confirm = async () => {
    setBusy(true);
    setError("");
    try {
      await confirmStatement(jobId, binders, goal);
      onConfirmed();
    } catch (err) {
      setError(message(err));
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <pre className="text-sm bg-muted rounded-md p-3 overflow-x-auto font-mono">
        {preview}
      </pre>
      {!statement.compiles && !edited && (
        <p className="text-sm text-destructive">
          Lean rejected this translation: {statement.errors[0]}. Edit it below
          or translate again.
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <Label htmlFor="binders">Variables and hypotheses</Label>
          <Input
            id="binders"
            value={binders}
            onChange={(e) => setBinders(e.target.value)}
            className="font-mono text-sm"
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="goal">Goal</Label>
          <Input
            id="goal"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            className="font-mono text-sm"
          />
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        Check that this says exactly what the problem says: no extra assumptions
        and nothing weaker. Your steps are checked against it.
      </p>
      {error && <p className="text-sm text-destructive">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <Button
          onClick={confirm}
          disabled={busy || !goal.trim() || (!statement.compiles && !edited)}
        >
          {busy ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          ) : (
            <Lock className="mr-2 h-4 w-4" />
          )}
          {busy && edited
            ? "Checking with Lean..."
            : "Confirm: this is the problem"}
        </Button>
        <Button variant="outline" onClick={onRetranslate} disabled={busy}>
          Translate again
        </Button>
      </div>
    </div>
  );
}

function OverallResult({ report }: { report: VerificationReport }) {
  const firstError = report.steps.find((s) => s.verdict === "ERROR_FOUND");
  if (report.proof_verified) {
    return (
      <p className="text-green-700 font-medium">
        Lean verified the whole proof.
      </p>
    );
  }
  if (report.verified_assuming) {
    return (
      <p className="text-green-700 font-medium">
        Lean verified every step, assuming{" "}
        <code className="font-mono">{report.assumptions?.join(", ")}</code>. The
        WLOG step itself was not checked.
      </p>
    );
  }
  if (firstError) {
    return (
      <p className="text-red-700 font-medium">
        Lean found an error in step {firstError.number}.
      </p>
    );
  }
  return (
    <p className="text-muted-foreground font-medium">
      Not fully verified: Lean could not decide every step.
    </p>
  );
}

/**
 * Everything after the steps are confirmed: the Lean statement gate, then each step
 * with its verdict. The parent page polls the job and passes in its status.
 */
export function VerificationView({
  jobId,
  status,
  errorMessage,
  onStatusChange,
}: {
  jobId: string;
  status: VerificationStatus;
  errorMessage: string | null;
  onStatusChange: (status: VerificationStatus) => void;
}) {
  const [review, setReview] = useState<StepsResponse | null>(null);
  const [statement, setStatement] = useState<LeanStatement | null>(null);
  const [report, setReport] = useState<VerificationReport | null>(null);
  const [stages, setStages] = useState<Record<string, Stage>>({});
  const [actionError, setActionError] = useState("");

  // Steps can change after a re-verification, so reload them when a run finishes.
  const finished = status === "completed";
  useEffect(() => {
    getSteps(jobId)
      .then(setReview)
      .catch(() => setReview(null));
  }, [jobId, finished]);

  // While Lean works, show each step's stage, refreshed every 1.5 seconds.
  useEffect(() => {
    if (status !== "verifying") return;
    const load = () =>
      getProgress(jobId)
        .then((p) => setStages(p.stages))
        .catch(() => {});
    load();
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [jobId, status]);

  useEffect(() => {
    if (status === "confirmed" || status === "formalizing") return;
    let active = true;
    getStatement(jobId)
      .then((value) => active && setStatement(value))
      .catch(() => active && setStatement(null));
    if (status === "completed") {
      getReport(jobId)
        .then((value) => active && setReport(value))
        .catch(() => active && setReport(null));
    }
    return () => { active = false; };
  }, [jobId, status]);

  const translate = useCallback(() => {
    startFormalization(jobId)
      .then(() => onStatusChange("formalizing"))
      .catch((err) => setActionError(message(err)));
  }, [jobId, onStatusChange]);

  // Start translating on first arrival, but not again after a failure.
  const autoStarted = useRef(false);
  useEffect(() => {
    if (status === "confirmed" && !errorMessage && !autoStarted.current) {
      autoStarted.current = true;
      translate();
    }
  }, [status, errorMessage, translate]);

  const verdictFor = (n: number): StepVerdict | undefined =>
    report?.steps.find((s) => s.number === n);
  const shownError = actionError || errorMessage;

  const [restarting, setRestarting] = useState(false);
  const restart = async () => {
    if (restarting) return;
    setRestarting(true);
    setActionError("");
    try {
      await reverifyAll(jobId);
      setStages({});
      setReport(null);
      setStatement(null);
      onStatusChange("formalizing");
    } catch (err) {
      setActionError(message(err));
    } finally {
      setRestarting(false);
    }
  };

  const restartButton = finished && (
    <Button onClick={restart} disabled={restarting}>
      <RotateCcw className="mr-2 h-4 w-4" />
      {restarting ? "Restarting…" : "Re-verify entire problem"}
    </Button>
  );

  const reverify = async (fromStep: number, latex: string) => {
    await reverifyFrom(jobId, fromStep, latex);
    setStages({});
    onStatusChange("verifying");
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center gap-2">
            {(status === "verifying" || status === "completed") && (
              <Lock className="h-4 w-4" />
            )}
            <span className="flex-1">Formal problem statement (Lean 4)</span>
            {restartButton}
          </CardTitle>
          <CardDescription>
            {review && <MathPreview latex={review.problem_statement} />}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {shownError && (
            <p className="text-sm text-destructive">{shownError}</p>
          )}
          {status === "confirmed" &&
            (shownError ? (
              <Button onClick={translate}>Translate into Lean again</Button>
            ) : (
              <Spinner text="Starting..." />
            ))}
          {status === "formalizing" && (
            <Spinner text="Translating the problem into Lean 4 and checking it compiles..." />
          )}
          {status === "awaiting_statement" && statement && (
            <StatementEditor
              key={statement.signature}
              jobId={jobId}
              statement={statement}
              onConfirmed={() => onStatusChange("verifying")}
              onRetranslate={translate}
            />
          )}
          {(status === "verifying" || status === "completed") && statement && (
            <pre className="text-sm bg-muted rounded-md p-3 overflow-x-auto font-mono">
              {statement.signature}
            </pre>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Your steps</CardTitle>
          <CardDescription>
            Each step is checked against the problem&apos;s hypotheses and the
            steps before it.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-2">
          {status === "verifying" && (
            <Spinner text="Lean is checking your steps..." />
          )}
          {report && status === "completed" && (
            <OverallResult report={report} />
          )}
          <ol className="space-y-2">
            {review?.steps.map((step) => {
              const verdict = verdictFor(step.number);
              return (
                <StepRow
                  key={`${step.number}:${step.latex}`}
                  step={step}
                  verdict={verdict}
                  stage={
                    status === "verifying"
                      ? stages[String(step.number)]
                      : undefined
                  }
                  canEdit={
                    status === "completed" &&
                    verdict !== undefined &&
                    verdict.verdict !== "VERIFIED"
                  }
                  onReverify={(latex) => reverify(step.number, latex)}
                />
              );
            })}
          </ol>
          {report && (
            <div className="flex items-start gap-3 rounded-md border px-3 py-2">
              <span className="text-sm font-semibold w-14 shrink-0">End</span>
              <p className="text-sm text-muted-foreground flex-1">
                {report.conclusion.feedback}
              </p>
              <VerdictBadge verdict={report.conclusion} />
            </div>
          )}
        </CardContent>
      </Card>

      {report && status === "completed" && <Downloads jobId={jobId}>{restartButton}</Downloads>}

      {report && (
        <details className="rounded-md border p-3">
          <summary className="cursor-pointer text-sm font-medium">
            Show the full Lean file
          </summary>
          <pre className="mt-2 text-xs bg-muted rounded-md p-3 overflow-auto max-h-[60vh] font-mono">
            {report.lean_source}
          </pre>
        </details>
      )}

      {status === "completed" && (
        <Button asChild className="w-full">
          <Link to="/">Check another solution</Link>
        </Button>
      )}
    </div>
  );
}
