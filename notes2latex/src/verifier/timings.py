"""Small per-job log. All updates run synchronously on the app's event loop."""

import json
import logging
from pathlib import Path
from time import perf_counter

logger = logging.getLogger(__name__)


def record(output: Path, stage: str, name: str, start: float, mathlib_loaded: bool) -> None:
    event = dict(
        stage=stage,
        name=name,
        seconds=round(perf_counter() - start, 6),
        mathlib_loaded=mathlib_loaded,
    )
    path = output / "timings.json"
    try:
        output.mkdir(parents=True, exist_ok=True)
        events = json.loads(path.read_text()) if path.exists() else []
        events.append(event)
        path.write_text(json.dumps(events, indent=2))
    except (OSError, ValueError, AttributeError):
        logger.warning("Cannot record timing for %s", name)


def summary(output: Path) -> None:
    try:
        events = json.loads((output / "timings.json").read_text())
        logger.info(
            "Job %s: %d calls, %.2fs cumulative, %d Mathlib loads",
            output.parent.name,
            len(events),
            sum(e["seconds"] for e in events),
            sum(e["mathlib_loaded"] for e in events),
        )
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("No timing summary for %s", output)
