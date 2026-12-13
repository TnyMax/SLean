import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  Lock,
  Plus,
  Trash2,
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
import { Textarea } from "@/components/ui/textarea";
import { MathPreview } from "@/components/MathPreview";
import { PageImagePanel } from "@/components/PageImagePanel";
import { confirmSteps, getSteps } from "@/lib/api";
import type { StepsResponse } from "@/lib/types";

interface EditableStep {
  id: number; // stable React key; step numbers change when steps are added or deleted
  page: number;
  latex: string;
}

let nextStepId = 0;
const newStep = (page: number, latex: string): EditableStep => ({
  id: nextStepId++,
  page,
  latex,
});

const UNCERTAIN_RE = /\[UNCERTAIN:\s*([^\]]*)\]/g;

function ProblemStatement({ latex }: { latex: string }) {
  return (
    <div>
      <p className="text-xs font-medium text-muted-foreground mb-1">
        Official problem
      </p>
      <MathPreview latex={latex} />
    </div>
  );
}

function StepEditor({
  number,
  step,
  showPage,
  onSelect,
  onChange,
  onDelete,
  onInsertBelow,
}: {
  number: number;
  step: EditableStep;
  showPage: boolean;
  onSelect: () => void;
  onChange: (latex: string) => void;
  onDelete: () => void;
  onInsertBelow: () => void;
}) {
  const doubts = [...step.latex.matchAll(UNCERTAIN_RE)].map((m) => m[1]);

  return (
    <Card
      className={doubts.length > 0 ? "border-amber-400" : undefined}
      onClick={onSelect}
    >
      <CardHeader className="py-2 px-4 flex flex-row items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold">Step {number}</span>
          {showPage && <Badge variant="outline">page {step.page}</Badge>}
          {doubts.length > 0 && (
            <Badge
              variant="outline"
              className="text-amber-700 border-amber-300 bg-amber-50"
            >
              <AlertTriangle className="mr-1 h-3 w-3" />
              Check this
            </Badge>
          )}
        </div>
        <div className="flex gap-1">
          <Button
            variant="ghost"
            size="sm"
            onClick={onInsertBelow}
            aria-label={`Insert a step below step ${number}`}
          >
            <Plus className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={onDelete}
            aria-label={`Delete step ${number}`}
          >
            <Trash2 className="h-4 w-4" />
          </Button>
        </div>
      </CardHeader>
      <CardContent className="px-4 pb-4 space-y-2">
        {doubts.length > 0 && (
          <p className="text-xs text-amber-700">
            Unsure reading: {doubts.join("; ")}
          </p>
        )}
        <div className="rounded-md bg-muted/40 px-3 py-2 min-h-10">
          <MathPreview latex={step.latex} />
        </div>
        <Textarea
          value={step.latex}
          onFocus={onSelect}
          onChange={(e) => onChange(e.target.value)}
          rows={Math.min(8, step.latex.split("\n").length + 1)}
          className="font-mono text-xs"
          aria-label={`LaTeX for step ${number}`}
        />
      </CardContent>
    </Card>
  );
}

/**
 * The human confirmation gate. The original is on the left and the editable steps
 * on the right. Nothing is verified until the student clicks Confirm.
 */
export function ConfirmStepsView({
  jobId,
  onConfirmed,
}: {
  jobId: string;
  onConfirmed: () => void;
}) {
  const [review, setReview] = useState<StepsResponse | null>(null);
  const [steps, setSteps] = useState<EditableStep[]>([]);
  const [page, setPage] = useState(1);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    getSteps(jobId)
      .then((data) => {
        setReview(data);
        setSteps(data.steps.map((s) => newStep(s.page, s.latex)));
      })
      .catch(() => setError("Could not load the transcribed steps."));
  }, [jobId]);

  const update = (id: number, latex: string) =>
    setSteps((prev) => prev.map((s) => (s.id === id ? { ...s, latex } : s)));
  const remove = (id: number) =>
    setSteps((prev) => prev.filter((s) => s.id !== id));
  const insertBelow = (id: number) =>
    setSteps((prev) => {
      const index = prev.findIndex((s) => s.id === id);
      const copy = [...prev];
      copy.splice(index + 1, 0, newStep(prev[index].page, ""));
      return copy;
    });

  const canConfirm =
    steps.length > 0 && steps.every((s) => s.latex.trim()) && !submitting;

  const handleConfirm = async () => {
    setSubmitting(true);
    setError("");
    try {
      await confirmSteps(
        jobId,
        steps.map(({ page, latex }) => ({ page, latex })),
      );
      onConfirmed();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Confirmation failed");
      setSubmitting(false);
    }
  };

  if (!review) {
    return (
      <Card>
        <CardContent className="py-8 text-center text-sm text-muted-foreground">
          {error || "Loading steps..."}
        </CardContent>
      </Card>
    );
  }

  const isPhoto = review.input_mode === "photo";

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle>Check the transcription</CardTitle>
          <CardDescription>
            Compare every step with what you wrote and fix only misread symbols.
            Keep your mathematics exactly as it is, mistakes included: the
            checker verifies precisely what you confirm here.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <ProblemStatement latex={review.problem_statement} />
        </CardContent>
      </Card>

      {/* Split view: original on the left, editable steps on the right */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
        <div className="lg:sticky lg:top-4">
          {isPhoto ? (
            <PageImagePanel
              jobId={jobId}
              page={page}
              totalPages={review.total_pages}
              onPageChange={setPage}
            />
          ) : (
            <Card>
              <CardHeader className="py-3 px-4">
                <CardTitle className="text-sm font-medium text-muted-foreground">
                  What you typed
                </CardTitle>
              </CardHeader>
              <CardContent className="p-2">
                <pre className="text-sm bg-muted rounded-md p-4 overflow-auto max-h-[70vh] whitespace-pre-wrap font-mono">
                  {review.typed_solution}
                </pre>
              </CardContent>
            </Card>
          )}
        </div>

        <div className="space-y-3">
          {steps.map((step, index) => (
            <StepEditor
              key={step.id}
              number={index + 1}
              step={step}
              showPage={isPhoto}
              onSelect={() => setPage(step.page)}
              onChange={(latex) => update(step.id, latex)}
              onDelete={() => remove(step.id)}
              onInsertBelow={() => insertBelow(step.id)}
            />
          ))}
          {steps.length === 0 && (
            <Button
              variant="outline"
              className="w-full"
              onClick={() => setSteps([newStep(1, "")])}
            >
              <Plus className="mr-2 h-4 w-4" />
              Add a step
            </Button>
          )}
        </div>
      </div>

      <Card>
        <CardContent className="py-4 flex flex-col sm:flex-row items-center gap-3">
          <p className="text-sm text-muted-foreground flex-1">
            {steps.length} step{steps.length !== 1 ? "s" : ""}. Once confirmed,
            the steps are locked.
          </p>
          {error && <p className="text-sm text-destructive">{error}</p>}
          <Button size="lg" disabled={!canConfirm} onClick={handleConfirm}>
            {submitting ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <CheckCircle2 className="mr-2 h-4 w-4" />
            )}
            Confirm: This is what I meant.
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}

/** Read-only view of the locked steps after confirmation. */
export function ConfirmedStepsView({ jobId }: { jobId: string }) {
  const [review, setReview] = useState<StepsResponse | null>(null);

  useEffect(() => {
    getSteps(jobId)
      .then(setReview)
      .catch(() => setReview(null));
  }, [jobId]);

  if (!review) {
    return (
      <p className="text-sm text-muted-foreground text-center">Loading...</p>
    );
  }

  return (
    <div className="space-y-4">
      <Card className="border-green-300">
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-green-700">
            <Lock className="h-5 w-5" />
            Solution confirmed
          </CardTitle>
          <CardDescription>
            {review.steps.length} step{review.steps.length !== 1 ? "s" : ""}{" "}
            locked. Lean 4 verification starts from this exact text.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <ProblemStatement latex={review.problem_statement} />
          <ol className="space-y-2">
            {review.steps.map((s) => (
              <li
                key={s.number}
                className="flex gap-3 rounded-md border px-3 py-2"
              >
                <span className="text-sm font-semibold w-14 shrink-0">
                  Step {s.number}
                </span>
                <MathPreview latex={s.latex} />
              </li>
            ))}
          </ol>
        </CardContent>
      </Card>
      <Button asChild className="w-full">
        <Link to="/">Check another solution</Link>
      </Button>
    </div>
  );
}
