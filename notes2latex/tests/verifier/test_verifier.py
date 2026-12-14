"""Tests for the Lean verifier: safety checks, file building, the runner and the verdicts."""

import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from agent.config import AgentConfig
from agent.utils.steps import Step
from verifier.lean_runner import LeanMessage, LeanRun, LeanUnavailableError, run_lean
from verifier.lean_source import UnsafeLeanError, build_verification_file, check_fragment
from verifier.models import FormalStatement, FormalStep, Verdict
from verifier.pipeline import LeanSettings, formalize_problem, verify_solution
from verifier.verdicts import judge_conclusion, judge_step, read_outcomes

STATEMENT = FormalStatement("(n : ℤ)", "Even (n ^ 2 + n)")
STEPS = [
    FormalStep(1, "claim", "n ^ 2 + n = n * (n + 1)", "ring"),
    FormalStep(2, "claim", "Odd (n * (n + 1))", "", {"n": "0"}),
    FormalStep(3, "note", note="heading"),
]


class TestSafety:
    def test_ordinary_lean_is_accepted(self):
        assert check_fragment(" nlinarith [sq_nonneg (a - b), s1] ", "x") == (
            "nlinarith [sq_nonneg (a - b), s1]"
        )
        assert check_fragment("∀ k : ℤ, Odd n → Even (n ^ 2 + n)", "x")

    @pytest.mark.parametrize(
        "fragment",
        [
            "by norm_num\n#eval IO.println 1",  # new line starts a command
            '#eval (IO.Process.run {cmd := "calc"})',  # runs code
            "run_tac Lean.Elab.Tactic.evalTactic default",  # runs meta code
            "sorry",  # fakes a proof
            "norm_num theorem cheat : False := sorry",  # sneaks in a declaration
            "native_decide",
            "",
        ],
    )
    def test_dangerous_lean_is_rejected(self, fragment):
        with pytest.raises(UnsafeLeanError):
            check_fragment(fragment, "x")


class TestVerdicts:
    def _run(self, proved: set[str], extra: list[LeanMessage] = ()) -> tuple:
        lean_file = build_verification_file(STATEMENT, STEPS)
        messages = list(extra)
        for d in lean_file.declarations:
            axioms = "propext, Quot.sound" if d.name in proved else "propext, sorryAx"
            messages.append(
                LeanMessage("information", d.last_line, f"'{d.name}' depends on axioms: [{axioms}]")
            )
        outcomes = read_outcomes(lean_file, LeanRun(messages, timed_out=False, output=""))
        return lean_file, outcomes

    def test_three_verdicts(self):
        _, outcomes = self._run({"step_1", "step_2_refuted"})
        values = {"step_2_refuted": {"n": "0"}}  # what the refutation plugged in
        verdicts = [judge_step(s, outcomes, False, values) for s in STEPS]
        assert [v.verdict for v in verdicts] == [
            Verdict.VERIFIED,
            Verdict.ERROR_FOUND,
            Verdict.UNDECIDED,
        ]
        assert verdicts[1].counterexample == {"n": "0"}
        assert "Lean checked these values" in verdicts[1].feedback
        assert "heading" in verdicts[2].feedback

    def test_sorry_or_missing_axiom_info_is_never_verified(self):
        _, outcomes = self._run(set())
        assert judge_step(STEPS[0], outcomes, False).verdict == Verdict.UNDECIDED
        # No "#print axioms" output at all (e.g. an unexpected Lean format): still undecided.
        empty = read_outcomes(build_verification_file(STATEMENT, STEPS), LeanRun([], False, ""))
        assert judge_step(STEPS[0], empty, False).verdict == Verdict.UNDECIDED
        assert judge_conclusion(empty).verdict == Verdict.UNDECIDED

    def test_error_inside_proof_blocks_verified(self):
        lean_file = build_verification_file(STATEMENT, STEPS)
        step_1 = lean_file.declarations[0]
        error = LeanMessage("error", step_1.header_line + 2, "linarith failed")
        _, outcomes = self._run({"step_1"}, [error])
        assert judge_step(STEPS[0], outcomes, False).verdict == Verdict.UNDECIDED

    def test_bad_translation_is_reported_as_undecided(self):
        lean_file = build_verification_file(STATEMENT, STEPS)
        error = LeanMessage("error", lean_file.declarations[0].header_line, "unknown identifier")
        _, outcomes = self._run({"step_1"}, [error])
        report = judge_step(STEPS[0], outcomes, False)
        assert report.verdict == Verdict.UNDECIDED
        assert "translate" in report.feedback


class TestRunner:
    async def test_reads_json_messages_from_lake(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1")
        source = build_verification_file(STATEMENT, STEPS).source
        run = await run_lean(source, tmp_path / "out" / "verify.lean", fake_lean, timeout=30)
        assert not run.timed_out
        assert any("'step_1' depends on axioms" in m.text for m in run.messages)
        assert "ℤ" in (tmp_path / "out" / "verify.lean").read_text(encoding="utf-8")

    async def test_missing_project_is_a_setup_error(self, fake_lean, tmp_path):
        with pytest.raises(LeanUnavailableError, match="No Lake project"):
            await run_lean("", tmp_path / "x.lean", tmp_path / "nowhere", timeout=5)

    async def test_import_failure_is_a_setup_error(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_NO_MATHLIB", "1")
        with pytest.raises(LeanUnavailableError, match="lake exe cache get"):
            await run_lean("import Mathlib\n", tmp_path / "x.lean", fake_lean, timeout=30)

    async def test_timeout_kills_lean(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_SLEEP", "30")
        start = time.monotonic()
        run = await run_lean("", tmp_path / "x.lean", fake_lean, timeout=1)
        assert run.timed_out
        assert time.monotonic() - start < 10


def _llm(*replies: dict) -> AsyncMock:
    return AsyncMock(side_effect=[json.dumps(r) for r in replies])


class TestPipeline:
    async def test_statement_is_retried_with_lean_errors(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_BAD", "BAD")
        lean = LeanSettings(fake_lean, 30, tmp_path / "lean")
        llm = _llm(
            {"binders": "(n : ℤ)", "goal": "BAD n"},
            {"binders": "(n : ℤ)", "goal": "Even (n ^ 2 + n)"},
        )
        with patch("verifier.formalize.acompletion", llm):
            check = await formalize_problem("Prove n^2+n is even.", AgentConfig(), lean)
        assert check.compiles and check.statement.goal == "Even (n ^ 2 + n)"
        assert "type mismatch" in llm.call_args_list[1].kwargs["messages"][0]["content"]

    async def test_verify_solution_end_to_end(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1,step_2_refuted")
        lean = LeanSettings(fake_lean, 30, tmp_path / "lean")
        steps = [
            Step(1, 1, r"\( n^2 + n = n(n+1) \)"),
            Step(2, 1, r"\( n(n+1) \) is odd"),
            Step(3, 1, r"so \( n^2+n \) is even"),
        ]
        llm = _llm(
            {
                "steps": [
                    {"kind": "claim", "prop": "n ^ 2 + n = n * (n + 1)", "proof": "ring"},
                    {"kind": "claim", "prop": "Odd (n * (n + 1))", "counterexample": {"n": "0"}},
                    {"kind": "claim", "prop": "Even (n ^ 2 + n)", "proof": "#eval 1"},
                ]
            }
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(STATEMENT, steps, AgentConfig(), lean)

        assert [s.verdict for s in report.steps] == [
            Verdict.VERIFIED,
            Verdict.ERROR_FOUND,
            Verdict.UNDECIDED,
        ]
        assert not report.proof_verified
        assert "#eval" not in report.lean_source  # the unsafe proof attempt was dropped
        assert "have s2 : Odd (n * (n + 1))" in report.lean_source

    async def test_invalid_translation_is_repaired(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_BAD", "BAD")
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1")
        lean = LeanSettings(fake_lean, 30, tmp_path / "lean")
        llm = _llm(
            {"steps": [{"kind": "claim", "prop": "BAD n"}]},
            {"steps": [{"number": 1, "kind": "claim", "prop": "Even (n ^ 2 + n)"}]},
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(STATEMENT, [Step(1, 1, "x")], AgentConfig(), lean)
        assert report.steps[0].verdict == Verdict.VERIFIED
        repair_request = llm.call_args_list[1].kwargs["messages"]
        assert "Lean rejected each one" in repair_request[0]["content"]
        assert "BAD n" in repair_request[1]["content"]  # the broken translation…
        assert "type mismatch" in repair_request[1]["content"]  # …and Lean's error


class TestLeanProjectLocation:
    def _lake_project(self, path):
        path.mkdir(parents=True)
        (path / "lakefile.toml").write_text('name = "lean_verifier"\n', encoding="utf-8")

    def test_finds_project_next_to_the_server_folder(self, tmp_path, monkeypatch):
        from core.config import Settings

        self._lake_project(tmp_path / "lean_verifier")  # SLean/lean_verifier
        (tmp_path / "notes2latex").mkdir()  # SLean/notes2latex, where the server starts
        monkeypatch.chdir(tmp_path / "notes2latex")
        monkeypatch.delenv("NOTES2LATEX_LEAN_PROJECT_DIR", raising=False)
        found = Settings(_env_file=None).lean_project_dir
        assert found.resolve() == (tmp_path / "lean_verifier").resolve()

    def test_prefers_a_project_inside_the_server_folder(self, tmp_path, monkeypatch):
        from core.config import Settings

        self._lake_project(tmp_path / "lean_verifier")
        self._lake_project(tmp_path / "notes2latex" / "lean_verifier")
        monkeypatch.chdir(tmp_path / "notes2latex")
        monkeypatch.delenv("NOTES2LATEX_LEAN_PROJECT_DIR", raising=False)
        found = Settings(_env_file=None).lean_project_dir
        assert found.resolve() == (tmp_path / "notes2latex" / "lean_verifier").resolve()

    def test_environment_variable_wins(self, tmp_path, monkeypatch):
        from core.config import Settings

        self._lake_project(tmp_path / "lean_verifier")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("NOTES2LATEX_LEAN_PROJECT_DIR", str(tmp_path / "elsewhere"))
        assert Settings(_env_file=None).lean_project_dir == tmp_path / "elsewhere"

    def test_falls_back_to_default_when_nothing_found(self, tmp_path, monkeypatch):
        from core.config import Settings

        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("NOTES2LATEX_LEAN_PROJECT_DIR", raising=False)
        assert Settings(_env_file=None).lean_project_dir.name == "lean_verifier"
