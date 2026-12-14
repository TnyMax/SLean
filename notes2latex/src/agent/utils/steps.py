"""Proof steps: split transcribed LaTeX into numbered steps and save/load them as JSON.

The transcription prompts tell the model to begin every proof step with a line that
contains only ``% STEP``. A LaTeX comment is invisible in the compiled PDF, passes
through the compile→fix loop untouched, and is trivial to split on — so it is our
step delimiter. A problem the student copied out before solving it is marked with
``% RESTATED`` instead: it stays in the LaTeX, but it is not a step.
"""

import json
import re
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

from agent.utils.page_markers import PAGE_MARKER_RE

STEP_MARKER_RE = re.compile(r"^[ \t]*% ?STEP[ \t]*$", re.MULTILINE)
RESTATED_MARKER_RE = re.compile(r"^[ \t]*% ?RESTATED[ \t]*$", re.MULTILINE)
# Either marker; the group says which one, so re.split returns [lead, kind, chunk, ...].
_ANY_MARKER_RE = re.compile(r"^[ \t]*% ?(STEP|RESTATED)[ \t]*$", re.MULTILINE)
_NOT_WORD_RE = re.compile(r"[^0-9a-z+\-*/^=<>]+")
RESTATEMENT_SIMILARITY = 0.8  # how close a first step must be to the problem to be dropped
_COMMENT_LINE_RE = re.compile(r"^[ \t]*%.*$", re.MULTILINE)

STEPS_FILENAME = "steps.json"  # what the model transcribed
CONFIRMED_STEPS_FILENAME = "confirmed_steps.json"  # what the student confirmed


@dataclass
class Step:
    number: int  # 1-based, counted across all pages
    page: int  # 1-based page of the scan (always 1 for a typed solution)
    latex: str


def count_step_markers(latex: str) -> int:
    """Number of ``% STEP`` lines in *latex*."""
    return len(STEP_MARKER_RE.findall(latex))


def split_steps(body: str, problem: str = "") -> list[Step]:
    """Split an accumulated LaTeX body (with page markers) into numbered steps.

    Blocks marked ``% RESTATED`` are skipped, and so is a first step that is just a copy
    of *problem* (the official problem text), in case the model forgot the marker.
    Nothing else is dropped: real content before the first marker on a page (for example
    a step that continues from the previous page) becomes its own step, and the student
    can delete or merge it on the confirmation screen.
    """
    chunks: list[tuple[int, str]] = []
    for page, page_latex in _split_pages(body):
        leading, *rest = _ANY_MARKER_RE.split(page_latex)
        if _has_content(leading):
            chunks.append((page, leading))
        for kind, chunk in zip(rest[::2], rest[1::2]):
            if kind == "STEP":
                chunks.append((page, chunk))

    pieces = [(page, chunk.strip()) for page, chunk in chunks if chunk.strip()]
    if pieces and problem and is_restatement(pieces[0][1], problem):
        pieces = pieces[1:]
    return [Step(number=i, page=page, latex=latex) for i, (page, latex) in enumerate(pieces, 1)]


def is_restatement(latex: str, problem: str) -> bool:
    """True if *latex* says essentially the same as *problem* (ignoring LaTeX syntax)."""
    a, b = _plain(latex), _plain(problem)
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= RESTATEMENT_SIMILARITY


def save_steps(path: Path, steps: list[Step]) -> None:
    payload = {"steps": [asdict(step) for step in steps]}
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def load_steps(path: Path) -> list[Step]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return [Step(**step) for step in payload["steps"]]


def _split_pages(body: str) -> list[tuple[int, str]]:
    """Return ``(page_number, page_latex)`` pairs using the ``% ====== Page N ======`` markers."""
    markers = list(PAGE_MARKER_RE.finditer(body))
    if not markers:
        return [(1, body)]
    ends = [m.start() for m in markers[1:]] + [len(body)]
    return [(int(m.group(1)), body[m.end() : end]) for m, end in zip(markers, ends)]


def _plain(text: str) -> str:
    """Lower-case letters, digits and operators only: ``Prove \\(n^2 \\ge 0\\)`` -> ``proven^2ge0``."""
    return _NOT_WORD_RE.sub("", _COMMENT_LINE_RE.sub("", text).lower())


def _has_content(latex: str) -> bool:
    """True if *latex* contains anything other than blank lines and comments."""
    return bool(_COMMENT_LINE_RE.sub("", latex).strip())
