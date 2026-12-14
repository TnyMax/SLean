"""Turn Lean's messages into one verdict per step.

The rule for "Lean proved X" is strict and the same everywhere: no error inside X's lines,
and ``#print axioms X`` lists only Lean's three standard axioms (a failed or ``sorry``
proof shows up as ``sorryAx``). Anything we can't read counts as not proved, so a parsing
problem can only ever produce UNDECIDED, never a false VERIFIED or a false ERROR_FOUND.
"""

import re
from dataclasses import dataclass

from verifier.lean_runner import LeanMessage, LeanRun
from verifier.lean_source import STANDARD_AXIOMS, Declaration, LeanFile, parse_counterexample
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


def typecheck_errors(lean_file: LeanFile, run: LeanRun) -> dict[int, str]:
    """Step number -> Lean's error, for translations that are not valid Lean.

    Any error in a type-check declaration counts (its proof is just ``sorry``, so an error
    can only come from the statement). If Lean timed out, nothing could be read, so every
    step is reported rather than silently passed.
    """
    bad = {}
    for d in lean_file.declarations:
        errors = [m.text for m in run.messages if m.severity == "error" and _inside(m, d)]
        if errors:
            bad[d.step] = errors[0]
        elif run.timed_out:
            bad[d.step] = "Lean timed out while reading this translation."
    return bad


def shadow_candidates(lean_file: LeanFile, run: LeanRun, binders: str) -> dict[int, list[dict]]:
    """Step number -> counterexamples ``plausible`` printed (candidates only, not verdicts)."""
    found: dict[int, list[dict]] = {}
    for d in lean_file.declarations:
        for m in run.messages:
            if m.severity == "error" and _inside(m, d):
                if values := parse_counterexample(m.text, binders):
                    found.setdefault(d.step, []).append(values)
                    break
    return found


def judge_step(
    step: FormalStep,
    outcomes: dict[str, Outcome],
    timed_out: bool,
    values: dict[str, dict[str, str]] | None = None,
) -> StepReport:
    """*values* maps each refutation theorem's name to the counterexample it plugs in."""
    if step.kind == "failed":
        return StepReport(
            step.number, Verdict.UNDECIDED, f"Could not translate this step into Lean: {step.note}"
        )
    if step.kind == "wlog":
        assumed = ", ".join(step.assumes)
        return StepReport(
            step.number,
            Verdict.UNDECIDED,
            f"Assumed without proof: {assumed}. Later steps use this as a hypothesis; "
            "Lean did not check that it loses no generality.",
            " ∧ ".join(step.assumes),
            assumes=step.assumes,
        )
    if step.kind != "claim":
        return StepReport(step.number, Verdict.UNDECIDED, f"Nothing to check: {step.note}")

    follows = outcomes.get(f"step_{step.number}")
    earlier = "the problem's hypotheses and the earlier steps"

    if follows and follows.header_error:
        return StepReport(
            step.number,
            Verdict.UNDECIDED,
            f"Could not translate this step into Lean: {_first_line(follows.header_error)}",
            step.prop,
        )
    if follows and follows.proved:
        under = f" (assuming {', '.join(step.assumes)})" if step.assumes else ""
        return StepReport(
            step.number,
            Verdict.VERIFIED,
            f"Lean proved this from {earlier}{under}.",
            step.prop,
            assumes=step.assumes,
        )
    if refutation := _proved_refutation(step.number, outcomes):
        counterexample = (values or {}).get(refutation, {})  # shown separately in the UI
        how = " Lean checked these values:" if counterexample else ""
        return StepReport(
            step.number,
            Verdict.ERROR_FOUND,
            f"This does not follow from {earlier}.{how}",
            step.prop,
            counterexample,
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


def all_steps_proved(
    steps: list[FormalStep], reports: list[StepReport], conclusion: StepReport
) -> bool:
    """True if every claim was proved and so was the conclusion (WLOG steps aside).

    Together these are a complete proof: each claim follows from the earlier ones, and the
    goal follows from all of them. A step whose translation failed counts against it,
    because then part of the student's argument was never checked.
    """
    by_number = {r.number: r for r in reports}
    for step in steps:
        if step.kind == "failed":
            return False
        if step.kind == "claim" and by_number[step.number].verdict != Verdict.VERIFIED:
            return False
    return conclusion.verdict == Verdict.VERIFIED


def whole_proof_verified(
    steps: list[FormalStep], reports: list[StepReport], conclusion: StepReport
) -> bool:
    """All steps proved and nothing assumed: the student's proof is complete."""
    return all_steps_proved(steps, reports, conclusion) and not any(s.assumes for s in steps)


def _proved_refutation(number: int, outcomes: dict[str, Outcome]) -> str | None:
    """Name of a proved refutation of step *number* (the first one, if several)."""
    prefixes = (f"step_{number}_refuted", f"step_{number}_cex_")
    return next(
        (name for name, o in outcomes.items() if o.proved and name.startswith(prefixes)), None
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
