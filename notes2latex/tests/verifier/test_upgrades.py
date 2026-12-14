"""Tests for the verifier upgrades: definitions, repairs, counterexamples, parallel runs,
live stages and re-verification. Lean is the fake from conftest.py throughout."""

import json
import time
from unittest.mock import AsyncMock, patch

from agent.config import AgentConfig
from agent.utils.steps import Step
from verifier.lean_runner import run_lean_files
from verifier.lean_source import (
    binder_hypotheses,
    binder_variables,
    build_shadow_file,
    build_typecheck_file,
    build_verification_file,
    parse_counterexample,
    proof_tactics,
    scope_of,
    square_hints,
    witness_theorem,
    witness_values,
)
from verifier.markdown_report import report_to_markdown, verdict_label
from verifier.models import Definition, FormalStatement, FormalStep, Stage, Verdict
from verifier.pipeline import LeanSettings, reverify_from, verify_solution
from verifier.verdicts import judge_step, whole_proof_verified

REAL = FormalStatement("(a b : ℝ) (ha : 0 < a) (hb : 0 < b)", "a ^ 2 + b ^ 2 ≥ 2 * a * b")
INT = FormalStatement("(n : ℤ)", "Even (n ^ 2 + n)")
# Shaped like ISL 2016 A1: three positive reals with a min condition, and a mean d.
A1 = FormalStatement(
    "(a b c : ℝ) (ha : 0 < a) (hb : 0 < b) (hc : 0 < c) (h : min (a * b) (min (b * c) (c * a)) ≥ 1)",  # fmt: skip
    "(a ^ 2 + 1) * (b ^ 2 + 1) * (c ^ 2 + 1) ≤ (((a + b + c) / 3) ^ 2 + 1) ^ 3",
)


def _llm(*replies: dict) -> AsyncMock:
    return AsyncMock(side_effect=[json.dumps(r) for r in replies])


def _steps(count: int) -> list[Step]:
    return [Step(i, 1, f"step {i}") for i in range(1, count + 1)]


def _theorem(source: str, name: str) -> str:
    """The lines of one theorem in a generated file, up to its #print axioms line."""
    start = source.index(f"theorem {name} ")
    return source[start : source.index("#print axioms", start)]


class TestBinders:
    def test_variables_and_hypotheses(self):
        assert [(v.name, v.type) for v in binder_variables(A1.binders)] == [
            ("a", "ℝ"),
            ("b", "ℝ"),
            ("c", "ℝ"),
        ]
        assert [name for name, _ in binder_hypotheses(A1.binders)] == ["ha", "hb", "hc", "h"]
        assert binder_hypotheses(A1.binders)[-1][1] == "min (a * b) (min (b * c) (c * a)) ≥ 1"
        nested = "(f : ℝ → ℝ) (x : ℝ) (h : f (x + 1) = (f x) ^ 2)"
        assert [v.name for v in binder_variables(nested)] == ["f", "x"]

    def test_counterexample_values_are_kept_in_declaration_order(self):
        used = witness_values(REAL.binders, {"b": "2", "a": "1/2", "c": "9"})
        assert used == {"a": "1/2", "b": "2"}  # extra names ignored
        assert list(used) == ["a", "b"]

    def test_unusable_counterexamples_are_refused(self):
        assert witness_values(REAL.binders, {"a": "1"}) is None  # b is missing
        # Lean would round 1/2 down to 0 for an integer, and we'd show a value never tested
        assert witness_values(INT.binders, {"n": "1/2"}) is None
        assert witness_values("(n : ℕ)", {"n": "-1"}) is None

    def test_square_hints_for_nlinarith(self):
        hints = square_hints(["a", "b"])
        assert "sq_nonneg (a - b)" in hints and "sq_nonneg (a + b)" in hints
        assert square_hints([]) == ""


class TestWitnessTheorem:
    """Bug 1: a counterexample is checked AT the witness, not by plugging into a ∀."""

    STEPS = [
        FormalStep(1, "claim", "a * b ≥ 1"),
        FormalStep(
            2,
            "claim",
            "∀ x y : ℝ, x ^ 2 + y ^ 2 ≥ 2 * x * y",
            proof="intro x y; nlinarith [sq_nonneg (x - y)]",
        ),  # fmt: skip
        FormalStep(
            3, "claim", "d ^ 2 + 1 ≥ 2", defines=[Definition("d", "ℝ", "(a + b + c) / 3")]
        ),  # fmt: skip
    ]

    def test_values_and_definitions_are_lets_and_every_hypothesis_is_proved(self):
        values = {"a": "1/2", "b": "2", "c": "2"}
        header, proof = witness_theorem("step_3_cex_1", A1, self.STEPS, self.STEPS[2], values)
        lines = header.split("\n")
        assert lines[0] == "theorem step_3_cex_1 :"
        assert lines[1:5] == [
            "    let a : ℝ := 1/2",
            "    let b : ℝ := 2",
            "    let c : ℝ := 2",
            "    let d : ℝ := (a + b + c) / 3",
        ]
        # The statement: every hypothesis and earlier claim holds, and the step fails.
        assert lines[5] == (
            "    (0 < a) ∧ (0 < b) ∧ (0 < c) ∧ (min (a * b) (min (b * c) (c * a)) ≥ 1)"
            " ∧ (a * b ≥ 1) ∧ (∀ x y : ℝ, x ^ 2 + y ^ 2 ≥ 2 * x * y) ∧ ¬ (d ^ 2 + 1 ≥ 2)"
        )
        assert "∀ (a b c" not in header and "specialize" not in "\n".join(proof)
        assert proof[0:4] == [line.strip() for line in lines[1:5]]
        assert "have d_def : d = (a + b + c) / 3 := rfl" in proof
        assert proof[-1] == "exact ⟨ha, hb, hc, h, s1, s2, h_failure⟩"
        assert "have h_failure : ¬ (d ^ 2 + 1 ≥ 2) := by" in proof
        assert "norm_num [a, b, c, d, min_def, max_def]" in proof[-3]
        lemma_proof = proof[
            next(i for i, line in enumerate(proof) if line.startswith("have s2 :")) + 1
        ]
        assert lemma_proof.startswith("  first | (intro x y; nlinarith [sq_nonneg (x - y)]; done)")
        assert "(intro x y; intros; nlinarith [sq_nonneg (x), sq_nonneg (y)" in lemma_proof

    def test_counterexample_file_uses_witness_theorems(self):
        from verifier.lean_source import build_counterexample_file

        lean_file, values = build_counterexample_file(
            A1, self.STEPS, {3: [{"a": "1/2", "b": "2", "c": "2"}, {"a": "1"}]}
        )
        assert [d.name for d in lean_file.declarations] == ["step_3_cex_1"]  # 2nd incomplete
        assert values == {"step_3_cex_1": {"a": "1/2", "b": "2", "c": "2"}}
        declaration = lean_file.declarations[0]
        lines = lean_file.source.split("\n")
        assert lines[declaration.header_line - 1] == "theorem step_3_cex_1 :"
        assert lines[declaration.last_line - 1] == "#print axioms step_3_cex_1"

    def test_closed_claims_are_refuted_without_values(self):
        statement = FormalStatement("", "2 + 2 = 4")
        steps = [FormalStep(1, "claim", "2 + 2 = 5")]
        source = build_verification_file(statement, steps).source
        assert "theorem step_1_refuted :\n    ¬ (2 + 2 = 5) :=" in source

    def test_no_refutation_without_a_counterexample(self):
        source = build_verification_file(A1, [FormalStep(1, "claim", "a ≤ b")]).source
        assert "step_1_refuted" not in source  # nothing to plug in: left to the falsifier


class TestWlog:
    """Bug 2: WLOG assumptions become hypotheses of every later step."""

    STEPS = [
        FormalStep(1, "wlog", note="WLOG", assumes=["a ≤ b", "b ≤ c"]),
        FormalStep(2, "claim", "a ≤ c"),
        FormalStep(3, "claim", "min a (min b c) = a"),
    ]

    def test_assumptions_reach_later_steps(self):
        source = build_verification_file(A1, self.STEPS).source
        assert "(wlog1 : a ≤ b) (wlog2 : b ≤ c) : a ≤ c" in _theorem(source, "step_2")
        assert "(wlog1 : a ≤ b) (wlog2 : b ≤ c) (s2 : a ≤ c) : min a (min b c) = a" in _theorem(source, "step_3")  # fmt: skip
        assert "(wlog1 : a ≤ b) (wlog2 : b ≤ c) (s2 : a ≤ c) (s3 : min a (min b c) = a)" in _theorem(source, "conclusion")  # fmt: skip
        # Nothing proves the assumption, so the full theorem is not assembled.
        assert not any(line.startswith("theorem problem") for line in source.splitlines())
        assert "not assembled" in source

    def test_a_backwards_order_is_caught_by_a_witness(self):
        steps = [*self.STEPS[:1], FormalStep(2, "claim", "c ≤ a")]  # wrong for a ≤ b ≤ c
        header, _ = witness_theorem("step_2_cex_1", A1, steps, steps[1], {"a": "1", "b": "2", "c": "3"})  # fmt: skip
        assert "(a ≤ b) ∧ (b ≤ c) ∧ ¬ (c ≤ a)" in header  # the witness must respect the order

    def test_typecheck_checks_the_assumptions(self):
        source = build_typecheck_file(A1, self.STEPS).source
        assert "theorem typecheck_1 " in source and "(wlog2 : b ≤ c) : True" in source

    def test_wlog_step_verdict_and_whole_proof(self):
        report = judge_step(self.STEPS[0], {}, False)
        assert report.verdict == Verdict.UNDECIDED
        assert "Assumed without proof: a ≤ b, b ≤ c" in report.feedback
        assert report.assumes == ["a ≤ b", "b ≤ c"]
        from verifier.models import StepReport
        from verifier.verdicts import all_steps_proved

        reports = [report, StepReport(2, Verdict.VERIFIED, ""), StepReport(3, Verdict.VERIFIED, "")]
        done = StepReport(0, Verdict.VERIFIED, "")
        assert all_steps_proved(self.STEPS, reports, done)
        assert not whole_proof_verified(self.STEPS, reports, done)  # the WLOG is unproved

    async def test_pipeline_reports_verified_assuming(self, fake_lean, tmp_path, monkeypatch):
        monkeypatch.setenv("FAKE_LEAN_PROVED", "step_2,conclusion")
        llm = _llm(
            {
                "steps": [
                    {"kind": "wlog", "assumes": ["a ≤ b"], "note": "WLOG"},
                    {"kind": "claim", "prop": "a ≤ b + 1"},
                ]
            },  # fmt: skip
        )
        with patch("verifier.formalize.acompletion", llm):
            report = await verify_solution(
                REAL, _steps(2), AgentConfig(), _lean(fake_lean, tmp_path)
            )
        assert report.assumptions == ["a ≤ b"]
        assert report.verified_assuming and not report.proof_verified
        verify = (tmp_path / "lean" / "verify.lean").read_text(encoding="utf-8")
        assert "(wlog1 : a ≤ b) : a ≤ b + 1" in verify


class TestScopedTactics:
    """Bug 4: hints and helper tactics only mention what the step can see."""

    STEPS = [
        FormalStep(1, "claim", "a * b ≥ 1"),
        FormalStep(2, "claim", "∀ x y : ℝ, x ^ 2 + y ^ 2 ≥ 2 * x * y"),
        FormalStep(3, "claim", "a + b + c > 0"),
        FormalStep(
            4, "claim", "d ^ 2 + 1 ≥ 1", defines=[Definition("d", "ℝ", "(a + b + c) / 3")]
        ),  # fmt: skip
    ]

    def test_sq_nonneg_only_for_names_in_scope(self):
        source = build_verification_file(A1, self.STEPS).source
        step_3 = _theorem(source, "step_3")
        assert "sq_nonneg (a - b)" in step_3
        assert "(d)" not in step_3 and "- d" not in step_3  # d is only defined in step 4
        assert "sq_nonneg (d)" in _theorem(source, "step_4")
        assert "sq_nonneg (d)" in _theorem(source, "conclusion")

    def test_min_hypotheses_are_unfolded(self):
        tactics = proof_tactics(A1, scope_of(self.STEPS, 3), "a + b + c > 0")
        assert any(t.startswith("(simp only [ge_iff_le, gt_iff_lt, le_min_iff") and "casesm* _ ∧ _" in t for t in tactics)  # fmt: skip
        assert not any("le_min_iff" in t for t in proof_tactics(REAL, scope_of([], 1), "a > 0"))

    def test_definitions_are_folded_before_expanding(self):
        tactics = proof_tactics(A1, scope_of(self.STEPS, 4), "d ^ 2 + 1 ≥ 1")
        fold = "(try rw [← d_def]); "
        folded = [i for i, t in enumerate(tactics) if t.startswith("(" + fold)]
        expanded = [i for i, t in enumerate(tactics) if t.startswith("(subst_vars; nlinarith")]
        assert folded and expanded and max(folded) < min(expanded)  # fold first, expand last

    def test_earlier_universal_claims_are_instantiated(self):
        tactics = proof_tactics(A1, scope_of(self.STEPS, 3), "a + b + c > 0")
        haves = "(try have inst1 := s2 a b); (try have inst2 := s2 a c); "
        assert any(t.startswith("(" + haves) and t.endswith("linarith)") for t in tactics)

    def test_lemma_premises_come_from_earlier_steps(self):
        lemma = "∀ x y : ℝ, x * y ≥ 1 → (x ^ 2 + 1) * (y ^ 2 + 1) ≤ (((x + y) / 2) ^ 2 + 1) ^ 2"
        steps = [
            FormalStep(1, "claim", lemma),
            FormalStep(
                2, "claim", "c * d ≥ 1", defines=[Definition("d", "ℝ", "(a + b + c) / 3")]
            ),  # fmt: skip
            FormalStep(3, "claim", "(c ^ 2 + 1) * (d ^ 2 + 1) ≤ (((c + d) / 2) ^ 2 + 1) ^ 2"),
        ]
        from verifier.lean_source import lemma_instances

        instances = lemma_instances(A1, scope_of(steps, 3))
        assert "s1 c d (by assumption)" in instances  # d is in scope, premise from s2
        assert len(instances) == 12  # every ordered pair of a, b, c, d
        tactics = proof_tactics(A1, scope_of(steps, 3), steps[2].prop)
        assert any("(try have inst12 := s1 d c (by assumption))" in t for t in tactics)


class TestShadowCheck:
    def test_reals_are_tested_as_rationals(self):
        steps = [FormalStep(1, "claim", "a + b ≥ 3")]
        source = build_shadow_file(REAL, steps, {1}).source
        assert "theorem step_1_shadow : ∀ (a b : ℚ) (ha : 0 < a) (hb : 0 < b), a + b ≥ 3" in source
        assert "plausible" in source and "dsimp only" not in source

    def test_definitions_are_lets_not_random_variables(self):
        """Bug 3: plausible must not pick d at random and then require d = (a + b + c) / 3."""
        steps = [
            FormalStep(1, "wlog", assumes=["a ≤ b"]),
            FormalStep(2, "claim", "∀ x y : ℝ, x * y ≤ x ^ 2 + y ^ 2"),
            FormalStep(3, "claim", "d ≤ c", defines=[Definition("d", "ℝ", "(a + b + c) / 3")]),
        ]
        source = build_shadow_file(A1, steps, {3}).source
        theorem = source[source.index("theorem step_3_shadow") :]
        assert theorem.startswith(
            "theorem step_3_shadow : ∀ (a b c : ℚ) (ha : 0 < a) (hb : 0 < b) (hc : 0 < c)"
            " (h : min (a * b) (min (b * c) (c * a)) ≥ 1),"
            " let d : ℚ := (a + b + c) / 3; ∀ (wlog1 : a ≤ b), d ≤ c :="
        )
        assert "(d : ℚ)" not in theorem and "d_def" not in theorem
        assert "s2" not in theorem  # a ∀-hypothesis can't be tested, so it is left out
        assert "    dsimp only\n    plausible" in theorem

    def test_real_only_functions_are_skipped(self):
        steps = [FormalStep(1, "claim", "Real.sqrt (a * b) ≤ a")]
        assert build_shadow_file(REAL, steps, {1}) is None

    def test_reading_plausible_output(self):
        message = "===================\nFound a counter-example!\na := 1/2\nb := 2\n(3 shrinks)"
        assert parse_counterexample(message, REAL.binders) == {"a": "1/2", "b": "2"}
        assert parse_counterexample("Unable to find a counter-example", REAL.binders) == {}
        assert parse_counterexample("Found a counter-example!\na := 1", REAL.binders) == {}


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
        lean_file = (tmp_path / "lean" / "candidates.lean").read_text(encoding="utf-8")
        assert "    let a : ℝ := 1/2\n    let b : ℝ := 1\n" in lean_file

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

    def test_report_under_a_wlog_assumption(self):
        report = {
            "statement": {"binders": "(a b : ℝ)", "goal": "a ≤ b + 1"},
            "steps": [
                {
                    "number": 1,
                    "verdict": "UNDECIDED",
                    "feedback": "Assumed.",
                    "lean": "a ≤ b",
                    "assumes": ["a ≤ b"],
                },  # fmt: skip
                {"number": 2, "verdict": "VERIFIED", "feedback": "Proved.", "lean": "a ≤ b + 1"},
            ],
            "conclusion": {"number": 0, "verdict": "VERIFIED", "feedback": "Reached."},
            "proof_verified": False,
            "assumptions": ["a ≤ b"],
            "verified_assuming": True,
        }
        text = report_to_markdown(report, _steps(2), "Prove it.", "job2")
        assert "| 1 | Assumed (WLOG) |" in text
        assert "Lean verified every step, assuming a ≤ b" in text


def _lean(project, tmp_path) -> LeanSettings:
    return LeanSettings(project, 30, tmp_path / "lean", workers=2)


def _as_dict(report) -> dict:
    from dataclasses import asdict

    return asdict(report)


ORDERED = [
    {"kind": "wlog", "assumes": ["a ≤ b", "b ≤ c"]},
    {
        "kind": "claim",
        "prop": "∀ x y : ℝ, x ^ 2 + y ^ 2 ≥ 2 * x * y",
        "proof": "intro x y; nlinarith [sq_nonneg (x - y)]",
    },
    {
        "kind": "claim",
        "prop": "a * b ≥ 1",
        "defines": [{"name": "d", "type": "ℝ", "value": "(a + b + c) / 3"}],
    },
    {"kind": "claim", "prop": "d ≤ a"},
]


async def test_ordered_retry(fake_lean, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LEAN_PROVED", "step_2,step_3,step_4_cex_1")
    hint = "have h := s2 ((a + d) / 2) ((b + c) / 2); nlinarith [h]"
    llm = _llm({"steps": ORDERED}, {"steps": []}, {"steps": [{"number": 4, "proof": hint}]})
    with patch("verifier.formalize.acompletion", llm):
        report = await verify_solution(A1, _steps(4), AgentConfig(), _lean(fake_lean, tmp_path))
    for call in llm.call_args_list[1:]:
        context = json.loads(call.kwargs["messages"][1]["content"])["steps"][0]["context"]
        for name in ("ha", "hb", "hc", "h", "d_def", "wlog1", "wlog2", "s2", "s3"):
            assert f"({name} :" in context
        assert "(s4 :" not in context
    root = tmp_path / "lean"
    assert llm.call_count == 3
    assert f"first | ({hint}; done)" in (root / "hints.lean").read_text("utf-8")
    source = (root / "candidates.lean").read_text("utf-8")
    assert "have wlog2 : b ≤ c := by" in source and "have s3 : a * b ≥ 1 := by" in source
    assert "have h_failure : ¬ (d ≤ a)" in source
    assert report.steps[-1].verdict == Verdict.ERROR_FOUND
    assert report.steps[-1].counterexample == {"a": "1/2", "b": "2", "c": "2"}
    assert "theorem step_4_refuted" in report.lean_source
    check = (root / "typecheck.lean").read_text("utf-8")
    assert "set_option maxHeartbeats 400000" in check
    assert check.count("theorem typecheck_") == 4
    hints = (root / "hints.lean").read_text("utf-8")
    assert "theorem step_2 " not in hints and "theorem conclusion " in hints


async def test_unsafe_hint_ignored():
    from verifier.formalize import propose_hints

    llm = _llm({"steps": [{"number": 1, "proof": "sorry"}, {"number": 1, "proof": "simp --"}]})
    with patch("verifier.formalize.acompletion", llm):
        assert (
            await propose_hints(REAL, [FormalStep(1, "claim", "a < b")], {1}, AgentConfig()) == {}
        )


async def test_real_mathlib_witness_and_root(tmp_path):
    import shutil
    from pathlib import Path

    import pytest

    from verifier.formalize import to_formal_step
    from verifier.lean_runner import lean_environment, run_lean
    from verifier.lean_source import build_counterexample_file
    from verifier.verdicts import read_outcomes

    project = Path(__file__).resolve().parents[3] / "lean_verifier"
    if (
        not shutil.which("lake", path=lean_environment()["PATH"])
        or not (project / ".lake").exists()
    ):
        pytest.skip("Requires the local Lake project with Mathlib installed")
    steps = [to_formal_step(i, data) for i, data in enumerate(ORDERED, 1)]
    file, _ = build_counterexample_file(A1, steps, {4: [{"a": "1/2", "b": "2", "c": "2"}]})
    run = await run_lean(file.source, tmp_path / "refute.lean", project, 120)
    assert read_outcomes(file, run)["step_4_cex_1"].proved, run.output
    root = "((a ^ 2 + 1) * (b ^ 2 + 1) * (c ^ 2 + 1)) ^ ((1 : ℝ) / 3)"
    file = build_typecheck_file(A1, [FormalStep(1, "claim", f"{root} ≤ 10")])
    run = await run_lean(file.source, tmp_path / "root.lean", project, 120)
    assert not run.timed_out and not any(m.severity == "error" for m in run.messages), run.output


class TestLLMJson:
    def test_repairs_fenced_nested_json(self):
        from verifier.formalize import _parse_llm_json

        raw = r"""Here is the result [draft]
```json
{"steps": [{"note": "Use "ring", then "simp" here", "prop": "\frac{1}{2} \le x",},],}
```
Done."""
        assert _parse_llm_json(raw) == {
            "steps": [{"note": 'Use "ring", then "simp" here', "prop": r"\frac{1}{2} \le x"}]
        }

    def test_tex_form_feed_is_preserved_even_if_json_is_parseable(self):
        from verifier.formalize import _parse_llm_json

        assert _parse_llm_json(r'{"goal":"\frac{a}{b}"}')["goal"] == r"\frac{a}{b}"

    def test_array_with_prose_and_literal_punctuation(self):
        from verifier.formalize import _parse_llm_json

        raw = 'Answer: [{"note":"literal ,} and ,] inside a string",},] more {text}'
        assert _parse_llm_json(raw) == [{"note": "literal ,} and ,] inside a string"}]

    def test_preserves_escaped_strings_and_raw_newlines(self):
        from verifier.formalize import _parse_llm_json

        data = {"note": 'say "hi"\\n\n\t', "latex": r"\frac{x}{y}", "symbol": "ℝ"}
        assert _parse_llm_json(json.dumps(data)) == data
        assert _parse_llm_json('{"note":"a\nb"}') == {"note": "a\nb"}

    async def test_recovers_on_second_retry(self):
        from verifier.formalize import formalize_steps

        replies = ['{"steps": [1 2]}', '{"steps": }', '[{"kind":"claim","prop":"a ≤ b"}]']
        llm = AsyncMock(side_effect=replies)
        with patch("verifier.formalize.acompletion", llm):
            steps = await formalize_steps(REAL, _steps(1), AgentConfig())
        assert steps[0].prop == "a ≤ b"
        assert llm.await_count == 3
        original = llm.call_args_list[0].kwargs["messages"]
        for i, error in enumerate(("Expecting ',' delimiter", "Expecting value"), 1):
            messages = llm.call_args_list[i].kwargs["messages"]
            assert messages[:2] == original
            assert messages[-2]["content"] == replies[i - 1]
            prompt = messages[-1]["content"]
            assert error in prompt and "RFC 8259" in prompt
            assert "quotes" in prompt and "backslashes" in prompt

    async def test_stops_after_two_retries(self):
        import pytest

        from verifier.formalize import formalize_statement

        llm = AsyncMock(side_effect=["no JSON", '{"goal":', '{"goal": }'])
        with (
            patch("verifier.formalize.acompletion", llm),
            pytest.raises(json.JSONDecodeError, match="Expecting value"),
        ):
            await formalize_statement("test", AgentConfig())
        assert llm.await_count == 3

    async def test_local_repair_avoids_extra_request(self):
        from verifier.formalize import formalize_statement

        llm = AsyncMock(return_value=r'[{"binders":"(x : ℝ)", "goal":"x \le 1",},]')
        with patch("verifier.formalize.acompletion", llm):
            statement = await formalize_statement("test", AgentConfig())
        assert statement.goal == r"x \le 1"
        llm.assert_awaited_once()

    def test_missing_separator_is_not_absorbed_into_a_string(self):
        import pytest

        from verifier.formalize import _parse_llm_json

        for raw in ['{"goal":"x" "binders":"y"}', '["x" "y"]']:
            with pytest.raises(json.JSONDecodeError):
                _parse_llm_json(raw)


def _pin_fake_project(project):
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.36.0")
    manifest = {"packages": [{"name": "mathlib", "rev": "fake-revision"}]}
    (project / "lake-manifest.json").write_text(json.dumps(manifest))


async def test_cached_batch_preserves_report(fake_lean, tmp_path, monkeypatch):
    from verifier import lean_cache

    _pin_fake_project(fake_lean)
    monkeypatch.setenv("FAKE_LEAN_PROVED", "step_2,step_3_refuted,conclusion")
    data = {
        "steps": [
            {"kind": "wlog", "assumes": ["0 ≤ n"]},
            {"kind": "claim", "prop": "0 ≤ n"},
            {"kind": "claim", "prop": "n > 0", "counterexample": {"n": "0"}},
            {"kind": "claim", "prop": "n = 1"},
        ]
    }
    settings = _lean(fake_lean, tmp_path)
    config = AgentConfig(output_dir=tmp_path)
    llm = _llm(*[data, {"steps": []}, {"steps": []}] * 2)
    with (
        patch.object(lean_cache, "CACHE", tmp_path / "cache.json"),
        patch("verifier.formalize.acompletion", llm),
    ):
        cold = await verify_solution(INT, _steps(4), config, settings)
        warm = await verify_solution(INT, _steps(4), config, settings)
    assert cold == warm
    assert not warm.proof_verified
    assert [s.verdict for s in warm.steps] == [
        Verdict.UNDECIDED,
        Verdict.VERIFIED,
        Verdict.ERROR_FOUND,
        Verdict.UNDECIDED,
    ]
    events = json.loads((tmp_path / "timings.json").read_text())
    assert sum(e["name"] == "typecheck.lean" and e["mathlib_loaded"] for e in events) == 1
    assert {e["name"] for e in events if e["stage"] == "cache"} == {
        "typecheck.lean",
        "verify.lean",
        "refute.lean",
    }


async def test_eight_steps_use_two_loads_then_zero(fake_lean, tmp_path, monkeypatch):
    from verifier import lean_cache

    _pin_fake_project(fake_lean)
    proved = [f"step_{n}" for n in range(1, 9)] + ["conclusion", "problem"]
    monkeypatch.setenv("FAKE_LEAN_PROVED", ",".join(proved))
    data = {"steps": [{"kind": "claim", "prop": f"n + {i} = {i} + n"} for i in range(1, 9)]}
    reports = []
    with (
        patch.object(lean_cache, "CACHE", tmp_path / "cache.json"),
        patch("verifier.formalize.acompletion", _llm(data, data)),
    ):
        for loads in (2, 0):
            report = await verify_solution(
                INT, _steps(8), AgentConfig(output_dir=tmp_path), _lean(fake_lean, tmp_path)
            )
            reports.append(report)
            log = tmp_path / "timings.json"
            assert sum(e["mathlib_loaded"] for e in json.loads(log.read_text())) == loads
            log.unlink()
    assert reports[0] == reports[1] and reports[0].proof_verified


async def test_timeout_and_environment_invalidation(fake_lean, tmp_path, monkeypatch):
    from verifier import lean_cache
    from verifier.lean_runner import run_lean

    _pin_fake_project(fake_lean)
    path = tmp_path / "lean" / "verify.lean"
    cache = tmp_path / "cache.json"
    source = build_verification_file(INT, []).source
    with patch.object(lean_cache, "CACHE", cache):
        monkeypatch.setenv("FAKE_LEAN_SLEEP", "2")
        assert (await run_lean(source, path, fake_lean, 0.1)).timed_out
        assert not cache.exists()
        monkeypatch.setenv("FAKE_LEAN_SLEEP", "0")
        await run_lean(source, path, fake_lean, 10)
        assert not lean_cache.Check(source, fake_lean).source
        assert lean_cache.Check(
            source.replace("maxHeartbeats ", "maxHeartbeats 1"), fake_lean
        ).source
        (fake_lean / "lean-toolchain").write_text("changed")
        assert lean_cache.Check(source, fake_lean).source
        _pin_fake_project(fake_lean)
        manifest = fake_lean / "lake-manifest.json"
        manifest.write_text(manifest.read_text().replace("fake-revision", "changed"))
        assert lean_cache.Check(source, fake_lean).source


async def test_speculation_reuses_only_unchanged_input(tmp_path):
    from verifier import speculation

    steps = _steps(1)
    cfg = AgentConfig(output_dir=tmp_path)
    result = [FormalStep(1, "claim", "0 = 0")]
    with patch("verifier.speculation.formalize_steps", AsyncMock(return_value=result)) as model:
        speculation.start("job", INT, steps, cfg)
        assert await speculation.take("job", INT, steps, cfg) == result
        assert await speculation.take("job", INT, steps, cfg) is None
        model.assert_awaited_once()
        speculation.start("job", INT, steps, cfg)
        assert await speculation.take("job", REAL, steps, cfg) is None
