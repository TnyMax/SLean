"""Proof steps: split transcribed LaTeX into numbered steps and save/load them as JSON.

The transcription prompts tell the model to begin every proof step with a line that
contains only ``% STEP``. A LaTeX comment is invisible in the compiled PDF, passes
through the compile→fix loop untouched, and is trivial to split on — so it is our
step delimiter.
"""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from agent.utils.page_markers import PAGE_MARKER_RE

STEP_MARKER_RE = re.compile(r"^[ \t]*% ?STEP[ \t]*$", re.MULTILINE)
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


def split_steps(body: str) -> list[Step]:
    """Split an accumulated LaTeX body (with page markers) into numbered steps.

    Nothing is silently dropped: real content before the first marker on a page (for
    example a step that continues from the previous page) becomes its own step, and
    the student can delete or merge it on the confirmation screen.
    """
    steps: list[Step] = []
    for page, page_latex in _split_pages(body):
        leading, *chunks = STEP_MARKER_RE.split(page_latex)
        if _has_content(leading):
            chunks.insert(0, leading)
        for chunk in chunks:
            latex = chunk.strip()
            if latex:
                steps.append(Step(number=len(steps) + 1, page=page, latex=latex))
    return steps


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


def _has_content(latex: str) -> bool:
    """True if *latex* contains anything other than blank lines and comments."""
    return bool(_COMMENT_LINE_RE.sub("", latex).strip())
