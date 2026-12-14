# SLean — Step-by-Step Lean 4 Verification for Math Olympiads

**SLean** turns handwritten Math Olympiad solutions into verifiable Lean 4 proofs. Rather than acting as a black-box AI grader that claims to "check any solution," it acts as a transparent proof assistant that shows **which exact steps are machine-verified**—and where the logic breaks down.

## Core Philosophy

1. **Protect the Problem Statement:** Lean checks that code is well-typed, not that it proves what the problem actually asked. We translate the official problem statement first, require human confirmation of the formal statement, and lock it before evaluating any student work.
2. **Preserve Student Mistakes:** Standard OCR-to-LaTeX pipelines silently "fix" algebraic typos to make LaTeX compile. Our review interface displays the original scan side-by-side with the transcribed LaTeX, explicitly instructing the vision model to preserve errors as written.
3. **Granular, Line-by-Line Verification:** Each logical step in a student's solution is formalized as an independent Lean claim (`have` statement), allowing the final report to pinpoint exact lines on the scan.

## The Three-Verdict System

Every step in a solution receives one of three verdicts:

* **Verified:** Lean accepts the step cleanly with zero `sorry` placeholders and no extra axioms.
* **Counterexample Found** (shown as **False** when no values are needed): Lean proved the step does not follow, usually by checking concrete values such as `a = 1/2, b = 1`. Candidate values come from the LLM and from Mathlib's `plausible`, but only a Lean proof can mark a step wrong.
* **Undecided:** Autoformalization or proof search timed out. *Undecided does not mean the student is wrong—only that the machine could not confirm the step.*

## Pipeline Architecture

```text
Handwritten Scan 
  ──▶ OCR to LaTeX (faithful transcription, based on notes2latex)
  ──▶ Human Review Screen (side-by-side scan vs. LaTeX check)
  ──▶ Locked Problem Statement (human-confirmed Lean theorem header)
  ──▶ Step-by-Step Lean 4 Translation & Proof Search
  ──▶ Annotated Diagnostic Report
```

Inside the verification stage, for the confirmed steps:

1. The LLM translates every step (definitions like "let d = a − b" stay in scope as `d` with `d_def : d = a - b`).
2. A fast type-check run finds translations that are not valid Lean; only those are repaired (at most twice), so a repair can never weaken a step Lean already accepted.
3. The proof file and the refutation file run in parallel (`NOTES2LATEX_LEAN_WORKERS`).
4. Steps still undecided get counterexample candidates, which Lean checks with `norm_num`.

## Running SLean

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+, and a Lean 4 + Mathlib project (`lean_verifier`) next to this folder:

```text
SLean/
  notes2latex/     <- this repository
  lean_verifier/   <- Lake project with Mathlib
```

```bash
# once
make install                       # uv sync + npm install
cd frontend && npm run build && cd ..
cd ../lean_verifier && lake exe cache get && cd ../notes2latex

# every time
uv run slean serve                 # then open http://localhost:8000
```

On Windows, make sure `%USERPROFILE%\.elan\bin` is on `PATH` (SLean adds it for its own Lean runs). `uv run notes2latex serve` still works as an alias. For development with live reload, use `make dev`.

## Configuration

Set these in `.env` or the environment:

| Variable | Default | Meaning |
| --- | --- | --- |
| `NOTES2LATEX_MODEL` | `openrouter/google/gemini-3-flash-preview` | LLM for transcription and translation |
| `NOTES2LATEX_FALLBACK_MODELS` | `[]` | JSON list of models to try if the main one keeps failing |
| `NOTES2LATEX_LEAN_PROJECT_DIR` | found automatically | The `lean_verifier` Lake project |
| `NOTES2LATEX_LEAN_TIMEOUT` | `900` | Seconds for one Lean run |
| `NOTES2LATEX_LEAN_WORKERS` | `0` (auto) | Lean processes at once; auto is half the CPU cores, at most 4 |

## After verification

* **Re-verify from here:** edit a step that is wrong or undecided; earlier steps keep their verdicts, and that step and every later one are checked again. Edits are logged in `step_edits.json`.
* **Downloads:** the full `.lean` file (save it in `lean_verifier` and open it in VS Code with the Lean InfoView) and a Markdown report.
