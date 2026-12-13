"""Turn Lean's messages into one verdict per step.

The rule for "Lean proved X" is strict and the same everywhere: no error inside X's lines,
and ``#print axioms X`` lists only Lean's three standard axioms (a failed or ``sorry``
proof shows up as ``sorryAx``). Anything we can't read counts as not proved, so a parsing
problem can only ever produce UNDECIDED, never a false VERIFIED.
"""

import re
from dataclasses import dataclass

from verifier.lean_runner import LeanMessage, LeanRun
from verifier.lean_source import STANDARD_AXIOMS, Declaration, LeanFile
from verifier.models import FormalStep, StepReport, Verdict

_DEPENDS_RE = re.compile(r"'([^']+)' depends on axioms: \[([^\]]*)\]")
_NO_AXIOMS_RE = re.compile(r"'([^']+)' does not depend on any axioms")


@dataclass
class Outcome:
    proved: bool
    header_error: str | None  # Lean rejected the statement itself (bad translation)
    first_error: str | None


def read_outcomes(lean_file: LeanFile, run: LeanRun) -> dict[str, Outcome]:
    """What happened to each declaration in *lean_file*."""
    axioms = _axioms_by_name(run.messages)
    outcomes = {}
    for d in lean_file.declarations:
        errors = [m for m in run.messages if m.severity == "error" and _inside(m, d)]
        header = next((m.text for m in errors if m.line == d.header_line), None)
        used = axioms.get(d.name)
        outcomes[d.name] = Outcome(
            proved=not errors and used is not None and used <= STANDARD_AXIOMS,
            header_error=header,
            first_error=errors[0].text if errors else None,
        )
    return outcomes


def judge_step(step: FormalStep, outcomes: dict[str, Outcome], timed_out: bool) -> StepReport:
    if step.kind != "claim":
        return StepReport(step.number, Verdict.UNDECIDED, f"Nothing to check: {step.note}")

    follows = outcomes.get(f"step_{step.number}")
    refuted = outcomes.get(f"step_{step.number}_refuted")
    earlier = "the problem's hypotheses and the earlier steps"

    if follows and follows.header_error:
        return StepReport(
            step.number,
            Verdict.UNDECIDED,
            f"Could not translate this step into Lean: {_first_line(follows.header_error)}",
            step.prop,
        )
    if follows and follows.proved:
        return StepReport(
            step.number, Verdict.VERIFIED, f"Lean proved this from {earlier}.", step.prop
        )
    if refuted and refuted.proved:
        values = ", ".join(f"{name} = {value}" for name, value in step.counterexample.items())
        where = f" Counterexample: {values}." if values else ""
        return StepReport(
            step.number,
            Verdict.ERROR_FOUND,
            f"This does not follow from {earlier}.{where}",
            step.prop,
        )
    reason = (
        "Lean ran out of time before deciding this step."
        if timed_out and follows is not None and follows.first_error is None
        else "Lean found neither a proof nor a counterexample."
    )
    return StepReport(step.number, Verdict.UNDECIDED, reason, step.prop)


def judge_conclusion(outcomes: dict[str, Outcome]) -> StepReport:
    conclusion = outcomes.get("conclusion")
    if conclusion and conclusion.proved:
        return StepReport(0, Verdict.VERIFIED, "Your steps reach the official statement.")
    return StepReport(
        0, Verdict.UNDECIDED, "Lean could not derive the official statement from your steps."
    )


def _inside(message: LeanMessage, d: Declaration) -> bool:
    return d.header_line <= message.line <= d.last_line


def _axioms_by_name(messages: list[LeanMessage]) -> dict[str, set[str]]:
    """Read the ``#print axioms`` output: declaration name -> axioms it uses."""
    found: dict[str, set[str]] = {}
    for m in messages:
        if match := _DEPENDS_RE.search(m.text):
            found[match.group(1)] = {a.strip() for a in match.group(2).split(",") if a.strip()}
        elif match := _NO_AXIOMS_RE.search(m.text):
            found[match.group(1)] = set()
    return found


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else "unknown error"
