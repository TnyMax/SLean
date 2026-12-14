"""The two Lean stages, wired together.

1. ``formalize_problem``: LLM proposes the theorem statement; Lean checks it is well-formed;
   on errors the LLM gets Lean's messages and tries again. The student confirms the result.
2. ``verify_solution``: LLM translates each confirmed step; one Lean run checks them all;
   steps whose *statement* Lean rejected get one retranslation; then we write the report.
"""

from dataclasses import dataclass
from pathlib import Path

from agent.config import AgentConfig
from agent.utils.steps import Step
from verifier.formalize import formalize_statement, formalize_steps
from verifier.lean_runner import run_lean
from verifier.lean_source import (
    UnsafeLeanError,
    build_statement_check,
    build_verification_file,
    check_statement,
)
from verifier.models import FormalStatement, Report, StatementCheck
from verifier.verdicts import judge_conclusion, judge_step, read_outcomes

STATEMENT_ATTEMPTS = 3
STEP_ATTEMPTS = 2


@dataclass
class LeanSettings:
    project_dir: Path  # the Lake project with Mathlib, e.g. SLean\lean_verifier
    timeout: float  # seconds for one Lean run
    work_dir: Path  # where this job's .lean files are written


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
    statement: FormalStatement, steps: list[Step], config: AgentConfig, lean: LeanSettings
) -> Report:
    feedback = None
    for attempt in range(STEP_ATTEMPTS):
        formal_steps = await formalize_steps(statement, steps, config, feedback)
        lean_file = build_verification_file(statement, formal_steps)
        run = await run_lean(
            lean_file.source, lean.work_dir / "verify.lean", lean.project_dir, lean.timeout
        )
        outcomes = read_outcomes(lean_file, run)

        feedback = [
            {"number": s.number, "prop": s.prop, "error": outcome.header_error}
            for s in formal_steps
            if (outcome := outcomes.get(f"step_{s.number}")) and outcome.header_error
        ]
        if not feedback or attempt == STEP_ATTEMPTS - 1:
            break

    return Report(
        statement=statement,
        steps=[judge_step(s, outcomes, run.timed_out) for s in formal_steps],
        conclusion=judge_conclusion(outcomes),
        proof_verified=outcomes["problem"].proved,
        lean_source=lean_file.source,
    )
