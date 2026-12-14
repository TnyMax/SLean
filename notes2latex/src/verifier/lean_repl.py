"""One private Mathlib environment per worker, shared across independent file checks."""

import asyncio
import json
import os
import subprocess
from pathlib import Path
from time import perf_counter

from verifier.lean_runner import LeanMessage, LeanRun, LeanUnavailableError, _kill_tree
from verifier.timings import record


def binary(project: Path) -> Path:
    return project / ".lake" / "build" / "bin" / ("repl.exe" if os.name == "nt" else "repl")


def _exchange(process, request: dict) -> dict:
    """The REPL separates JSON documents with blank lines, including multiline replies."""
    process.stdin.write(json.dumps(request) + "\n\n")
    process.stdin.flush()
    lines = []
    for line in process.stdout:
        if not line.strip():
            if lines:
                break
        else:
            lines.append(line)
    if not lines:
        raise LeanUnavailableError("Lean REPL closed its output")
    reply = json.loads("".join(lines))
    if not isinstance(reply, dict) or not isinstance(reply.get("env"), int):
        raise LeanUnavailableError(f"Invalid Lean REPL reply: {str(reply)[:300]}")
    return reply


class Worker:
    def __init__(self):
        self.process = None
        self.base = None

    def stop(self):
        process = self.process
        self.process = self.base = None
        if process is not None:
            if process.poll() is None:
                try:
                    _kill_tree(process)
                except ProcessLookupError:
                    pass
            process.wait()
            process.stdin.close()
            process.stdout.close()

    async def check(self, body, project, lake, env):
        if self.process is None:
            # lake env supplies the project search path, including the Mathlib oleans.
            self.process = subprocess.Popen(
                [lake, "env", str(binary(project))],
                cwd=project,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                start_new_session=os.name != "nt",
            )
            imported = await asyncio.to_thread(_exchange, self.process, {"cmd": "import Mathlib"})
            for msg in imported.get("messages", []):
                if msg["severity"] == "error":
                    raise LeanUnavailableError(f"Lean could not import Mathlib: {msg['data']}")
            self.base = imported["env"]

        # Never advance base to the returned env. Other files reuse theorem names.
        reply = await asyncio.to_thread(_exchange, self.process, {"cmd": body, "env": self.base})
        messages = []
        for msg in reply.get("messages", []):
            line = int(msg["pos"]["line"]) + 1  # removed the first import line
            severity = msg["severity"]
            if severity == "info":
                severity = "information"
            messages.append(LeanMessage(severity, line, msg["data"]))
        return LeanRun(messages, False, json.dumps(reply, ensure_ascii=False))


class Pool:
    def __init__(self, size: int):
        self.workers = [Worker() for _ in range(size)]
        self.free = asyncio.LifoQueue()
        for worker in self.workers:
            self.free.put_nowait(worker)

    async def run(self, body, path, project, lake, env, timeout):
        worker = await self.free.get()
        start = perf_counter()
        if worker.process is not None and worker.process.poll() is not None:
            worker.stop()
        cold = worker.process is None
        try:
            return await asyncio.wait_for(worker.check(body, project, lake, env), timeout)
        except TimeoutError:
            await asyncio.to_thread(worker.stop)
            return LeanRun([], True, "Lean REPL timed out")
        except asyncio.CancelledError:
            await asyncio.to_thread(worker.stop)
            raise
        except Exception as exc:
            await asyncio.to_thread(worker.stop)
            raise LeanUnavailableError(f"Lean REPL failed: {exc}") from exc
        finally:
            self.free.put_nowait(worker)
            record(path.parent.parent, "repl", path.name, start, cold)


_pools: dict[Path, Pool] = {}


async def run(body: str, path: Path, project: Path, lake, env, timeout, size: int) -> LeanRun:
    if project not in _pools:
        _pools[project] = Pool(max(1, size))
    return await _pools[project].run(body, path, project, lake, env, timeout)


async def shutdown() -> None:
    workers = [worker for pool in _pools.values() for worker in pool.workers]
    _pools.clear()
    await asyncio.gather(*(asyncio.to_thread(worker.stop) for worker in workers))
