"""API for the Lean stages: formalize the problem, confirm it, verify the steps, read the report.

Job lifecycle after the student confirms the steps:
  confirmed → formalizing → awaiting_statement → (student confirms) → verifying → completed

Lean-stage failures are recoverable: the job steps back to the last human gate, with the
error in ``error_message``, instead of ending as ``failed``.
"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel.ext.asyncio.session import AsyncSession

from agent.config import AgentConfig
from agent.utils.steps import CONFIRMED_STEPS_FILENAME, Step, load_steps
from api.v1.agent.models import (
    ConfirmStatementRequest,
    ConvertRequest,
    JobResponse,
    ReportResponse,
    StatementResponse,
)
from api.v1.agent.routes import _build_job_response, _get_job_dir
from core.config import get_settings
from core.logger import get_logger
from db.engine import engine, get_session
from db.models import Job, JobStatus
from db.repository import JobRepository
from verifier.lean_runner import LeanUnavailableError
from verifier.models import (
    REPORT_FILENAME,
    STATEMENT_FILENAME,
    FormalStatement,
    StatementCheck,
    load_report,
    load_statement,
    save_report,
    save_statement,
)
from verifier.pipeline import (
    LeanSettings,
    formalize_problem,
    lean_check_statement,
    verify_solution,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/jobs", tags=["verification"])


@router.post("/{job_id}/statement/formalize", response_model=JobResponse)
async def start_formalization(
    job_id: str,
    body: ConvertRequest,
    session: AsyncSession = Depends(get_session),
) -> JobResponse:
    """Start translating the locked problem text into a Lean theorem (runs in the background)."""
    repo = JobRepository(session)
    job = await _require(repo, job_id)
    if job.status not in (JobStatus.CONFIRMED, JobStatus.AWAITING_STATEMENT):
        raise HTTPException(409, f"Job is '{job.status.value}'; confirm the steps first")

    problem = job.problem_statement
    if not problem.strip():  # e.g. a job created before the problem box existed
        raise HTTPException(400, "This job has no official problem statement to formalize")
    await repo.set_status(job_id, JobStatus.FORMALIZING)
    asyncio.create_task(_formalize(job_id, problem, _agent_config(body, job_id)))
    return _build_job_response(await repo.get(job_id))


@router.get("/{job_id}/statement", response_model=StatementResponse)
async def get_statement(job_id: str) -> StatementResponse:
    check = load_statement(_output_dir(job_id) / STATEMENT_FILENAME)
    if check is None:
        raise HTTPException(404, "No Lean statement yet")
    return _statement_response(check)


@router.post("/{job_id}/statement/confirm", response_model=StatementResponse)
async def confirm_statement(
    job_id: str,
    body: ConfirmStatementRequest,
    session: AsyncSession = Depends(get_session),
) -> StatementResponse:
    """The second human gate: lock the Lean statement, then verify the steps against it."""
    repo = JobRepository(session)
    job = await _require(repo, job_id)
    if job.status != JobStatus.AWAITING_STATEMENT:
        raise HTTPException(409, f"Job is '{job.status.value}', not awaiting a statement")

    statement = FormalStatement(binders=body.binders.strip(), goal=body.goal.strip())
    saved = load_statement(_output_dir(job_id) / STATEMENT_FILENAME)

    # Lean re-checks the statement only if the student changed it (or it never compiled).
    if not (saved and saved.compiles and saved.statement == statement):
        try:
            check = await lean_check_statement(statement, _lean_settings(job_id))
        except LeanUnavailableError as exc:
            raise HTTPException(503, str(exc)) from exc
        save_statement(_output_dir(job_id) / STATEMENT_FILENAME, check)
        if not check.compiles:
            raise HTTPException(422, "Lean rejected the statement: " + check.errors[0])

    locked = StatementCheck(statement, compiles=True, locked=True)
    save_statement(_output_dir(job_id) / STATEMENT_FILENAME, locked)
    steps = load_steps(_output_dir(job_id) / CONFIRMED_STEPS_FILENAME)

    await repo.set_status(job_id, JobStatus.VERIFYING)
    asyncio.create_task(_verify(job_id, statement, steps, _agent_config(body.config, job_id)))
    return _statement_response(locked)


@router.get("/{job_id}/report", response_model=ReportResponse)
async def get_report(job_id: str) -> ReportResponse:
    report = load_report(_output_dir(job_id) / REPORT_FILENAME)
    if report is None:
        raise HTTPException(404, "No verification report yet")
    return ReportResponse.model_validate(report)


# ---------------------------------------------------------------------------
# Background tasks
# ---------------------------------------------------------------------------


async def _formalize(job_id: str, problem: str, config: AgentConfig) -> None:
    try:
        check = await formalize_problem(problem, config, _lean_settings(job_id))
        save_statement(_output_dir(job_id) / STATEMENT_FILENAME, check)
        await _set_status(job_id, JobStatus.AWAITING_STATEMENT)
    except Exception as exc:
        logger.exception("Formalization failed for job %s", job_id)
        await _set_status(job_id, JobStatus.CONFIRMED, f"Translating the problem failed: {exc}")


async def _verify(
    job_id: str, statement: FormalStatement, steps: list[Step], config: AgentConfig
) -> None:
    try:
        report = await verify_solution(statement, steps, config, _lean_settings(job_id))
        save_report(_output_dir(job_id) / REPORT_FILENAME, report)
        await _set_status(job_id, JobStatus.COMPLETED)
    except Exception as exc:
        logger.exception("Verification failed for job %s", job_id)
        await _set_status(job_id, JobStatus.AWAITING_STATEMENT, f"Verification failed: {exc}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _require(repo: JobRepository, job_id: str) -> Job:
    job = await repo.get(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


async def _set_status(job_id: str, status: JobStatus, error: str | None = None) -> None:
    async with AsyncSession(engine) as session:
        await JobRepository(session).set_status(job_id, status, error)


def _output_dir(job_id: str) -> Path:
    return _get_job_dir(job_id) / "output"


def _lean_settings(job_id: str) -> LeanSettings:
    settings = get_settings()
    return LeanSettings(
        project_dir=settings.lean_project_dir,
        timeout=settings.lean_timeout,
        work_dir=_output_dir(job_id) / "lean",
    )


def _agent_config(req: ConvertRequest, job_id: str) -> AgentConfig:
    return AgentConfig.from_settings(
        get_settings(), model=req.model, api_key=req.api_key, output_dir=_output_dir(job_id)
    )


def _statement_response(check: StatementCheck) -> StatementResponse:
    return StatementResponse(
        binders=check.statement.binders,
        goal=check.statement.goal,
        signature=check.statement.signature(),
        compiles=check.compiles,
        errors=check.errors,
        locked=check.locked,
    )
