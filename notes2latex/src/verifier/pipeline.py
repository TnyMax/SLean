"""The Lean stages, wired together.

1. ``formalize_problem``: LLM proposes the theorem statement; Lean checks it is well-formed;
   on errors the LLM gets Lean's messages and tries again. The student confirms the result.
2. ``verify_solution``: for the confirmed steps,
   a. the LLM translates them all at once;
   b. a fast type-check run finds translations that aren't valid Lean, and only those are
      sent back for repair (at most REPAIR_ATTEMPTS times; then they count as untranslated);
   c. the proof file and the refutation file run in parallel;
   d. for steps still undecided, LLM-proposed values and ``plausible``'s finds are tested
      as counterexamples, again by Lean;
   e. the verdicts become the report.
3. ``reverify_from``: the same, but reuses the translations and verdicts of the steps
   before the one the student edited.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from agent.config import AgentConfig
from agent.utils.steps import Step
from core.logger import get_logger
from verifier.formalize import (
    formalize_statement,
    formalize_steps,
    propose_counterexamples,
    repair_steps,
)
from verifier.lean_runner import default_workers, run_lean, run_lean_files
from verifier.lean_source import (
    CONCLUSION,
    FOLLOWS,
    PROBLEM,
    REFUTES,
    UnsafeLeanError,
    build_counterexample_file,
    build_shadow_file,
    build_statement_check,
    build_typecheck_file,
    build_verification_file,
    check_statement,
    witness_values,
)
from verifier.models import (
    FormalStatement,
    FormalStep,
    Report,
    StatementCheck,
    Stage,
    StepReport,
    Verdict,
    formal_step_from_dict,
    step_report_from_dict,
)
from verifier.verdicts import (
    Outcome,
    all_steps_proved,
    judge_conclusion,
    judge_step,
    read_outcomes,
    shadow_candidates,
    typecheck_errors,
    whole_proof_verified,
)

logger = get_logger(__name__)

STATEMENT_ATTEMPTS = 3
REPAIR_ATTEMPTS = 2  # LLM repairs of translations that are not valid Lean

StageCallback = Callable[[dict[int, Stage]], Awaitable[None]]


@dataclass
class LeanSettings:
    project_dir: Path  # the Lake project with Mathlib, e.g. SLean\lean_verifier
    timeout: float  # seconds for one Lean run
    work_dir: Path  # where this job's .lean files are written
    workers: int = field(default_factory=default_workers)  # Lean processes at once


async def lean_check_statement(statement: FormalStatement, lean: LeanSettings) -> StatementCheck:
    """Ask Lean whether *statement* is a well-formed theorem (its proof is just ``sorry``)."""
    try:
        statement = check_statement(statement)
    except UnsafeLeanError as exc:
        return StatementCheck(statement, compiles=False, errors=[str(exc)])

    run = await run_lean(
        build_statement_check(statement),
        lean.work_dir / "statement.lean",
        lean.project_dir,
        lean.timeout,
    )
    errors = [m.text for m in run.messages if m.severity == "error"]
    if run.timed_out:
        errors.append("Lean timed out while checking the statement.")
    return StatementCheck(statement, compiles=not errors, errors=errors)


async def formalize_problem(
    problem: str, config: AgentConfig, lean: LeanSettings
) -> StatementCheck:
    check: StatementCheck | None = None
    for _ in range(STATEMENT_ATTEMPTS):
        statement = await formalize_statement(problem, config, previous=check)
        check = await lean_check_statement(statement, lean)
        if check.compiles:
            break
    return check  # possibly still failing: the student can edit it on the next screen


async def verify_solution(
    statement: FormalStatement,
    steps: list[Step],
    config: AgentConfig,
    lean: LeanSettings,
    on_stage: StageCallback | None = None,
) -> Report:
    return await _verify(statement, steps, config, lean, on_stage, earlier=[], earlier_reports=[])


async def reverify_from(
    statement: FormalStatement,
    steps: list[Step],
    previous: dict,
    from_step: int,
    config: AgentConfig,
    lean: LeanSettings,
    on_stage: StageCallback | None = None,
) -> Report:
    """Check steps *from_step* onwards again; earlier steps keep their translation and verdict.

    Reusing them is safe because a step's verdict depends only on the problem and the steps
    *before* it, and those have not changed.
    """
    earlier = [
        formal_step_from_dict(f)
        for f in previous.get("formal_steps", [])
        if f["number"] < from_step
    ]
    reports = [step_report_from_dict(r) for r in previous["steps"] if r["number"] < from_step]
    return await _verify(statement, steps, config, lean, on_stage, earlier, reports)


async def _verify(
    statement: FormalStatement,
    steps: list[Step],
    config: AgentConfig,
    lean: LeanSettings,
    on_stage: StageCallback | None,
    earlier: list[FormalStep],
    earlier_reports: list[StepReport],
) -> Report:
    done = {f.number for f in earlier}
    todo = [s for s in steps if s.number not in done]
    numbers = {s.number for s in todo}
    stages = _Stages(on_stage)
    await stages.set(numbers, Stage.FORMALIZING)

    # a + b. Translate, then make sure every translation is valid Lean.
    new = await formalize_steps(statement, todo, config, earlier=earlier)
    formal = await _repair_invalid(statement, steps, [*earlier, *new], numbers, config, lean)
    claims = {f.number for f in formal if f.number in numbers and f.kind == "claim"}
    await stages.set(numbers - claims, Stage.DONE)
    await stages.set(claims, Stage.PROVING)

    # c. Proofs and refutations are independent, so they run in parallel.
    forward_parts = {FOLLOWS, CONCLUSION} | ({PROBLEM} if not earlier else set())
    forward = build_verification_file(statement, formal, frozenset(forward_parts), claims)
    refute = build_verification_file(statement, formal, frozenset({REFUTES}), claims)
    runs = await run_lean_files(
        [
            (forward.source, lean.work_dir / "verify.lean"),
            (refute.source, lean.work_dir / "refute.lean"),
        ],  # fmt: skip
        lean.project_dir,
        lean.timeout,
        lean.workers,
    )
    outcomes = {**read_outcomes(forward, runs[0]), **read_outcomes(refute, runs[1])}
    timed_out = any(run.timed_out for run in runs)
    values = _initial_counterexamples(statement, formal)
    by_number = {f.number: f for f in formal}

    def judge(number: int) -> StepReport:
        return judge_step(by_number[number], outcomes, timed_out, values)

    reports = {n: judge(n) for n in numbers}

    # d. Look for counterexamples to the steps Lean could neither prove nor refute.
    undecided = {
        n
        for n in claims
        if reports[n].verdict == Verdict.UNDECIDED
        and not (outcomes.get(f"step_{n}") or Outcome(False, None, None)).header_error
    }
    if undecided:
        await stages.set(undecided, Stage.COUNTEREXAMPLES)
        more_outcomes, more_values = await _falsify(statement, formal, undecided, config, lean)
        outcomes.update(more_outcomes)
        values.update(more_values)
        reports.update({n: judge(n) for n in undecided})
    await stages.set(numbers, Stage.DONE)

    # e. The report.
    step_reports = [*earlier_reports, *(reports[n] for n in sorted(numbers))]
    conclusion = judge_conclusion(outcomes)
    problem = outcomes.get("problem")
    assumptions = [prop for f in formal for prop in f.assumes]
    return Report(
        statement=statement,
        steps=step_reports,
        conclusion=conclusion,
        proof_verified=whole_proof_verified(formal, step_reports, conclusion)
        and (problem is None or problem.proved),
        lean_source=build_verification_file(statement, formal).source,
        formal_steps=formal,
        assumptions=assumptions,
        verified_assuming=bool(assumptions) and all_steps_proved(formal, step_reports, conclusion),
    )


async def _repair_invalid(
    statement: FormalStatement,
    steps: list[Step],
    formal: list[FormalStep],
    numbers: set[int],
    config: AgentConfig,
    lean: LeanSettings,
) -> list[FormalStep]:
    """Fix translations Lean can't read (only those, only in *numbers*); give up after a while.

    A translation that is still invalid becomes a "failed" step: it is reported as
    untranslated, and it is left out of every later step's hypotheses.
    """
    bad: dict[int, str] = {}
    for attempt in range(REPAIR_ATTEMPTS + 1):
        check = build_typecheck_file(statement, formal)
        if not check.declarations:
            return formal
        run = await run_lean(
            check.source, lean.work_dir / "typecheck.lean", lean.project_dir, lean.timeout
        )
        bad = {n: error for n, error in typecheck_errors(check, run).items() if n in numbers}
        if not bad or attempt == REPAIR_ATTEMPTS:
            break
        logger.info("Repairing translations of steps %s", sorted(bad))
        formal = await repair_steps(statement, steps, formal, bad, config)

    return [
        FormalStep(f.number, "failed", note=_first_line(bad[f.number])) if f.number in bad else f
        for f in formal
    ]


async def _falsify(
    statement: FormalStatement,
    formal: list[FormalStep],
    numbers: set[int],
    config: AgentConfig,
    lean: LeanSettings,
) -> tuple[dict[str, Outcome], dict[str, dict[str, str]]]:
    """Collect counterexample candidates from the LLM and from ``plausible`` (in parallel),
    then let Lean check every candidate in one file."""
    shadow = build_shadow_file(statement, formal, numbers)

    async def from_llm() -> dict[int, list[dict]]:
        try:
            return await propose_counterexamples(statement, formal, numbers, config)
        except Exception:  # no candidates is a safe outcome: the step stays UNDECIDED
            logger.exception("Counterexample proposal failed")
            return {}

    async def from_plausible() -> dict[int, list[dict]]:
        if shadow is None:
            return {}
        run = await run_lean(
            shadow.source, lean.work_dir / "shadow.lean", lean.project_dir, lean.timeout
        )
        return shadow_candidates(shadow, run, statement.binders)

    proposed, found = await asyncio.gather(from_llm(), from_plausible())
    candidates: dict[int, list[dict]] = {}
    for number in numbers:
        unique = []
        for values in [*proposed.get(number, []), *found.get(number, [])]:
            if values not in unique:
                unique.append(values)
        if unique:
            candidates[number] = unique
    if not candidates:
        return {}, {}

    lean_file, values_by_name = build_counterexample_file(statement, formal, candidates)
    if not lean_file.declarations:
        return {}, {}
    run = await run_lean(
        lean_file.source, lean.work_dir / "counterexamples.lean", lean.project_dir, lean.timeout
    )
    return read_outcomes(lean_file, run), values_by_name


def _initial_counterexamples(
    statement: FormalStatement, formal: list[FormalStep]
) -> dict[str, dict[str, str]]:
    """The values each ``step_k_refuted`` theorem plugs in (from the first translation)."""
    values = {}
    for f in formal:
        if f.kind == "claim" and f.counterexample:
            if used := witness_values(statement.binders, f.counterexample):
                values[f"step_{f.number}_refuted"] = used
    return values


class _Stages:
    """Remembers each step's stage and reports every change to the callback."""

    def __init__(self, callback: StageCallback | None) -> None:
        self._callback = callback
        self._stages: dict[int, Stage] = {}

    async def set(self, numbers: set[int], stage: Stage) -> None:
        if not numbers:
            return
        self._stages.update({n: stage for n in numbers})
        if self._callback is not None:
            await self._callback(dict(self._stages))


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else "unknown error"
