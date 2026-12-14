import { useEffect, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Check,
  CheckCircle2,
  GripVertical,
  Loader2,
  Merge,
  Pencil,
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
  id: number; // stable React key; step numbers change when steps move
  page: number;
  latex: string;
  editing: boolean;
}

let nextStepId = 0;
const newStep = (
  page: number,
  latex: string,
  editing = false,
): EditableStep => ({
  id: nextStepId++,
  page,
  latex,
  editing,
});

const UNCERTAIN_RE = /\[UNCERTAIN:\s*([^\]]*)\]/g;

/** Return a copy of *list* with the item at *from* moved to position *to*. */
function moveItem<T>(list: T[], from: number, to: number): T[] {
  if (from === to || to < 0 || to >= list.length) return list;
  const copy = [...list];
  const [item] = copy.splice(from, 1);
  copy.splice(to, 0, item);
  return copy;
}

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

/** A small icon button with a text label for screen readers and a hover tooltip. */
function IconButton({
  label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <Button
      variant="ghost"
      size="sm"
      className="h-8 w-8 p-0"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={label}
    >
      {children}
    </Button>
  );
}

interface StepActions {
  onSelect: () => void;
  onChange: (latex: string) => void;
  onToggleEdit: () => void;
  onMoveUp: () => void;
  onMoveDown: () => void;
  onMergeNext: () => void;
  onInsertBelow: () => void;
  onDelete: () => void;
  // Drag and drop: the parent tracks which card is dragged and where it would land.
  onDragStart: () => void;
  onDragEnter: () => void;
  onDrop: () => void;
  onDragEnd: () => void;
}

function StepCard({
  number,
  step,
  isFirst,
  isLast,
  showPage,
  isDropTarget,
  actions,
}: {
  number: number;
  step: EditableStep;
  isFirst: boolean;
  isLast: boolean;
  showPage: boolean;
  isDropTarget: boolean;
  actions: StepActions;
}) {
  const doubts = [...step.latex.matchAll(UNCERTAIN_RE)].map((m) => m[1]);
  const border = isDropTarget
    ? "border-primary border-2"
    : doubts.length > 0
      ? "border-amber-400"
      : undefined;

  return (
    <Card
      className={border}
      onClick={actions.onSelect}
      // While editing, the card is not draggable, so text in the box can be selected.
      draggable={!step.editing}
      onDragStart={(e) => {
        e.dataTransfer.effectAllowed = "move";
        actions.onDragStart();
      }}
      onDragEnter={actions.onDragEnter}
      onDragOver={(e) => e.preventDefault()} // allows dropping here
      onDrop={(e) => {
        e.preventDefault();
        actions.onDrop();
      }}
      onDragEnd={actions.onDragEnd}
    >
      <CardHeader className="py-2 px-3 flex flex-row items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <GripVertical
            className="h-4 w-4 text-muted-foreground cursor-grab"
            aria-hidden
          />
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
        <div className="flex">
          <IconButton
            label={`Move step ${number} up`}
            onClick={actions.onMoveUp}
            disabled={isFirst}
          >
            <ArrowUp className="h-4 w-4" />
          </IconButton>
          <IconButton
            label={`Move step ${number} down`}
            onClick={actions.onMoveDown}
            disabled={isLast}
          >
            <ArrowDown className="h-4 w-4" />
          </IconButton>
          <IconButton
            label={
              step.editing
                ? `Finish editing step ${number}`
                : `Edit step ${number}`
            }
            onClick={actions.onToggleEdit}
          >
            {step.editing ? (
              <Check className="h-4 w-4" />
            ) : (
              <Pencil className="h-4 w-4" />
            )}
          </IconButton>
          <IconButton
            label={`Merge step ${number} with the next step`}
            onClick={actions.onMergeNext}
            disabled={isLast}
          >
            <Merge className="h-4 w-4" />
          </IconButton>
          <IconButton
            label={`Insert a step below step ${number}`}
            onClick={actions.onInsertBelow}
          >
            <Plus className="h-4 w-4" />
          </IconButton>
          <IconButton
            label={`Delete step ${number}`}
            onClick={actions.onDelete}
          >
            <Trash2 className="h-4 w-4" />
          </IconButton>
        </div>
      </CardHeader>
      <CardContent className="px-4 pb-4 space-y-2">
        {doubts.length > 0 && (
          <p className="text-xs text-amber-700">
            Unsure reading: {doubts.join("; ")}
          </p>
        )}
        {/* The preview updates as you type, so you see exactly what will be checked. */}
        <div
          className="rounded-md bg-muted/40 px-3 py-2 min-h-10 cursor-text"
          onDoubleClick={() => !step.editing && actions.onToggleEdit()}
        >
          {step.latex.trim() ? (
            <MathPreview latex={step.latex} />
          ) : (
            <span className="text-sm text-muted-foreground">Empty step</span>
          )}
        </div>
        {step.editing && (
          <Textarea
            autoFocus
            value={step.latex}
            onFocus={actions.onSelect}
            onChange={(e) => actions.onChange(e.target.value)}
            rows={Math.min(8, step.latex.split("\n").length + 1)}
            className="font-mono text-xs"
            aria-label={`LaTeX for step ${number}`}
          />
        )}
      </CardContent>
    </Card>
  );
}

/**
 * The human confirmation gate. The original is on the left and the steps on the right,
 * where the student can fix misread symbols, reorder, merge, split off or delete steps.
 * Nothing is verified until the student clicks Confirm; the list is then saved exactly
 * as shown, numbered from the top.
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
  const [dragging, setDragging] = useState<number | null>(null); // index being dragged
  const [dropAt, setDropAt] = useState<number | null>(null); // index it would land on

  useEffect(() => {
    getSteps(jobId)
      .then((data) => {
        setReview(data);
        setSteps(data.steps.map((s) => newStep(s.page, s.latex)));
      })
      .catch(() => setError("Could not load the transcribed steps."));
  }, [jobId]);

  const patch = (id: number, change: Partial<EditableStep>) =>
    setSteps((prev) =>
      prev.map((s) => (s.id === id ? { ...s, ...change } : s)),
    );

  const move = (from: number, to: number) =>
    setSteps((prev) => moveItem(prev, from, to));

  const mergeWithNext = (index: number) =>
    setSteps((prev) => {
      if (index >= prev.length - 1) return prev;
      const [first, second] = [prev[index], prev[index + 1]];
      const merged = {
        ...first,
        latex: `${first.latex.trimEnd()}\n${second.latex.trimStart()}`,
      };
      return [...prev.slice(0, index), merged, ...prev.slice(index + 2)];
    });

  const insertBelow = (index: number) =>
    setSteps((prev) => {
      const copy = [...prev];
      copy.splice(index + 1, 0, newStep(prev[index].page, "", true));
      return copy;
    });

  const remove = (id: number) =>
    setSteps((prev) => prev.filter((s) => s.id !== id));

  const finishDrag = () => {
    setDragging(null);
    setDropAt(null);
  };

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
            Drag steps (or use the arrows) to fix their order, merge steps that
            belong together, and delete stray lines. Keep your mathematics
            exactly as it is, mistakes included: the checker verifies precisely
            what you confirm here.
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
            <StepCard
              key={step.id}
              number={index + 1}
              step={step}
              isFirst={index === 0}
              isLast={index === steps.length - 1}
              showPage={isPhoto}
              isDropTarget={
                dragging !== null && dropAt === index && dropAt !== dragging
              }
              actions={{
                onSelect: () => setPage(step.page),
                onChange: (latex) => patch(step.id, { latex }),
                onToggleEdit: () => patch(step.id, { editing: !step.editing }),
                onMoveUp: () => move(index, index - 1),
                onMoveDown: () => move(index, index + 1),
                onMergeNext: () => mergeWithNext(index),
                onInsertBelow: () => insertBelow(index),
                onDelete: () => remove(step.id),
                onDragStart: () => setDragging(index),
                onDragEnter: () => setDropAt(index),
                onDrop: () => {
                  if (dragging !== null) move(dragging, index);
                  finishDrag();
                },
                onDragEnd: finishDrag,
              }}
            />
          ))}
          {steps.length === 0 && (
            <Button
              variant="outline"
              className="w-full"
              onClick={() => setSteps([newStep(1, "", true)])}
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
            the steps are locked in this order.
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
