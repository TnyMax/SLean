"""Data passed between the verifier's stages, and how it is saved as JSON in the job folder."""

import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

STATEMENT_FILENAME = "lean_statement.json"
REPORT_FILENAME = "verification_report.json"


class Verdict(StrEnum):
    VERIFIED = "VERIFIED"  # Lean proved the step, with no sorry and only standard axioms
    ERROR_FOUND = "ERROR_FOUND"  # Lean checked a counterexample: the step does not follow
    UNDECIDED = "UNDECIDED"  # neither: translation or proof search failed (not a student error)


@dataclass(frozen=True)
class FormalStatement:
    """The problem as a Lean theorem: ``theorem problem <binders> : <goal>``."""

    binders: str  # e.g. "(a b : ℝ) (ha : 0 < a) (hb : 0 < b)"; empty if no variables
    goal: str  # e.g. "a ^ 2 + b ^ 2 ≥ 2 * a * b"

    def signature(self) -> str:
        return " ".join(part for part in ("theorem problem", self.binders, ":", self.goal) if part)


@dataclass
class StatementCheck:
    """A formal statement plus what Lean said about it."""

    statement: FormalStatement
    compiles: bool
    errors: list[str] = field(default_factory=list)
    locked: bool = False  # True once the student has confirmed it


@dataclass
class FormalStep:
    """One student step translated into Lean by the LLM."""

    number: int
    kind: str  # "claim" (something Lean can check) or "note" (heading, case label…)
    prop: str = ""  # Lean proposition, for claims
    proof: str = ""  # the LLM's tactic attempt; may be empty
    counterexample: dict[str, str] = field(default_factory=dict)  # variable -> value
    note: str = ""  # why a step is a note, or why it was rejected


@dataclass
class StepReport:
    number: int  # step number, or 0 for the conclusion
    verdict: Verdict
    feedback: str
    lean: str = ""  # the Lean proposition that was checked


@dataclass
class Report:
    statement: FormalStatement
    steps: list[StepReport]
    conclusion: StepReport  # do the steps reach the official statement?
    proof_verified: bool  # the whole theorem compiled with no sorry
    lean_source: str  # the exact file Lean checked, for transparency


def save_statement(path: Path, check: StatementCheck) -> None:
    path.write_text(json.dumps(asdict(check), indent=2, ensure_ascii=False), encoding="utf-8")


def load_statement(path: Path) -> StatementCheck | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    data["statement"] = FormalStatement(**data["statement"])
    return StatementCheck(**data)


def save_report(path: Path, report: Report) -> None:
    path.write_text(json.dumps(asdict(report), indent=2, ensure_ascii=False), encoding="utf-8")


def load_report(path: Path) -> dict | None:
    """Load a saved report as plain JSON data (the API returns it as-is)."""
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
