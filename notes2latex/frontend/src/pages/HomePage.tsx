import { useState, useCallback, useEffect, type DragEvent } from "react";
import { useNavigate, Link } from "react-router-dom";
import {
  Upload,
  X,
  FileText,
  Loader2,
  Clock,
  AlertCircle,
  CheckCircle2,
  Lock,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Separator } from "@/components/ui/separator";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { createJob, listJobs } from "@/lib/api";
import { loadSettings, getEffectiveModel } from "@/lib/settings";
import type { InputMode, JobResponse, JobStatus } from "@/lib/types";

const ACCEPTED_EXTENSIONS = ["pdf", "png", "jpg", "jpeg"];
const ACCEPTED = ACCEPTED_EXTENSIONS.map((e) => `.${e}`).join(",");

function StatusBadge({ status }: { status: JobStatus }) {
  switch (status) {
    case "completed":
      return (
        <Badge
          variant="outline"
          className="text-green-700 border-green-300 bg-green-50"
        >
          <CheckCircle2 className="mr-1 h-3 w-3" />
          Completed
        </Badge>
      );
    case "processing":
    case "pending":
      return (
        <Badge
          variant="outline"
          className="text-blue-700 border-blue-300 bg-blue-50"
        >
          <Loader2 className="mr-1 h-3 w-3 animate-spin" />
          Processing
        </Badge>
      );
    case "formalizing":
    case "verifying":
      return (
        <Badge variant="secondary">
          <Loader2 className="mr-1 h-3 w-3 animate-spin" />
          Checking with Lean
        </Badge>
      );
    case "awaiting_statement":
    case "awaiting_confirmation":
      return (
        <Badge
          variant="outline"
          className="text-amber-700 border-amber-300 bg-amber-50"
        >
          <AlertCircle className="mr-1 h-3 w-3" />
          Needs your check
        </Badge>
      );
    case "confirmed":
      return (
        <Badge
          variant="outline"
          className="text-green-700 border-green-300 bg-green-50"
        >
          <Lock className="mr-1 h-3 w-3" />
          Confirmed
        </Badge>
      );
    case "failed":
      return (
        <Badge
          variant="outline"
          className="text-red-700 border-red-300 bg-red-50"
        >
          <AlertCircle className="mr-1 h-3 w-3" />
          Failed
        </Badge>
      );
    default:
      return <Badge variant="outline">{status}</Badge>;
  }
}

function formatDate(dateStr: string | null): string {
  if (!dateStr) return "";
  const d = new Date(dateStr);
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function HomePage() {
  const navigate = useNavigate();
  const [problemStatement, setProblemStatement] = useState("");
  const [mode, setMode] = useState<InputMode>("photo");
  const [files, setFiles] = useState<File[]>([]);
  const [typedSolution, setTypedSolution] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [error, setError] = useState("");
  const [jobs, setJobs] = useState<JobResponse[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(true);

  useEffect(() => {
    listJobs()
      .then(setJobs)
      .catch(() => {})
      .finally(() => setLoadingJobs(false));
  }, []);

  const addFiles = useCallback((newFiles: FileList | File[]) => {
    const arr = Array.from(newFiles).filter((f) => {
      const ext = f.name.toLowerCase().split(".").pop();
      return ACCEPTED_EXTENSIONS.includes(ext ?? "");
    });
    setFiles((prev) => [...prev, ...arr]);
  }, []);

  const onDrop = useCallback(
    (e: DragEvent) => {
      e.preventDefault();
      setDragOver(false);
      addFiles(e.dataTransfer.files);
    },
    [addFiles],
  );

  const removeFile = (idx: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== idx));
  };

  const hasSolution =
    mode === "photo" ? files.length > 0 : typedSolution.trim() !== "";
  const canSubmit =
    problemStatement.trim() !== "" && hasSolution && !submitting;

  const handleSubmit = async () => {
    if (!canSubmit) return;
    setError("");
    setSubmitting(true);

    const settings = loadSettings();
    const model = getEffectiveModel(settings);

    try {
      // Send only the active input, so the server gets exactly one solution.
      const input =
        mode === "photo"
          ? { problemStatement, files }
          : { problemStatement, typedSolution };
      const res = await createJob(input, {
        model: model || undefined,
        api_key: settings.apiKey || undefined,
        preamble: settings.preamble || undefined,
      });
      navigate(`/jobs/${res.job_id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unknown error");
      setSubmitting(false);
    }
  };

  return (
    <div className="container mx-auto max-w-4xl py-8 px-4 space-y-8">
      {/* Upload section */}
      <Card>
        <CardHeader>
          <CardTitle>Check a Solution</CardTitle>
          <CardDescription>
            SLean checks a solution step by step with the Lean 4 theorem prover.
            Enter the official problem, then upload your handwritten solution or
            type it. You will check the transcription before anything is
            verified.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="problem-statement">
              Official problem statement
            </Label>
            <Textarea
              id="problem-statement"
              value={problemStatement}
              onChange={(e) => setProblemStatement(e.target.value)}
              placeholder="Text or LaTeX, e.g. Prove that \( n^2 + n \) is even for every integer \( n \)."
              rows={3}
            />
          </div>

          <Tabs value={mode} onValueChange={(v) => setMode(v as InputMode)}>
            <TabsList>
              <TabsTrigger value="photo">Photo or scan</TabsTrigger>
              <TabsTrigger value="text">Type it</TabsTrigger>
            </TabsList>

            <TabsContent value="photo" className="space-y-4">
              <div
                className={`border-2 border-dashed rounded-lg p-8 text-center cursor-pointer transition-colors ${
                  dragOver
                    ? "border-primary bg-primary/5"
                    : "border-muted-foreground/25 hover:border-primary/50"
                }`}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={onDrop}
                onClick={() => document.getElementById("file-input")?.click()}
              >
                <Upload className="mx-auto h-10 w-10 text-muted-foreground mb-3" />
                <p className="text-sm text-muted-foreground">
                  Drop PDF, PNG, or JPG files here, or click to browse
                </p>
                <input
                  id="file-input"
                  type="file"
                  accept={ACCEPTED}
                  multiple
                  className="hidden"
                  onChange={(e) => e.target.files && addFiles(e.target.files)}
                />
              </div>

              {files.length > 0 && (
                <div className="space-y-2">
                  {files.map((f, i) => (
                    <div
                      key={`${f.name}-${i}`}
                      className="flex items-center gap-2 text-sm bg-muted rounded-md px-3 py-2"
                    >
                      <FileText className="h-4 w-4 shrink-0" />
                      <span className="truncate flex-1">{f.name}</span>
                      <button
                        onClick={() => removeFile(i)}
                        className="text-muted-foreground hover:text-foreground"
                      >
                        <X className="h-4 w-4" />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </TabsContent>

            <TabsContent value="text" className="space-y-2">
              <Label htmlFor="typed-solution">Your solution</Label>
              <Textarea
                id="typed-solution"
                value={typedSolution}
                onChange={(e) => setTypedSolution(e.target.value)}
                placeholder={
                  "One step per line, e.g.\nn^2 + n = n(n+1)\nOne of n, n+1 is even, so n(n+1) is even."
                }
                rows={8}
                className="font-mono text-sm"
              />
            </TabsContent>
          </Tabs>

          {error && <p className="text-sm text-destructive">{error}</p>}

          <Button
            className="w-full"
            size="lg"
            disabled={!canSubmit}
            onClick={handleSubmit}
          >
            {submitting ? (
              <>
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                Starting transcription...
              </>
            ) : (
              "Transcribe solution"
            )}
          </Button>
        </CardContent>
      </Card>

      {/* Recent jobs */}
      {(loadingJobs || jobs.length > 0) && (
        <div>
          <h2 className="text-lg font-semibold mb-4">Recent Solutions</h2>
          {loadingJobs ? (
            <p className="text-sm text-muted-foreground">Loading...</p>
          ) : (
            <div className="space-y-2">
              {jobs.map((job) => (
                <Link
                  key={job.job_id}
                  to={`/jobs/${job.job_id}`}
                  className="block"
                >
                  <Card className="hover:bg-muted/50 transition-colors">
                    <CardContent className="flex items-center gap-4 py-3 px-4">
                      <div className="flex-1 min-w-0">
                        <p className="text-sm font-medium truncate">
                          {job.input_filenames.join(", ")}
                        </p>
                        <div className="flex items-center gap-2 text-xs text-muted-foreground mt-1">
                          <Clock className="h-3 w-3" />
                          {formatDate(job.created_at)}
                          {job.total_pages > 0 && (
                            <>
                              <Separator
                                orientation="vertical"
                                className="h-3"
                              />
                              {job.total_pages} page
                              {job.total_pages !== 1 ? "s" : ""}
                            </>
                          )}
                        </div>
                      </div>
                      <StatusBadge status={job.status} />
                    </CardContent>
                  </Card>
                </Link>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
