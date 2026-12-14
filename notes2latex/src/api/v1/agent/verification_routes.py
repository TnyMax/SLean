"""API for the Lean stages: formalize the problem, confirm it, verify the steps, read the report.

Job lifecycle after the student confirms the steps:
  confirmed → formalizing → awaiting_statement → (student confirms) → verifying → completed
and, if the student edits a step afterwards ("Re-verify from here"):
  completed → verifying → completed

While verifying, each step's stage is written to ``verification_progress.json`` so the UI
can show it live. The report can be downloaded as a ``.lean`` file or as Markdown.

Lean-stage failures are recoverable: the job steps back to the last human gate, with the
error in ``error_message``, instead of ending as ``failed``.
"""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy import update
from sqlmodel.ext.asyncio.session import AsyncSession

from agent.config import AgentConfig
from agent.utils.steps import CONFIRMED_STEPS_FILENAME, Step, load_steps, save_steps
from api.v1.agent.models import (
    ConfirmStatementRequest,
    ConvertRequest,
    JobResponse,
    ProgressResponse,
    ReportResponse,
    ReverifyRequest,
    StatementResponse,
)
from api.v1.agent.routes import _build_job_response, _get_job_dir
from core.config import get_settings
from core.logger import get_logger
from db.engine import engine, get_session
from db.models import Job, JobStatus
from db.repository import JobRepository
from verifier import speculation
from verifier.lean_runner import LeanUnavailableError, default_workers
from verifier.markdown_report import report_to_markdown
from verifier.models import (
    PROGRESS_FILENAME,
    REPORT_FILENAME,
    STATEMENT_FILENAME,
    FormalStatement,
    Stage,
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
    reverify_from,
    verify_solution,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/jobs", tags=["verification"])

STEP_EDITS_FILENAME = "step_edits.json"  # every edit made after confirmation, for the record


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
    speculation.discard(job_id)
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

    if saved and saved.statement != statement:
        speculation.discard(job_id)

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
    _clear_progress(job_id)
    asyncio.create_task(_verify(job_id, statement, steps, _agent_config(body.config, job_id)))
    return _statement_response(locked)


@router.post("/{job_id}/reverify-all", response_model=JobResponse)
async def reverify_all(
    job_id: str,
    body: ConvertRequest,
    session: AsyncSession = Depends(get_session),
) -> JobResponse:
    """Start from the stored text and latest confirmed edits, without OCR or old verdicts."""
    repo = JobRepository(session)
    job = await _require(repo, job_id)
    if job.status != JobStatus.COMPLETED:
        raise HTTPException(409, "Wait for the current run to finish")
    problem = job.problem_statement
    path = _output_dir(job_id) / CONFIRMED_STEPS_FILENAME
    if not problem.strip() or not path.is_file() or not (steps := load_steps(path)):
        raise HTTPException(400, "A saved problem and confirmed steps are required")
    config = _agent_config(body, job_id)
    # Reserve the job before touching any files, even for requests from different tabs.
    result = await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == JobStatus.COMPLETED)
        .values(status=JobStatus.FORMALIZING, error_message=None)
    )
    if result.rowcount != 1:
        raise HTTPException(409, "Another run has already started")
    await session.commit()
    asyncio.create_task(_reverify_all(job_id, problem, steps, config))
    return _build_job_response(await repo.get(job_id))


async def _reverify_all(job_id: str, problem: str, steps: list[Step], config: AgentConfig) -> None:
    output = _output_dir(job_id)
    try:
        speculation.discard(job_id)
        lean = _lean_settings(job_id)
        _clear_progress(job_id)
        for path in lean.work_dir.glob("*.lean"):
            path.unlink()
        (output / REPORT_FILENAME).unlink(missing_ok=True)
        (output / STATEMENT_FILENAME).unlink(missing_ok=True)
        check = await formalize_problem(problem, config, lean)
        check.locked = check.compiles
        save_statement(output / STATEMENT_FILENAME, check)
        if not check.compiles:
            await _set_status(
                job_id, JobStatus.AWAITING_STATEMENT, "Lean rejected the new statement"
            )
            return
        await _set_status(job_id, JobStatus.VERIFYING)
        await _verify(job_id, check.statement, steps, config)
    except Exception as exc:
        logger.exception("Full re-verification failed for job %s", job_id)
        await _set_status(job_id, JobStatus.CONFIRMED, f"Re-verification failed: {exc}")


@router.post("/{job_id}/reverify", response_model=JobResponse)
async def reverify(
    job_id: str,
    body: ReverifyRequest,
    session: AsyncSession = Depends(get_session),
) -> JobResponse:
    """Replace one step's LaTeX, then verify it and every later step again.

    Earlier steps keep their translation and verdict. The edit is logged in
    ``step_edits.json``, so what the student first confirmed is never lost.
    """
    repo = JobRepository(session)
    job = await _require(repo, job_id)
    if job.status != JobStatus.COMPLETED:
        raise HTTPException(409, f"Job is '{job.status.value}'; wait for the report first")
    report = load_report(_output_dir(job_id) / REPORT_FILENAME)
    statement = load_statement(_output_dir(job_id) / STATEMENT_FILENAME)
    if report is None or statement is None:
        raise HTTPException(409, "This job has no verification report to update")

    steps_path = _output_dir(job_id) / CONFIRMED_STEPS_FILENAME
    steps = load_steps(steps_path)
    target = next((s for s in steps if s.number == body.from_step), None)
    if target is None:
        raise HTTPException(400, f"There is no step {body.from_step}")
    if not body.latex.strip():
        raise HTTPException(400, "The step is empty")

    _log_edit(job_id, target.number, target.latex, body.latex.strip())
    target.latex = body.latex.strip()
    save_steps(steps_path, steps)

    await repo.set_status(job_id, JobStatus.VERIFYING)
    _clear_progress(job_id)
    config = _agent_config(body.config, job_id)
    asyncio.create_task(
        _reverify(job_id, statement.statement, steps, report, body.from_step, config)
    )
    return _build_job_response(await repo.get(job_id))


@router.get("/{job_id}/verification/progress", response_model=ProgressResponse)
async def get_progress(job_id: str) -> ProgressResponse:
    path = _output_dir(job_id) / PROGRESS_FILENAME
    if not path.exists():
        return ProgressResponse(stages={})
    return ProgressResponse.model_validate_json(path.read_text(encoding="utf-8"))


@router.get("/{job_id}/report", response_model=ReportResponse)
async def get_report(job_id: str) -> ReportResponse:
    return ReportResponse.model_validate(_require_report(job_id))


@router.get("/{job_id}/report/lean", response_class=PlainTextResponse)
async def download_lean(job_id: str) -> PlainTextResponse:
    """The standalone .lean file: save it in lean_verifier and open it in VS Code."""
    report = _require_report(job_id)
    return _attachment(report["lean_source"], f"slean_{job_id}.lean", "text/plain")


@router.get("/{job_id}/report/markdown", response_class=PlainTextResponse)
async def download_markdown(
    job_id: str, session: AsyncSession = Depends(get_session)
) -> PlainTextResponse:
    report = _require_report(job_id)
    job = await _require(JobRepository(session), job_id)
    steps = load_steps(_output_dir(job_id) / CONFIRMED_STEPS_FILENAME)
    text = report_to_markdown(report, steps, job.problem_statement, job_id)
    return _attachment(text, f"slean_{job_id}_report.md", "text/markdown")


# ---------------------------------------------------------------------------
# Background tasks
# ---------------------------------------------------------------------------


async def _formalize(job_id: str, problem: str, config: AgentConfig) -> None:
    try:
        check = await formalize_problem(problem, config, _lean_settings(job_id))
        save_statement(_output_dir(job_id) / STATEMENT_FILENAME, check)
        path = _output_dir(job_id) / CONFIRMED_STEPS_FILENAME
        if check.compiles and path.is_file():
            speculation.start(job_id, check.statement, load_steps(path), config)
        await _set_status(job_id, JobStatus.AWAITING_STATEMENT)
    except Exception as exc:
        logger.exception("Formalization failed for job %s", job_id)
        await _set_status(job_id, JobStatus.CONFIRMED, f"Translating the problem failed: {exc}")


async def _verify(
    job_id: str, statement: FormalStatement, steps: list[Step], config: AgentConfig
) -> None:
    try:
        translated = await speculation.take(job_id, statement, steps, config)
        report = await verify_solution(
            statement, steps, config, _lean_settings(job_id), _progress_writer(job_id), translated
        )
        save_report(_output_dir(job_id) / REPORT_FILENAME, report)
        await _set_status(job_id, JobStatus.COMPLETED)
    except Exception as exc:
        logger.exception("Verification failed for job %s", job_id)
        await _set_status(job_id, JobStatus.AWAITING_STATEMENT, f"Verification failed: {exc}")


async def _reverify(
    job_id: str,
    statement: FormalStatement,
    steps: list[Step],
    previous: dict,
    from_step: int,
    config: AgentConfig,
) -> None:
    try:
        report = await reverify_from(
            statement, steps, previous, from_step, config, _lean_settings(job_id),
            _progress_writer(job_id),
        )  # fmt: skip
        save_report(_output_dir(job_id) / REPORT_FILENAME, report)
        await _set_status(job_id, JobStatus.COMPLETED)
    except Exception as exc:
        # The old report stays; the student sees the error and can try again.
        logger.exception("Re-verification failed for job %s", job_id)
        await _set_status(job_id, JobStatus.COMPLETED, f"Re-verification failed: {exc}")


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
        workers=settings.lean_workers or default_workers(),
    )


def _require_report(job_id: str) -> dict:
    report = load_report(_output_dir(job_id) / REPORT_FILENAME)
    if report is None:
        raise HTTPException(404, "No verification report yet")
    return report


def _progress_writer(job_id: str):
    """A stage callback for the pipeline that saves the stages for GET .../progress."""
    path = _output_dir(job_id) / PROGRESS_FILENAME

    async def write(stages: dict[int, Stage]) -> None:
        payload = {"stages": {str(n): stage.value for n, stage in sorted(stages.items())}}
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload), encoding="utf-8")
        temp.replace(path)

    return write


def _clear_progress(job_id: str) -> None:
    (_output_dir(job_id) / PROGRESS_FILENAME).unlink(missing_ok=True)


def _log_edit(job_id: str, number: int, before: str, after: str) -> None:
    path = _output_dir(job_id) / STEP_EDITS_FILENAME
    edits = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    edits.append(
        {
            "step": number,
            "before": before,
            "after": after,
            "at": datetime.now(timezone.utc).isoformat(),
        }  # fmt: skip
    )
    path.write_text(json.dumps(edits, indent=2, ensure_ascii=False), encoding="utf-8")


def _attachment(text: str, filename: str, media_type: str) -> PlainTextResponse:
    return PlainTextResponse(
        text,
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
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
