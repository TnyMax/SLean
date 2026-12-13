import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, CircleHelp, CircleX, Loader2, Lock } from "lucide-react";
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
import { MathPreview } from "@/components/MathPreview";
import {
  confirmStatement,
  getReport,
  getStatement,
  getSteps,
  startFormalization,
} from "@/lib/api";
import type {
  LeanStatement,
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
    label: "Error Found",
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

function VerdictBadge({ verdict }: { verdict: Verdict }) {
  const { label, className, Icon } = VERDICTS[verdict];
  return (
    <Badge variant="outline" className={className}>
      <Icon className="mr-1 h-3 w-3" />
      {label}
    </Badge>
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
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    getSteps(jobId)
      .then(setReview)
      .catch(() => setReview(null));
  }, [jobId]);

  useEffect(() => {
    if (status === "confirmed" || status === "formalizing") return;
    getStatement(jobId)
      .then(setStatement)
      .catch(() => setStatement(null));
    if (status === "completed") {
      getReport(jobId)
        .then(setReport)
        .catch(() => setReport(null));
    }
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

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            {(status === "verifying" || status === "completed") && (
              <Lock className="h-4 w-4" />
            )}
            Formal problem statement (Lean 4)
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
          {report && <OverallResult report={report} />}
          <ol className="space-y-2">
            {review?.steps.map((step) => {
              const verdict = verdictFor(step.number);
              return (
                <li
                  key={step.number}
                  className="rounded-md border px-3 py-2 space-y-1"
                >
                  <div className="flex items-start gap-3">
                    <span className="text-sm font-semibold w-14 shrink-0">
                      Step {step.number}
                    </span>
                    <MathPreview latex={step.latex} className="flex-1" />
                    {verdict && <VerdictBadge verdict={verdict.verdict} />}
                  </div>
                  {verdict && (
                    <div className="pl-[4.25rem] space-y-1">
                      <p className="text-sm text-muted-foreground">
                        {verdict.feedback}
                      </p>
                      {verdict.lean && (
                        <code className="block text-xs font-mono text-muted-foreground">
                          {verdict.lean}
                        </code>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          {report && (
            <div className="flex items-start gap-3 rounded-md border px-3 py-2">
              <span className="text-sm font-semibold w-14 shrink-0">End</span>
              <p className="text-sm text-muted-foreground flex-1">
                {report.conclusion.feedback}
              </p>
              <VerdictBadge verdict={report.conclusion.verdict} />
            </div>
          )}
        </CardContent>
      </Card>

      {report && (
        <details className="rounded-md border p-3">
          <summary className="cursor-pointer text-sm font-medium">
            Show the Lean file that was checked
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
