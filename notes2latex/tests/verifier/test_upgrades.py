"""Tests for the verifier upgrades: definitions, repairs, counterexamples, parallel runs,
live stages and re-verification. Lean is the fake from conftest.py throughout."""

import json
import time
from unittest.mock import AsyncMock, patch

from agent.config import AgentConfig
from agent.utils.steps import Step
from verifier.lean_runner import run_lean_files
from verifier.lean_source import (
    bind_values,
    build_shadow_file,
    build_typecheck_file,
    build_verification_file,
    leading_variables,
    parse_counterexample,
    square_hints,
)
from verifier.markdown_report import report_to_markdown, verdict_label
from verifier.models import Definition, FormalStatement, FormalStep, Stage, Verdict
from verifier.pipeline import LeanSettings, reverify_from, verify_solution
from verifier.verdicts import whole_proof_verified

REAL = FormalStatement("(a b : ℝ) (ha : 0 < a) (hb : 0 < b)", "a ^ 2 + b ^ 2 ≥ 2 * a * b")
INT = FormalStatement("(n : ℤ)", "Even (n ^ 2 + n)")


def _llm(*replies: dict) -> AsyncMock:
    return AsyncMock(side_effect=[json.dumps(r) for r in replies])


def _steps(count: int) -> list[Step]:
    return [Step(i, 1, f"step {i}") for i in range(1, count + 1)]


class TestBinders:
    def test_variables_come_before_the_first_hypothesis(self):
        names = [(v.name, v.type) for v in leading_variables(REAL.binders)]
        assert names == [("a", "ℝ"), ("b", "ℝ")]
        nested = "(f : ℝ → ℝ) (x : ℝ) (h : f (x + 1) = (f x) ^ 2)"
        assert [v.name for v in leading_variables(nested)] == ["f", "x"]

    def test_counterexample_values_are_typed_and_ordered(self):
        args, used = bind_values(REAL.binders, {"b": "2", "a": "1/2", "c": "9"})
        assert args == ["((1/2 : ℝ))", "((2 : ℝ))"]  # declaration order, extra names ignored
        assert used == {"a": "1/2", "b": "2"}

    def test_unusable_counterexamples_are_refused(self):
        assert bind_values(REAL.binders, {"a": "1"}) is None  # b is missing
        # Lean would round 1/2 down to 0 for an integer, and we'd show a value never tested
        assert bind_values(INT.binders, {"n": "1/2"}) is None

    def test_square_hints_for_nlinarith(self):
        hints = square_hints(REAL, [])
        assert "sq_nonneg (a - b)" in hints and "sq_nonneg (a + b)" in hints
        assert square_hints(FormalStatement("(n : ℕ)", "0 ≤ n"), []) == ""  # ℕ: no hints


class TestDefinitions:
    STEPS = [
        FormalStep(1, "claim", "d ^ 2 ≥ 0", defines=[Definition("d", "ℝ", "a - b")]),
        FormalStep(2, "claim", "a ^ 2 + b ^ 2 ≥ 2 * a * b"),
    ]

    def test_defined_names_stay_in_scope_with_their_equation(self):
        source = build_verification_file(REAL, self.STEPS).source
        assert "theorem step_1 (a b : ℝ) (ha : 0 < a) (hb : 0 < b) (d : ℝ) (d_def : d = a - b) : d ^ 2 ≥ 0" in source  # fmt: skip
        assert "(d : ℝ) (d_def : d = a - b) (s1 : d ^ 2 ≥ 0) : a ^ 2 + b ^ 2" in source
        assert "obtain ⟨d, d_def⟩ : ∃ d : ℝ, d = a - b := ⟨_, rfl⟩" in source
        assert "nlinarith [sq_nonneg (a), sq_nonneg (b), sq_nonneg (d)" in source

    def test_typecheck_file_leaves_out_earlier_claims(self):
        lean_file = build_typecheck_file(REAL, self.STEPS)
        assert [d.name for d in lean_file.declarations] == ["typecheck_1", "typecheck_2"]
        assert "(s1 :" not in lean_file.source  # a bad claim can't spoil later steps
        assert "(d_def : d = a - b) : a ^ 2" in lean_file.source


class TestShadowCheck:
    def test_reals_are_tested_as_rationals(self):
        steps = [FormalStep(1, "claim", "a + b ≥ 3")]
        source = build_shadow_file(REAL, steps, {1}).source
        assert "theorem step_1_shadow : ∀ (a b : ℚ) (ha : 0 < a) (hb : 0 < b), a + b ≥ 3" in source
        assert "plausible" in source

    def test_real_only_functions_are_skipped(self):
        steps = [FormalStep(1, "claim", "Real.sqrt (a * b) ≤ a")]
        assert build_shadow_file(REAL, steps, {1}) is None

    def test_reading_plausible_output(self):
        message = "===================\nFound a counter-example!\na := 1/2\nb := 2\n(3 shrinks)"
        assert parse_counterexample(message, REAL.binders) == {"a": "1/2", "b": "2"}
        assert parse_counterexample("Unable to find a counter-example", REAL.binders) == {}
        assert parse_counterexample("Found a counter-example!\na := 1", REAL.binders) == {}


class TestWholeProof:
    def test_a_failed_translation_means_not_verified(self):
        from verifier.models import StepReport

        steps = [FormalStep(1, "claim", "P"), FormalStep(2, "failed", note="bad")]
        reports = [
            StepReport(1, Verdict.VERIFIED, ""),
            StepReport(2, Verdict.UNDECIDED, ""),
        ]
        done = StepReport(0, Verdict.VERIFIED, "")
        assert not whole_proof_verified(steps, reports, done)
        assert whole_proof_verified(steps[:1], reports[:1], done)


class TestRepairs:
    async def test_only_rejected_translations_may_change(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_BAD", "BAD")
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1,step_2")
        llm = _llm(
            {"steps": [{"kind": "claim", "prop": "Odd n"}, {"kind": "claim", "prop": "BAD n"}]},
            # The repair also tries to "improve" step 1, which Lean accepted: ignored.
            {"steps": [
                {"number": 1, "kind": "claim", "prop": "Even n"},
                {"number": 2, "kind": "claim", "prop": "Even (n ^ 2 + n)"},
            ]},
        )  # fmt: skip
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(
                INT, _steps(2), AgentConfig(), _lean(fake_lean, tmp_path)
            )
        assert [s.lean for s in report.steps] == ["Odd n", "Even (n ^ 2 + n)"]

    async def test_gives_up_after_two_repairs(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_BAD", "BAD")
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1,step_2,conclusion,problem")
        still_bad = {"steps": [{"number": 2, "kind": "claim", "prop": "BAD n"}]}
        llm = _llm(
            {
                "steps": [
                    {"kind": "claim", "prop": "Even (n ^ 2 + n)"},
                    {"kind": "claim", "prop": "BAD n"},
                ]
            },  # fmt: skip
            still_bad,
            still_bad,
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(
                INT, _steps(2), AgentConfig(), _lean(fake_lean, tmp_path)
            )
        assert llm.call_count == 3  # translate + 2 repairs, then stop
        assert report.steps[1].verdict == Verdict.UNDECIDED
        assert "Could not translate" in report.steps[1].feedback
        assert report.steps[0].verdict == Verdict.VERIFIED
        assert not report.proof_verified  # part of the argument was never checked
        assert "BAD" not in report.lean_source


class TestCounterexamples:
    async def test_llm_candidate_checked_by_lean(self, fake_lean, tmp_path, monkeypatch):
        # Neither step_1 nor its first refutation is proved; candidate 2 is.
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1_cex_2")
        llm = _llm(
            {"steps": [{"kind": "claim", "prop": "a + b ≥ 3"}]},
            {
                "steps": [
                    {"number": 1, "candidates": [{"a": "2", "b": "2"}, {"a": "1/2", "b": "1"}]}
                ]
            },  # fmt: skip
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(
                REAL, _steps(1), AgentConfig(), _lean(fake_lean, tmp_path)
            )
        step = report.steps[0]
        assert step.verdict == Verdict.ERROR_FOUND
        assert step.counterexample == {"a": "1/2", "b": "1"}
        lean_file = (tmp_path / "lean" / "counterexamples.lean").read_text(encoding="utf-8")
        assert "specialize h ((1/2 : ℝ)) ((1 : ℝ))" in lean_file

    async def test_unconfirmed_candidates_change_nothing(self, fake_lean, tmp_path, monkeypatch):
        llm = _llm(
            {"steps": [{"kind": "claim", "prop": "a + b ≥ 0"}]},
            {"steps": [{"number": 1, "candidates": [{"a": "1", "b": "1"}]}]},
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(
                REAL, _steps(1), AgentConfig(), _lean(fake_lean, tmp_path)
            )
        assert report.steps[0].verdict == Verdict.UNDECIDED  # Lean did not confirm it

    async def test_plausible_finds_feed_the_lean_check(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_COUNTEREXAMPLE", "step_1_shadow|n := 1")
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1_cex_1")
        llm = _llm(
            {"steps": [{"kind": "claim", "prop": "Even n"}]},
            {"steps": []},  # the LLM proposes nothing; plausible found n = 1
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(
                INT, _steps(1), AgentConfig(), _lean(fake_lean, tmp_path)
            )
        assert report.steps[0].verdict == Verdict.ERROR_FOUND
        assert report.steps[0].counterexample == {"n": "1"}


class TestSpeedAndStages:
    async def test_files_run_in_parallel(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_SLEEP", "1")
        files = [("", tmp_path / "a.lean"), ("", tmp_path / "b.lean")]
        start = time.monotonic()
        await run_lean_files(files, fake_lean, timeout=30, workers=2)
        parallel = time.monotonic() - start
        start = time.monotonic()
        await run_lean_files(files, fake_lean, timeout=30, workers=1)
        sequential = time.monotonic() - start
        assert sequential >= 2 and parallel < sequential - 0.5

    async def test_stages_are_reported_live(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1")
        seen: list[dict] = []

        async def on_stage(stages):
            seen.append(stages)

        llm = _llm(
            {
                "steps": [
                    {"kind": "claim", "prop": "Even (n ^ 2 + n)"},
                    {"kind": "claim", "prop": "Odd n"},
                ]
            },  # fmt: skip
            {"steps": []},
        )
        with patch("verifier.formalize.acompletion", llm):
            await verify_solution(
                INT, _steps(2), AgentConfig(), _lean(fake_lean, tmp_path), on_stage
            )
        assert seen[0] == {1: Stage.FORMALIZING, 2: Stage.FORMALIZING}
        assert {1: Stage.PROVING, 2: Stage.PROVING} in seen
        assert {1: Stage.PROVING, 2: Stage.COUNTEREXAMPLES} in seen  # only step 2 undecided
        assert seen[-1] == {1: Stage.DONE, 2: Stage.DONE}


class TestReverify:
    async def test_earlier_steps_are_reused(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1,step_2,conclusion")
        llm = _llm(
            {
                "steps": [
                    {"kind": "claim", "prop": "n ^ 2 + n = n * (n + 1)"},
                    {"kind": "claim", "prop": "Odd n"},
                ]
            },  # fmt: skip
            {"steps": []},
        )
        lean = _lean(fake_lean, tmp_path)
        with patch("verifier.formalize.acompletion", llm):
            first = await verify_solution(INT, _steps(2), AgentConfig(), lean)
        previous = json.loads(json.dumps(_as_dict(first)))  # as saved on disk

        llm = _llm({"steps": [{"kind": "claim", "prop": "Even (n * (n + 1))"}]})
        with patch("verifier.formalize.acompletion", llm):
            second = await reverify_from(INT, _steps(2), previous, 2, AgentConfig(), lean)

        user_message = llm.call_args_list[0].kwargs["messages"][1]["content"]
        assert "Step 2" in user_message and "Step 1" not in user_message  # only step 2 resent
        assert "n ^ 2 + n = n * (n + 1)" in llm.call_args_list[0].kwargs["messages"][0]["content"]
        assert second.steps[0] == first.steps[0]  # step 1 kept as it was
        assert second.steps[1].lean == "Even (n * (n + 1))"
        verify_file = (tmp_path / "lean" / "verify.lean").read_text(encoding="utf-8")
        assert "theorem step_1 " not in verify_file  # not proved again
        assert "(s1 : n ^ 2 + n = n * (n + 1))" in verify_file  # but still a hypothesis
        assert second.proof_verified
        assert "theorem step_1 " in second.lean_source  # the export is still complete


class TestMarkdown:
    def test_report_lists_verdicts_and_counterexamples(self):
        report = {
            "statement": {"binders": "(n : ℤ)", "goal": "Even (n ^ 2 + n)"},
            "steps": [
                {"number": 1, "verdict": "VERIFIED", "feedback": "Lean proved this.", "lean": "P"},
                {
                    "number": 2,
                    "verdict": "ERROR_FOUND",
                    "feedback": "No.",
                    "lean": "Q | R",
                    "counterexample": {"n": "0"},
                },  # fmt: skip
                {"number": 3, "verdict": "UNDECIDED", "feedback": "Unknown.", "lean": ""},
            ],
            "conclusion": {"number": 0, "verdict": "UNDECIDED", "feedback": "Not reached."},
            "proof_verified": False,
        }
        text = report_to_markdown(report, _steps(3), "Prove it.", "job1")
        assert "| 2 | Counterexample Found |" in text
        assert "Q \\| R" in text  # a | inside a cell is escaped
        assert "- **Step 2:** n = 0" in text
        assert "Lean found an error in step 2." in text
        assert verdict_label("ERROR_FOUND", {}) == "False"


def _lean(project, tmp_path) -> LeanSettings:
    return LeanSettings(project, 30, tmp_path / "lean", workers=2)


def _as_dict(report) -> dict:
    from dataclasses import asdict

    return asdict(report)
