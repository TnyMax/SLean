"""Run ``lake env lean --json <file>`` in the local Lean project and collect its messages.

``lake env`` puts the project's Mathlib on Lean's search path, and ``--json`` makes Lean
print one JSON object per message, so we never parse human-readable error text.

The default backend reuses a Mathlib environment per worker. Machines with
less than 24 GiB of RAM default to one worker. CLI mode starts Lean per file.

Windows notes: elan installs ``lake.exe`` in ``%USERPROFILE%\\.elan\\bin``, which a server
started from an IDE often lacks on its PATH, so we add it ourselves. Lean prints UTF-8
(ℝ, ∀, ≤), so we decode bytes as UTF-8 rather than the console code page.
"""

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from core.config import get_settings
from verifier.timings import record

logger = logging.getLogger(__name__)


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


def _memory_bytes() -> int:
    try:
        if os.name == "nt":
            import ctypes

            kib = ctypes.c_ulonglong()
            if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)):
                return kib.value * 1024
            return 0
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return 0


def default_workers() -> int:
    if _memory_bytes() < 24 * 1024**3:
        return 1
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

    env = lean_environment()
    lake = shutil.which("lake", path=env["PATH"])
    if lake is None:
        raise LeanUnavailableError("'lake' not found. Install Lean with elan.")

    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(source, encoding="utf-8")
    settings = get_settings()
    if settings.lean_backend == "repl" and source.startswith("import Mathlib\n"):
        from verifier import lean_repl

        if lean_repl.binary(project_dir).is_file():
            body = source.split("\n", 1)[1]
            return await lean_repl.run(
                body,
                file_path,
                project_dir,
                lake,
                env,
                timeout,
                settings.lean_workers or default_workers(),
            )
        logger.warning(
            "Lean REPL missing in %s. Falling back to CLI. Run lake build repl.", project_dir
        )

    command = [lake, "env", "lean", "--json", str(file_path.resolve())]
    start = perf_counter()
    try:
        stdout, stderr, returncode, timed_out = await asyncio.to_thread(
            _run, command, project_dir, env, timeout
        )
    finally:
        record(file_path.parent.parent, "cli", file_path.name, start, True)
    messages = parse_messages(stdout)
    output = stdout + stderr

    if not timed_out and returncode != 0 and not messages:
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
