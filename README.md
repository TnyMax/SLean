# SLean — Step-by-Step Lean 4 Verification for Math Olympiads

**SLean** turns handwritten Math Olympiad solutions into verifiable Lean 4 proofs. Rather than acting as a black-box AI grader that claims to "check any solution," it acts as a transparent proof assistant that shows **which exact steps are machine-verified**—and where the logic breaks down.

## Core Philosophy

1. **Protect the Problem Statement:** Lean checks that code is well-typed, not that it proves what the problem actually asked. We translate the official problem statement first, require human confirmation of the formal statement, and lock it before evaluating any student work.
2. **Preserve Student Mistakes:** Standard OCR-to-LaTeX pipelines silently "fix" algebraic typos to make LaTeX compile. Our review interface displays the original scan side-by-side with the transcribed LaTeX, explicitly instructing the vision model to preserve errors as written.
3. **Granular, Line-by-Line Verification:** Each logical step in a student's solution is formalized as an independent Lean claim (`have` statement), allowing the final report to pinpoint exact lines on the scan.

## The Three-Verdict System

Every step in a solution receives one of three verdicts:

* **Verified:** Lean accepts the step cleanly with zero `sorry` placeholders and no extra axioms.
* **Error Found:** A specific step is demonstrably false (e.g., disproven via counterexample or automated arithmetic/algebra tactics).
* **Undecided:** Autoformalization or proof search timed out. *Undecided does not mean the student is wrong—only that the machine could not confirm the step.*

## Pipeline Architecture

```text
Handwritten Scan 
  ──▶ OCR to LaTeX (faithful transcription, based on notes2latex)
  ──▶ Human Review Screen (side-by-side scan vs. LaTeX check)
  ──▶ Locked Problem Statement (human-confirmed Lean theorem header)
  ──▶ Step-by-Step Lean 4 Translation & Proof Search
  ──▶ Annotated Diagnostic Report
