"""Data passed between the verifier's stages, and how it is saved as JSON in the job folder."""

import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

STATEMENT_FILENAME = "lean_statement.json"
REPORT_FILENAME = "verification_report.json"
PROGRESS_FILENAME = "verification_progress.json"


class Verdict(StrEnum):
    VERIFIED = "VERIFIED"  # Lean proved the step, with no sorry and only standard axioms
    ERROR_FOUND = "ERROR_FOUND"  # Lean proved the step false (usually with a counterexample)
    UNDECIDED = "UNDECIDED"  # neither: translation or proof search failed (not a student error)


class Stage(StrEnum):
    """What the verifier is doing with a step right now (shown live in the UI)."""

    FORMALIZING = "formalizing"  # the LLM is translating it into Lean
    PROVING = "proving"  # Lean is looking for a proof and for a refutation
    COUNTEREXAMPLES = "counterexamples"  # testing concrete values that might break it
    DONE = "done"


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
class Definition:
    """A name the student introduces, e.g. "let d = a - b" -> Definition("d", "ℝ", "a - b").

    In Lean it becomes a variable plus its defining equation, ``(d : ℝ) (d_def : d = a - b)``,
    so every later step can use ``d`` and tactics can use ``d_def``.
    """

    name: str
    type: str
    value: str


@dataclass
class FormalStep:
    """One student step translated into Lean by the LLM."""

    number: int
    # "claim": something Lean can check; "note": nothing to check (heading, case label…);
    # "wlog": an assumption made without proof ("without loss of generality, a ≤ b ≤ c");
    # "failed": a claim we could not turn into valid Lean (so it can never count as checked)
    kind: str
    prop: str = ""  # Lean proposition, for claims
    proof: str = ""  # the LLM's tactic attempt; may be empty
    counterexample: dict[str, str] = field(default_factory=dict)  # variable -> value
    note: str = ""  # why a step is a note, or why its translation failed
    defines: list[Definition] = field(default_factory=list)  # names this step introduces
    # Propositions assumed from this step on (WLOG), e.g. ["a ≤ b", "b ≤ c"]. Later steps get
    # them as hypotheses wlog1, wlog2, … so they really depend on the order assumed.
    assumes: list[str] = field(default_factory=list)


@dataclass
class StepReport:
    number: int  # step number, or 0 for the conclusion
    verdict: Verdict
    feedback: str
    lean: str = ""  # the Lean proposition that was checked
    counterexample: dict[str, str] = field(default_factory=dict)  # values Lean checked
    assumes: list[str] = field(default_factory=list)  # WLOG assumptions this step makes


@dataclass
class Report:
    statement: FormalStatement
    steps: list[StepReport]
    conclusion: StepReport  # do the steps reach the official statement?
    proof_verified: bool  # every claim and the conclusion were proved, with no assumptions
    lean_source: str  # a standalone .lean file reproducing the whole check
    formal_steps: list[FormalStep] = field(default_factory=list)  # reused by "re-verify"
    assumptions: list[str] = field(default_factory=list)  # WLOG assumptions, never proved
    # Every claim and the conclusion were proved, but only under the assumptions above
    verified_assuming: bool = False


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


def step_report_from_dict(data: dict) -> StepReport:
    return StepReport(
        number=data["number"],
        verdict=Verdict(data["verdict"]),
        feedback=data["feedback"],
        lean=data.get("lean", ""),
        counterexample=data.get("counterexample") or {},
        assumes=data.get("assumes") or [],
    )


def formal_step_from_dict(data: dict) -> FormalStep:
    defines = [Definition(**d) for d in data.get("defines") or []]
    return FormalStep(**{**data, "defines": defines})
