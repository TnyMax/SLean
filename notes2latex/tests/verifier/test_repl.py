"""Both backends feed identical line numbers and proof evidence to verdicts.py."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agent.config import AgentConfig
from agent.utils.steps import Step
from verifier.lean_repl import shutdown
from verifier.lean_runner import LeanUnavailableError, default_workers, run_lean, run_lean_files
from verifier.models import FormalStatement, Verdict
from verifier.pipeline import LeanSettings, verify_solution


def backend(name="repl", workers=1):
    settings = SimpleNamespace(lean_backend=name, lean_workers=workers)
    return patch("verifier.lean_runner.get_settings", return_value=settings)


def test_laptop_default():
    with patch("verifier.lean_runner._memory_bytes", return_value=16 * 1024**3):
        assert default_workers() == 1


async def test_messages_and_one_import(fake_repl, tmp_path):
    source = "import Mathlib\n\ntheorem step_1 : BAD := by sorry\n#print axioms step_1\n"
    try:
        with backend():
            runs = await run_lean_files(
                [(source, tmp_path / "lean" / f"part{i}.lean") for i in range(8)],
                fake_repl,
                5,
                2,
            )
        for run in runs:
            error, info = run.messages
            assert error.line == 3 and error.severity == "error"
            assert info.line == 4 and info.severity == "information"
            assert "'step_1' depends on axioms" in info.text
        assert (fake_repl / "imports.txt").read_text().splitlines() == ["loaded"]
        events = json.loads((tmp_path / "timings.json").read_text())
        assert len(events) == 8 and sum(e["mathlib_loaded"] for e in events) == 1
    finally:
        await shutdown()


async def test_timeout_and_crash_replace_worker(fake_repl, tmp_path):
    async def check(body, timeout=5):
        return await run_lean(
            "import Mathlib\n" + body, tmp_path / "lean" / "x.lean", fake_repl, timeout
        )

    try:
        with backend():
            await check("example : True := by trivial")
            assert (await check("SLOW", 0.2)).timed_out
            assert not (await check("#print axioms step_1")).timed_out
            with pytest.raises(LeanUnavailableError):
                await check("CRASH")
            assert (await check("#print axioms step_1")).messages[0].line == 2
        assert len((fake_repl / "imports.txt").read_text().splitlines()) == 3
    finally:
        await shutdown()


async def test_cli_repl_report_parity(fake_repl, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1,step_2_refuted,conclusion")
    data = {
        "steps": [
            {"kind": "claim", "prop": "n = n"},
            {"kind": "claim", "prop": "n > 0", "counterexample": {"n": "0"}},
            {"kind": "wlog", "assumes": ["n ≤ 2"]},
            {"kind": "claim", "prop": "n = 2"},
        ]
    }
    reports = []
    try:
        for mode in ("cli", "repl"):
            settings = LeanSettings(fake_repl, 5, tmp_path / mode / "lean", workers=1)
            replies = AsyncMock(side_effect=[json.dumps(data), '{"steps":[]}', '{"steps":[]}'])
            with backend(mode), patch("verifier.formalize.acompletion", replies):
                reports.append(
                    await verify_solution(
                        FormalStatement("(n : ℕ)", "n = n"),
                        [Step(i, 1, str(i)) for i in range(1, 5)],
                        AgentConfig(),
                        settings,
                    )
                )
        assert reports[0] == reports[1]
        assert [s.verdict for s in reports[1].steps] == [
            Verdict.VERIFIED,
            Verdict.ERROR_FOUND,
            Verdict.UNDECIDED,
            Verdict.UNDECIDED,
        ]
        assert not reports[1].proof_verified
    finally:
        await shutdown()


async def test_two_workers_load_once_each(fake_repl, tmp_path):
    try:
        with backend(workers=2):
            files = [
                ("import Mathlib\n#print axioms step_1", tmp_path / "lean" / f"{n}.lean")
                for n in range(6)
            ]
            runs = await run_lean_files(files, fake_repl, 5, 2)
        assert all(run.messages[0].line == 2 for run in runs)
        assert len((fake_repl / "imports.txt").read_text().splitlines()) == 2
    finally:
        await shutdown()
