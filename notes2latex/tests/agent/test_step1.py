"""Tests for Step 1: error-preserving transcription, step splitting and the fidelity guard."""

import json
from unittest.mock import AsyncMock, patch

from agent.config import AgentConfig
from agent.graph import run_pipeline
from agent.utils.fidelity import fix_is_faithful, math_fingerprint
from agent.utils.steps import STEPS_FILENAME, split_steps
from compiler.compiler import CompilerResult, LatexError

OK = CompilerResult(success=True, pdf_path=None, errors=[], log_output="")
BROKEN = CompilerResult(
    success=False,
    pdf_path=None,
    errors=[LatexError(line=3, message="Missing } inserted.")],
    log_output="",
)


class TestFidelityGuard:
    def test_syntax_only_fixes_are_accepted(self):
        pairs = [
            (r"\( \frac{a}{b \)", r"\( \frac{a}{b} \)"),  # missing brace
            (r"$x^2 - 3 = 0$", r"\( x^{2} - 3 = 0 \)"),  # delimiters and grouping
            (r"a \leq b", r"a \le b"),  # synonym
            (
                "\\begin{align*}\na &= b \\\\\nc &= d",
                "\\begin{align*}\na &= b \\\\\nc &= d\n\\end{align*}",
            ),
            (r"\left( x \right)", r"(x)"),  # sizing commands
        ]
        for before, after in pairs:
            assert fix_is_faithful(before, after), (before, after)

    def test_math_changes_are_rejected(self):
        pairs = [
            (r"\( x = -3 \)", r"\( x = 3 \)"),  # dropped minus sign "fixed"
            (r"\( x^2 \)", r"\( x^3 \)"),  # exponent
            (r"\( a \le b \)", r"\( a \ge b \)"),  # flipped inequality
            (r"\( (a+b)^2 = a^2 + b^2 \)", r"\( (a+b)^2 = a^2 + 2ab + b^2 \)"),  # completed
        ]
        for before, after in pairs:
            assert not fix_is_faithful(before, after), (before, after)

    def test_lost_step_marker_or_uncertain_flag_is_rejected(self):
        before = "% STEP\n\\( a = b \\)\n% [UNCERTAIN: 1 or 7]\n% STEP\n\\( b = c \\)"
        assert not fix_is_faithful(before, before.replace("% STEP\n\\( b", "\\( b"))
        assert not fix_is_faithful(before, before.replace("% [UNCERTAIN: 1 or 7]\n", ""))

    def test_fingerprint_ignores_comments(self):
        assert math_fingerprint("x + 1 % a comment") == math_fingerprint("x+1")


class TestSplitSteps:
    def test_numbers_steps_across_pages(self):
        body = (
            "% ====== Page 1 ======\n% STEP\n\\( a = 1 \\)\n% STEP\n\\( b = 2 \\)\n\n"
            "% ====== Page 2 ======\n% STEP\n\\( c = 3 \\)"
        )
        steps = split_steps(body)
        assert [(s.number, s.page, s.latex) for s in steps] == [
            (1, 1, r"\( a = 1 \)"),
            (2, 1, r"\( b = 2 \)"),
            (3, 2, r"\( c = 3 \)"),
        ]

    def test_content_before_first_marker_is_kept(self):
        body = "% ====== Page 2 ======\nthe rest of a step\n% STEP\n\\( d = 4 \\)"
        assert [s.latex for s in split_steps(body)] == ["the rest of a step", r"\( d = 4 \)"]

    def test_uncertain_comments_stay_inside_their_step(self):
        body = "% STEP\n\\( x = 7 \\)\n% [UNCERTAIN: 7 or 1]"
        assert split_steps(body)[0].latex == "\\( x = 7 \\)\n% [UNCERTAIN: 7 or 1]"

    def test_no_markers_falls_back_to_one_step_per_page(self):
        assert len(split_steps("% ====== Page 1 ======\n\\( a = b \\)")) == 1


class TestPrompts:
    def test_both_prompts_include_the_shared_rules(self):
        config = AgentConfig()
        for prompt in (
            config.render_transcribe_prompt(page_number=1, open_envs=[]),
            config.render_transcribe_text_prompt(),
        ):
            assert "% STEP" in prompt
            assert "including mistakes" in prompt
            assert "{{" not in prompt


class TestPipeline:
    async def test_text_path_writes_steps(self, tmp_path):
        config = AgentConfig(output_dir=tmp_path / "out")
        latex = "% STEP\n\\( a^2 \\ge 0 \\)\n% STEP\n\\( a \\ge 0 \\)"

        with (
            patch("agent.graph.transcribe_text", new_callable=AsyncMock) as mock_text,
            patch("agent.graph.transcribe_page", new_callable=AsyncMock) as mock_page,
            patch("agent.graph.compile_latex", return_value=OK),
        ):
            mock_text.return_value = latex
            result = await run_pipeline([], config, typed_text="a^2 >= 0\na >= 0")

        mock_page.assert_not_called()
        assert mock_text.call_args.kwargs["typed_text"] == "a^2 >= 0\na >= 0"
        saved = json.loads((tmp_path / "out" / STEPS_FILENAME).read_text())
        assert [s["latex"] for s in saved["steps"]] == [r"\( a^2 \ge 0 \)", r"\( a \ge 0 \)"]
        assert result["steps"] == saved["steps"]

    async def test_fix_that_changes_math_is_discarded(self, tmp_path):
        from PIL import Image

        img_path = tmp_path / "page.png"
        Image.new("RGB", (50, 50), "white").save(img_path)
        config = AgentConfig(output_dir=tmp_path / "out", max_retries=1)
        wrong_but_faithful = "% STEP\n\\( x = -3 \\)\n% STEP\n\\( \\frac{1}{x \\)"

        with (
            patch("agent.graph.transcribe_page", new_callable=AsyncMock) as mock_page,
            patch("agent.graph.fix_latex", new_callable=AsyncMock) as mock_fix,
            patch("agent.graph.compile_latex", side_effect=[BROKEN, BROKEN, OK]),
        ):
            mock_page.return_value = wrong_but_faithful
            # The "fix" closes the brace but also silently removes the minus sign.
            mock_fix.return_value = "% STEP\n\\( x = 3 \\)\n% STEP\n\\( \\frac{1}{x} \\)"
            result = await run_pipeline([img_path], config)

        mock_fix.assert_called_once()
        assert result["steps"][0]["latex"] == r"\( x = -3 \)"  # the student's minus survives


class TestSmarterSplitting:
    PROBLEM = r"Prove that \(n^2 + n\) is even for every integer \(n\)."

    def test_marked_restatement_is_not_a_step(self):
        body = (
            "% RESTATED\nProve that $n^2+n$ is even.\nSolution.\n"
            "% STEP\n\\( n^2 + n = n(n+1) \\)\n% STEP\nHence it is even."
        )
        steps = split_steps(body)
        assert [s.latex for s in steps] == [r"\( n^2 + n = n(n+1) \)", "Hence it is even."]
        assert [s.number for s in steps] == [1, 2]

    def test_unmarked_copy_of_the_problem_is_dropped(self):
        body = "% STEP\nProve that $n^2+n$ is even for every integer n.\n% STEP\n\\( n^2+n = n(n+1) \\)"
        assert [s.latex for s in split_steps(body, self.PROBLEM)] == [r"\( n^2+n = n(n+1) \)"]

    def test_a_real_first_step_is_kept(self):
        body = "% STEP\n\\( n^2 + n = n(n+1) \\)\n% STEP\nHence even."
        assert len(split_steps(body, self.PROBLEM)) == 2

    def test_fix_may_not_drop_a_restated_marker(self):
        before = "% RESTATED\nProve it.\n% STEP\n\\( a = b \\)"
        assert not fix_is_faithful(before, before.replace("% RESTATED", "% STEP"))

    def test_prompts_get_the_problem_and_the_new_rules(self):
        config = AgentConfig(problem_statement=self.PROBLEM)
        for prompt in (
            config.render_transcribe_text_prompt(),
            config.render_transcribe_prompt(1, []),
        ):
            assert self.PROBLEM in prompt
            assert "% RESTATED" in prompt and "Setup stays with its first use" in prompt
