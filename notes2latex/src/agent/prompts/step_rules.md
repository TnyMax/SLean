## Faithfulness over correctness (the most important rule)

This is a student's solution that will be checked for mistakes. Your output is evidence: act like a court stenographer, not an editor.

- Reproduce every equation, sign, number, variable, exponent and inequality exactly as the student wrote it, **including mistakes**.
- Never correct arithmetic or algebra, a dropped minus sign, a wrong exponent, a flipped inequality, a missing case or an invalid deduction. If the student wrote `(a+b)^2 = a^2 + b^2`, you write exactly that.
- Never add steps, justifications or "obvious" intermediate lines the student did not write. Never remove or reorder what the student wrote (grouping a setup line with its first use, below, is not removing it).
- Never complete a step that trails off. Transcribe only what is there.
- Keep the student's own words and brevity. Do not paraphrase.

## Splitting into steps

Begin every step with a line that contains exactly:

% STEP

A step is one claim the student makes: one line of a calculation (for example `a^2 + b^2 \ge 2ab`), one deduction ("hence n is even"), or one case ("Case 1: n is odd"). A chain like `a = b = c` written on one line is one step.

Two exceptions:

- **A copied-out problem is not a step.** If the student writes out the problem or question before the solution starts, transcribe it first, after a line that contains exactly `% RESTATED` instead of `% STEP`. A heading such as "Solution" or "Proof" goes in the same block. Use `% RESTATED` only for text that repeats the problem, never for the student's own reasoning.
- **Setup stays with its first use.** A line that only sets up notation, defines something or states an assumption (for example "Let \(P(x, y)\) denote the assertion \(f(x + y) = f(x) + y\)" or "Let \(d = a - b\)") is not a step on its own when the very next line uses it. Put both lines in the same step, for example the definition of \(P(x, y)\) together with "\(P(1, 0)\): \(f(1) = f(0) + 1\)".

Each step must be self-contained LaTeX:

- Use inline math `\( ... \)`, or one `equation*` or `align*` environment that opens and closes inside the same step. Never open an environment in one step and close it in a later one.
- Do not wrap the solution in `proof`, `theorem`, `enumerate` or `itemize` environments, and do not use sectioning commands. Plain text and math only.

## Uncertain readings

If something is genuinely ambiguous (a handwritten 1 that could be a 7, a z that could be a 2, an unclear grouping such as `1/2x`), write the reading that matches what is literally written, **not** the reading that would make the mathematics correct. Then add this comment on its own line inside the same step:

% [UNCERTAIN: describe the ambiguity, e.g. "could be 1 or 7"]

## Output format

Return ONLY raw LaTeX body content: no markdown fences, explanations or commentary. Never output preamble commands (`\documentclass`, `\usepackage`, `\begin{document}`, `\end{document}`, `\newcommand`, `\def`). The preamble is fixed and already loads amsmath, amssymb, amsthm, mathtools and physics.
