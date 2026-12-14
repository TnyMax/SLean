"""The verification report as a Markdown file the student can download and share."""

from agent.utils.steps import Step

LABELS = {"VERIFIED": "Verified", "ERROR_FOUND": "Counterexample Found", "UNDECIDED": "Undecided"}


def verdict_label(verdict: str, counterexample: dict[str, str], assumes: list[str] = ()) -> str:
    """The badge text: a refuted step without concrete values is shown as plain "False",
    and a step that only assumes something (WLOG) as "Assumed (WLOG)"."""
    if verdict == "ERROR_FOUND" and not counterexample:
        return "False"
    if verdict == "UNDECIDED" and assumes:
        return "Assumed (WLOG)"
    return LABELS.get(verdict, verdict)


def report_to_markdown(report: dict, steps: list[Step], problem: str, job_id: str) -> str:
    """*report* is the saved report JSON; *steps* are the confirmed steps it refers to."""
    latex = {s.number: s.latex for s in steps}
    statement = report["statement"]
    signature = " ".join(p for p in ("theorem problem", statement["binders"], ":", statement["goal"]) if p)  # fmt: skip

    lines = [
        f"# SLean verification report ({job_id})",
        "",
        "## Problem",
        "",
        problem.strip(),
        "",
        "Locked Lean statement:",
        "",
        "```lean",
        signature,
        "```",
        "",
        f"**Overall:** {_overall(report)}",
        "",
        "## Steps",
        "",
        "| Step | Verdict | Details |",
        "| --- | --- | --- |",
    ]
    for step in report["steps"]:
        counterexample = step.get("counterexample") or {}
        details = step["feedback"]
        if step.get("lean"):
            details += f" Lean: `{step['lean']}`"
        lines.append(
            f"| {step['number']} | {verdict_label(step['verdict'], counterexample, step.get('assumes') or [])} | {_cell(details)} |"
        )
    conclusion = report["conclusion"]
    lines.append(f"| End | {verdict_label(conclusion['verdict'], {})} | {_cell(conclusion['feedback'])} |")  # fmt: skip

    counterexamples = [s for s in report["steps"] if s.get("counterexample")]
    if counterexamples:
        lines += ["", "## Counterexamples", ""]
        for step in counterexamples:
            values = ", ".join(f"{k} = {v}" for k, v in step["counterexample"].items())
            lines.append(f"- **Step {step['number']}:** {values}")

    lines += ["", "## Your steps (as confirmed)", ""]
    lines += [f"{number}. {_one_line(text)}" for number, text in sorted(latex.items())]
    lines += [
        "",
        "---",
        "",
        "*Verified* means Lean proved the step from the problem's hypotheses and the earlier "
        "steps. *Counterexample Found* / *False* means Lean proved the step does not follow. "
        "*Undecided* means the machine could not settle it: it does not mean the step is wrong.",
        "",
    ]
    return "\n".join(lines)


def _overall(report: dict) -> str:
    if report.get("proof_verified"):
        return "Lean verified the whole proof."
    if report.get("verified_assuming"):
        assumed = ", ".join(report.get("assumptions") or [])
        return f"Lean verified every step, assuming {assumed} (the WLOG itself was not checked)."
    wrong = [s["number"] for s in report["steps"] if s["verdict"] == "ERROR_FOUND"]
    if wrong:
        return f"Lean found an error in step {wrong[0]}."
    return "Not fully verified: Lean could not decide every step."


def _cell(text: str) -> str:
    """Keep a table cell on one line and stop a | from splitting it."""
    return _one_line(text).replace("|", "\\|")


def _one_line(text: str) -> str:
    return " ".join(text.split())
