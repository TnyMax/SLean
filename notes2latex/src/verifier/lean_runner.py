"""Run ``lake env lean --json <file>`` in the local Lean project and collect its messages.

``lake env`` puts the project's Mathlib on Lean's search path, and ``--json`` makes Lean
print one JSON object per message, so we never parse human-readable error text.

Several files can be checked at once (``run_lean_files``). Each run is a separate Lean
process that loads Mathlib, so we cap how many run together: by default half the CPU
cores, at most 4, because each process also needs a few GB of memory.

Windows notes: elan installs ``lake.exe`` in ``%USERPROFILE%\\.elan\\bin``, which a server
started from an IDE often lacks on its PATH, so we add it ourselves. Lean prints UTF-8
(ℝ, ∀, ≤), so we decode bytes as UTF-8 rather than the console code page.
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from verifier.lean_cache import Check
from verifier.timings import record


class LeanUnavailableError(RuntimeError):
    """Lean, Lake or Mathlib is not set up, so nothing could be checked."""


@dataclass
class LeanMessage:
    severity: str  # "information" | "warning" | "error"
    line: int  # 1-based
    text: str


@dataclass
class LeanRun:
    messages: list[LeanMessage]
    timed_out: bool
    output: str  # raw stdout + stderr, kept for debugging


def default_workers() -> int:
    """How many Lean processes to run at once if the settings don't say."""
    return max(1, min(4, (os.cpu_count() or 2) // 2))


async def run_lean_files(
    files: list[tuple[str, Path]], project_dir: Path, timeout: float, workers: int
) -> list[LeanRun]:
    """Check several ``(source, path)`` files concurrently, at most *workers* at a time.

    Results come back in the same order as *files*.
    """
    semaphore = asyncio.Semaphore(max(1, workers))

    async def one(source: str, path: Path) -> LeanRun:
        async with semaphore:
            return await run_lean(source, path, project_dir, timeout)

    return list(await asyncio.gather(*(one(source, path) for source, path in files)))


def lean_environment() -> dict[str, str]:
    """The current environment with elan's bin folder added to the front of PATH."""
    env = dict(os.environ)
    elan_home = Path(env.get("ELAN_HOME") or Path.home() / ".elan")
    env["PATH"] = os.pathsep.join([str(elan_home / "bin"), env.get("PATH", "")])
    return env


async def run_lean(source: str, file_path: Path, project_dir: Path, timeout: float) -> LeanRun:
    """Write *source* to *file_path* and check it with Lean inside *project_dir*."""
    project_dir = project_dir.resolve()
    if not any((project_dir / name).exists() for name in ("lakefile.toml", "lakefile.lean")):
        raise LeanUnavailableError(
            f"No Lake project found at {project_dir}. "
            "Set NOTES2LATEX_LEAN_PROJECT_DIR to your lean_verifier folder."
        )

    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(source, encoding="utf-8")
    check = Check(source, project_dir)
    hits = [LeanMessage(*entry) for entry in check.hits]
    output = file_path.parent.parent
    start = perf_counter()
    if not check.source and source:
        record(output, "cache", file_path.name, start, False)
        return LeanRun(hits, False, "")

    env = lean_environment()
    lake = shutil.which("lake", path=env["PATH"])
    if lake is None:
        record(output, "lean", file_path.name, start, False)
        raise LeanUnavailableError("'lake' not found. Install Lean with elan.")
    if check.source != source:
        file_path = file_path.with_suffix(".pending.lean")
        file_path.write_text(check.source, encoding="utf-8")
    try:
        run = await _cli(lake, file_path, project_dir, env, timeout)
    finally:
        record(output, "lean", file_path.name, start, True)
    if not run.timed_out:
        check.save(run.messages)
    run.messages.extend(hits)
    return run


async def _cli(lake, file_path, project_dir, env, timeout) -> LeanRun:
    command = [lake, "env", "lean", "--json", str(file_path.resolve())]

    # A plain thread instead of asyncio subprocesses, which some Windows event loops lack.
    stdout, stderr, returncode, timed_out = await asyncio.to_thread(
        _run, command, project_dir, env, timeout
    )
    messages = parse_messages(stdout)
    output = stdout + stderr

    if not timed_out and returncode != 0 and not any(m.severity == "error" for m in messages):
        raise LeanUnavailableError(f"Lean did not run: {output.strip()[-500:]}")
    if any(m.severity == "error" and m.line == 1 for m in messages):
        raise LeanUnavailableError(
            "Lean could not import Mathlib. Run `lake exe cache get` in the Lean project. "
            + next(m.text for m in messages if m.line == 1)
        )
    return LeanRun(messages=messages, timed_out=timed_out, output=output)


def parse_messages(stdout: str) -> list[LeanMessage]:
    """Parse Lean's ``--json`` output; lines that aren't JSON messages are skipped."""
    messages = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        position = data.get("pos") or {}
        messages.append(
            LeanMessage(
                severity=str(data.get("severity", "error")),
                line=int(position.get("line", 0)),
                text=str(data.get("data", "")),
            )
        )
    return messages


def _run(command: list[str], cwd: Path, env: dict, timeout: float) -> tuple[str, str, int, bool]:
    """Run *command*; on timeout, kill it AND its children (lake starts lean as a child)."""
    group = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    with subprocess.Popen(
        command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group
    ) as process:
        try:
            out, err = process.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            out, err = process.communicate()
            timed_out = True
    return _decode(out), _decode(err), process.returncode, timed_out


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGKILL)
