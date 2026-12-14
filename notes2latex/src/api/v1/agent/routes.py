"""API routes for job management and conversion."""

import asyncio
import json
import uuid
import zipfile
from pathlib import Path
from typing import Annotated, AsyncGenerator

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from sqlmodel.ext.asyncio.session import AsyncSession
from sse_starlette.sse import EventSourceResponse

from agent.config import AgentConfig, DEFAULT_PREAMBLE
from agent.graph import run_pipeline
from agent.progress import EventType, ProgressEvent
from agent.utils.page_markers import PAGE_MARKER_RE
from agent.utils.steps import (
    CONFIRMED_STEPS_FILENAME,
    STEPS_FILENAME,
    Step,
    load_steps,
    save_steps,
)
from api.v1.agent.models import (
    ConfirmRequest,
    ConvertRequest,
    JobResponse,
    PageInfo,
    PageLatexResponse,
    PagesResponse,
    StepModel,
    StepsResponse,
)
from core.config import get_settings
from db.engine import engine, get_session
from db.models import Job, JobStatus
from db.repository import JobRepository
from verifier.models import REPORT_FILENAME

router = APIRouter(prefix="/jobs", tags=["jobs"])
preamble_router = APIRouter(prefix="/preamble", tags=["preamble"])

JOBS_DIR = Path("data/jobs")
TYPED_SOLUTION_FILENAME = "solution.txt"


class JobEventStore:
    """Append-only event log with replayable SSE subscriptions."""

    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []
        self.done: bool = False
        self._condition: asyncio.Condition = asyncio.Condition()

    async def push(self, event: ProgressEvent | None) -> None:
        async with self._condition:
            if event is None:
                self.done = True
            else:
                self.events.append(event)
            self._condition.notify_all()

    async def subscribe(self, from_index: int = 0) -> AsyncGenerator[ProgressEvent, None]:
        idx = from_index
        while True:
            async with self._condition:
                while idx >= len(self.events) and not self.done:
                    await self._condition.wait()

                while idx < len(self.events):
                    yield self.events[idx]
                    idx += 1

                if self.done:
                    return


_event_stores: dict[str, JobEventStore] = {}


def _get_job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


@router.post("", response_model=JobResponse)
async def create_job(
    files: Annotated[list[UploadFile] | None, File()] = None,
    config: str = Form("{}"),
    problem_statement: str = Form(""),
    typed_solution: str = Form(""),
    session: AsyncSession = Depends(get_session),
) -> JobResponse:
    """Create a new job from photos/scans OR a typed solution, plus the official problem.

    Accepts a multipart form: ``files`` or ``typed_solution`` (exactly one),
    ``problem_statement`` (required) and a JSON ``config`` string.
    """
    req = ConvertRequest.model_validate_json(config)
    problem_statement = problem_statement.strip()
    typed_solution = typed_solution.strip()
    uploads = [f for f in files or [] if f.filename]

    if not problem_statement:
        raise HTTPException(status_code=400, detail="The official problem statement is required")
    if bool(uploads) == bool(typed_solution):
        raise HTTPException(
            status_code=400,
            detail="Provide either photos/scans or a typed solution (exactly one of them)",
        )

    job_id = uuid.uuid4().hex[:12]
    job_dir = _get_job_dir(job_id)
    input_dir = job_dir / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir = job_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    filenames: list[str] = []
    if typed_solution:
        input_mode = "text"
        (input_dir / TYPED_SOLUTION_FILENAME).write_text(typed_solution, encoding="utf-8")
        filenames.append(TYPED_SOLUTION_FILENAME)
    else:
        input_mode = "photo"
        for f in uploads:
            # Keep only the base name so a crafted filename can't escape input_dir
            dest = input_dir / Path(f.filename).name
            dest.write_bytes(await f.read())
            filenames.append(dest.name)

    repo = JobRepository(session)
    job = await repo.create(
        job_id=job_id,
        model=req.model,
        filenames=filenames,
        input_mode=input_mode,
        problem_statement=problem_statement,
    )

    # Build resolved config for this job
    settings = get_settings()
    agent_config = AgentConfig.from_settings(
        settings,
        model=req.model,
        api_key=req.api_key,
        max_retries=req.max_retries,
        dpi=req.dpi,
        preamble=req.preamble,
        output_dir=output_dir,
        problem_statement=problem_statement,
    )

    # Create event store
    store = JobEventStore()
    _event_stores[job_id] = store

    # Spawn background task
    asyncio.create_task(_run_job(job_id, agent_config, input_dir, input_mode))

    return _build_job_response(job)


async def _run_job(
    job_id: str,
    config: AgentConfig,
    input_dir: Path,
    input_mode: str,
) -> None:
    """Background task that runs the pipeline and pushes events to the store."""
    store = _event_stores.get(job_id)
    output_dir = config.output_dir

    async def callback(event: ProgressEvent) -> None:
        if store is not None:
            await store.push(event)
        await _handle_db_event(job_id, event, output_dir)

    try:
        if input_mode == "text":
            typed_text = (input_dir / TYPED_SOLUTION_FILENAME).read_text(encoding="utf-8")
            await run_pipeline([], config, callback=callback, typed_text=typed_text)
        else:
            await run_pipeline(sorted(input_dir.iterdir()), config, callback=callback)
    except Exception as exc:
        async with AsyncSession(engine) as session:
            await JobRepository(session).mark_failed(job_id, str(exc))
        if store is not None:
            await store.push(ProgressEvent(event_type=EventType.JOB_FAILED, message=str(exc)))
    finally:
        if store is not None:
            await store.push(None)


async def _handle_db_event(job_id: str, event: ProgressEvent, output_dir: Path) -> None:
    """Persist job status changes to the database."""
    if event.event_type == EventType.JOB_STARTED:
        async with AsyncSession(engine) as session:
            await JobRepository(session).mark_processing(job_id, event.total_pages)
    elif event.event_type == EventType.AWAITING_CONFIRMATION:
        async with AsyncSession(engine) as session:
            await JobRepository(session).mark_awaiting_confirmation(
                job_id,
                has_pdf=(output_dir / "output.pdf").exists(),
                has_tex=(output_dir / "output.tex").exists(),
            )
    elif event.event_type == EventType.JOB_COMPLETED:
        async with AsyncSession(engine) as session:
            await JobRepository(session).mark_completed(
                job_id,
                has_pdf=(output_dir / "output.pdf").exists(),
                has_tex=(output_dir / "output.tex").exists(),
            )
    elif event.event_type == EventType.JOB_FAILED:
        async with AsyncSession(engine) as session:
            await JobRepository(session).mark_failed(job_id, event.message)


def _build_job_response(job) -> JobResponse:
    """Convert a DB Job row into an API response."""
    return JobResponse(
        job_id=job.id,
        status=job.status,
        model=job.model,
        total_pages=job.total_pages,
        created_at=job.created_at,
        completed_at=job.completed_at,
        error_message=job.error_message,
        input_filenames=json.loads(job.input_filenames),
        has_pdf=job.has_pdf,
        has_tex=job.has_tex,
        input_mode=job.input_mode,
        problem_statement=job.problem_statement,
        has_report=(_get_job_dir(job.id) / "output" / REPORT_FILENAME).exists(),
    )


@router.get("", response_model=list[JobResponse])
async def list_jobs(
    session: AsyncSession = Depends(get_session),
    limit: int = Query(50, ge=1, le=200),
) -> list[JobResponse]:
    """List recent jobs, newest first."""
    repo = JobRepository(session)
    jobs = await repo.list(limit=limit)
    return [_build_job_response(job) for job in jobs]


@router.get("/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: str,
    session: AsyncSession = Depends(get_session),
) -> JobResponse:
    """Get job status and details."""
    repo = JobRepository(session)
    job = await repo.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return _build_job_response(job)


@router.get("/{job_id}/pages", response_model=PagesResponse)
async def get_job_pages(
    job_id: str,
    session: AsyncSession = Depends(get_session),
) -> PagesResponse:
    """Return page metadata derived from the job's .tex file markers."""
    repo = JobRepository(session)
    job = await repo.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    total_pages = job.total_pages or 0

    # Read the .tex file and find page markers
    tex_path = _get_job_dir(job_id) / "output" / "output.tex"
    pages_with_content: set[int] = set()
    if tex_path.exists():
        tex_content = tex_path.read_text(encoding="utf-8")
        pages_with_content = {int(m.group(1)) for m in PAGE_MARKER_RE.finditer(tex_content)}

    # If we found markers, use the max marker as total_pages fallback
    if pages_with_content and total_pages == 0:
        total_pages = max(pages_with_content)

    pages = [
        PageInfo(
            page_number=i,
            has_content=i in pages_with_content,
        )
        for i in range(1, total_pages + 1)
    ]

    return PagesResponse(total_pages=total_pages, pages=pages)


@router.get("/{job_id}/events")
async def job_events(job_id: str) -> EventSourceResponse:
    """SSE stream of progress events for a job. Replays all past events then streams live."""
    store = _event_stores.get(job_id)
    if store is None:
        raise HTTPException(status_code=404, detail="No event stream for this job")

    async def event_generator():
        async for event in store.subscribe():
            yield {
                "event": event.event_type.value,
                "data": json.dumps(
                    {
                        "event_type": event.event_type.value,
                        "page": event.page,
                        "total_pages": event.total_pages,
                        "retry": event.retry,
                        "max_retries": event.max_retries,
                        "message": event.message,
                    }
                ),
            }

    return EventSourceResponse(event_generator())


@router.get("/{job_id}/download/{filename}")
async def download_file(
    job_id: str,
    filename: str,
    download: bool = Query(False, description="Force download instead of inline display"),
) -> FileResponse:
    """Download or view an output file from a completed job."""
    job_dir = _get_job_dir(job_id)
    output_dir = job_dir / "output"

    if filename == "all.zip":
        zip_path = output_dir / "all.zip"
        if not zip_path.exists():
            with zipfile.ZipFile(zip_path, "w") as zf:
                for f in output_dir.iterdir():
                    if f.name != "all.zip":
                        zf.write(f, f.name)
        return FileResponse(zip_path, filename="all.zip", media_type="application/zip")

    file_path = output_dir / filename
    if not file_path.exists() or not file_path.is_relative_to(output_dir):
        raise HTTPException(status_code=404, detail="File not found")

    media_types = {
        ".tex": "text/plain",
        ".pdf": "application/pdf",
        ".log": "text/plain",
    }
    media_type = media_types.get(file_path.suffix, "application/octet-stream")

    # Serve inline by default (for PDF preview in iframe), force download if requested
    if download:
        return FileResponse(file_path, filename=filename, media_type=media_type)
    return FileResponse(file_path, media_type=media_type)


@preamble_router.get("/default", response_class=PlainTextResponse)
async def get_default_preamble() -> str:
    """Return the default LaTeX preamble."""
    return DEFAULT_PREAMBLE


# ---------------------------------------------------------------------------
# Page-level endpoints (for side-by-side review)
# ---------------------------------------------------------------------------


def _split_latex_by_page(tex_source: str) -> dict[int, str]:
    """Split a full .tex source into per-page LaTeX using page markers.

    Returns a dict mapping page number (1-based) to that page's body content.
    """
    markers = list(PAGE_MARKER_RE.finditer(tex_source))
    if not markers:
        return {1: tex_source}

    pages: dict[int, str] = {}
    for i, match in enumerate(markers):
        page_num = int(match.group(1))
        start = match.end()
        end = markers[i + 1].start() if i + 1 < len(markers) else len(tex_source)
        pages[page_num] = tex_source[start:end].strip()
    return pages


@router.get("/{job_id}/pages/{page_number}/image")
async def get_page_image(job_id: str, page_number: int) -> FileResponse:
    """Serve the preprocessed page image (PNG) for a specific page."""
    pages_dir = _get_job_dir(job_id) / "output" / "pages"
    image_path = pages_dir / f"page_{page_number:03d}.png"

    if not image_path.exists():
        raise HTTPException(status_code=404, detail=f"Page {page_number} image not found")

    return FileResponse(image_path, media_type="image/png")


@router.get("/{job_id}/pages/{page_number}/latex", response_model=PageLatexResponse)
async def get_page_latex(job_id: str, page_number: int) -> PageLatexResponse:
    """Return the LaTeX source for a specific page, extracted via page markers."""
    tex_path = _get_job_dir(job_id) / "output" / "output.tex"
    if not tex_path.exists():
        raise HTTPException(status_code=404, detail="No .tex output found for this job")

    tex_source = tex_path.read_text(encoding="utf-8")
    pages = _split_latex_by_page(tex_source)

    if page_number not in pages:
        raise HTTPException(status_code=404, detail=f"Page {page_number} not found in LaTeX source")

    return PageLatexResponse(
        job_id=job_id,
        page_number=page_number,
        latex=pages[page_number],
    )


# ---------------------------------------------------------------------------
# Confirmation gate: the student checks the transcribed steps before verification
# ---------------------------------------------------------------------------


@router.get("/{job_id}/steps", response_model=StepsResponse)
async def get_job_steps(
    job_id: str,
    session: AsyncSession = Depends(get_session),
) -> StepsResponse:
    """Return the steps to review: confirmed steps if they exist, else the transcription."""
    job = await JobRepository(session).get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    output_dir = _get_job_dir(job_id) / "output"
    confirmed_path = output_dir / CONFIRMED_STEPS_FILENAME
    confirmed = confirmed_path.exists()
    steps_path = confirmed_path if confirmed else output_dir / STEPS_FILENAME
    if not steps_path.exists():
        raise HTTPException(status_code=404, detail="Steps are not ready yet")

    return _build_steps_response(job, load_steps(steps_path), confirmed)


@router.post("/{job_id}/confirm", response_model=StepsResponse)
async def confirm_job_steps(
    job_id: str,
    body: ConfirmRequest,
    session: AsyncSession = Depends(get_session),
) -> StepsResponse:
    """The human gate: freeze exactly the steps the student says they meant."""
    repo = JobRepository(session)
    job = await repo.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status != JobStatus.AWAITING_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"Job is '{job.status.value}', not awaiting confirmation",
        )

    if not body.steps:
        raise HTTPException(status_code=400, detail="At least one step is required")
    max_page = max(job.total_pages, 1)
    for number, step in enumerate(body.steps, start=1):
        if not step.latex.strip():
            raise HTTPException(status_code=400, detail=f"Step {number} is empty")
        if not 1 <= step.page <= max_page:
            raise HTTPException(status_code=400, detail=f"Step {number} has an invalid page")

    # Renumber on the server so the order the student saw is the order we store.
    steps = [
        Step(number=number, page=step.page, latex=step.latex.strip())
        for number, step in enumerate(body.steps, start=1)
    ]
    # steps.json (the model's transcription) is kept, so every edit stays auditable.
    save_steps(_get_job_dir(job_id) / "output" / CONFIRMED_STEPS_FILENAME, steps)
    await repo.mark_confirmed(job_id)

    # The commit expires the loaded row, so read it again before building the response.
    job = await repo.get(job_id)
    return _build_steps_response(job, steps, confirmed=True)


def _build_steps_response(job: Job, steps: list[Step], confirmed: bool) -> StepsResponse:
    typed_solution = None
    if job.input_mode == "text":
        typed_path = _get_job_dir(job.id) / "input" / TYPED_SOLUTION_FILENAME
        typed_solution = typed_path.read_text(encoding="utf-8") if typed_path.exists() else ""

    return StepsResponse(
        job_id=job.id,
        status=job.status,
        input_mode=job.input_mode,
        problem_statement=job.problem_statement,
        typed_solution=typed_solution,
        total_pages=job.total_pages,
        confirmed=confirmed,
        steps=[StepModel(number=s.number, page=s.page, latex=s.latex) for s in steps],
    )
