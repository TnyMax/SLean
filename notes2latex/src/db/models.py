"""Database models for job tracking."""

from datetime import datetime, timezone
from enum import Enum

from sqlmodel import Field, SQLModel


class JobStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"  # transcribing
    AWAITING_CONFIRMATION = "awaiting_confirmation"  # paused at the human gate
    CONFIRMED = "confirmed"  # steps frozen; ready for Lean verification
    FORMALIZING = "formalizing"  # translating the problem into a Lean theorem
    AWAITING_STATEMENT = "awaiting_statement"  # paused: student confirms the Lean statement
    VERIFYING = "verifying"  # Lean is checking the steps
    COMPLETED = "completed"  # verification report ready
    FAILED = "failed"


class Job(SQLModel, table=True):
    id: str = Field(primary_key=True)
    status: JobStatus = Field(default=JobStatus.PENDING)
    model: str = Field(default="")
    total_pages: int = Field(default=0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime | None = Field(default=None)
    error_message: str | None = Field(default=None)
    input_filenames: str = Field(default="[]")  # JSON list
    input_mode: str = Field(default="photo")  # "photo" or "text"
    problem_statement: str = Field(default="")  # official problem, text or LaTeX
    has_pdf: bool = Field(default=False)
    has_tex: bool = Field(default=False)
