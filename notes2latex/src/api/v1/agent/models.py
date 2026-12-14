"""Pydantic request/response models for the agent API."""

from datetime import datetime

from pydantic import BaseModel

from db.models import JobStatus


class ConvertRequest(BaseModel):
    model: str = "openrouter/google/gemini-3-flash-preview"
    api_key: str | None = None
    max_retries: int = 3
    dpi: int = 300
    preamble: str | None = None


class PageInfo(BaseModel):
    page_number: int
    has_content: bool


class PagesResponse(BaseModel):
    total_pages: int
    pages: list[PageInfo]


class JobResponse(BaseModel):
    job_id: str
    status: JobStatus
    model: str = ""
    total_pages: int = 0
    created_at: datetime | None = None
    completed_at: datetime | None = None
    error_message: str | None = None
    input_filenames: list[str] = []
    has_pdf: bool = False
    has_tex: bool = False
    input_mode: str = "photo"
    problem_statement: str = ""
    has_report: bool = False  # a Lean verification report exists


class PageLatexResponse(BaseModel):
    job_id: str
    page_number: int
    latex: str


class StepModel(BaseModel):
    number: int
    page: int
    latex: str


class StepInput(BaseModel):
    """One step as edited by the student on the confirmation screen."""

    page: int = 1
    latex: str


class ConfirmRequest(BaseModel):
    steps: list[StepInput]


class StepsResponse(BaseModel):
    job_id: str
    status: JobStatus
    input_mode: str
    problem_statement: str
    typed_solution: str | None = None  # only for text-mode jobs
    total_pages: int
    confirmed: bool
    steps: list[StepModel]


class LeanStatementModel(BaseModel):
    binders: str
    goal: str


class StatementResponse(BaseModel):
    binders: str
    goal: str
    signature: str  # the full "theorem problem … : …" line
    compiles: bool
    errors: list[str]
    locked: bool


class ConfirmStatementRequest(BaseModel):
    binders: str
    goal: str
    config: ConvertRequest = ConvertRequest()


class StepVerdictModel(BaseModel):
    number: int
    verdict: str  # VERIFIED | ERROR_FOUND | UNDECIDED
    feedback: str
    lean: str
    counterexample: dict[str, str] = {}  # values Lean checked, for ERROR_FOUND
    assumes: list[str] = []  # WLOG assumptions this step makes (not proved)


class ReportResponse(BaseModel):
    statement: LeanStatementModel
    steps: list[StepVerdictModel]
    conclusion: StepVerdictModel
    proof_verified: bool
    lean_source: str
    assumptions: list[str] = []  # WLOG assumptions made anywhere in the solution
    verified_assuming: bool = False  # every step proved, but only under those assumptions


class ProgressResponse(BaseModel):
    """Live stage of each step while Lean is verifying (keys are step numbers)."""

    stages: dict[int, str]  # formalizing | proving | counterexamples | done


class ReverifyRequest(BaseModel):
    """Edit one step after verification and check it and the steps after it again."""

    from_step: int
    latex: str
    config: ConvertRequest = ConvertRequest()
