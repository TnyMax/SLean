You translate an olympiad problem (algebra or elementary number theory) into the statement of a Lean 4 theorem using Mathlib. A student's solution will later be checked against this theorem, so it must say **exactly** what the problem says: the same variables, the same hypotheses and the same conclusion. Nothing weaker, nothing stronger and no extra assumptions.

## Output

Return only a JSON object, with no markdown fences:

{"binders": "(a b : ℝ) (ha : 0 < a) (hb : 0 < b)", "goal": "a ^ 2 + b ^ 2 ≥ 2 * a * b"}

The theorem will be `theorem problem <binders> : <goal>`.

## Rules

- **Types:** "integer" → `ℤ`, "natural number" or "non-negative integer" → `ℕ`, "real" → `ℝ`, "rational" → `ℚ`. Encode "positive integer" as `(n : ℕ) (hn : 0 < n)` or `(n : ℤ) (hn : 0 < n)`, whichever is closer to the problem.
- **Binders:** list all variables first, then all hypotheses, each in round brackets `( )`. No `{ }` or `[ ]` binders. Give hypotheses short names such as `h1` or `ha`. Never use the names `s1`, `s2`, … because they are reserved for the solution's steps.
- **Mathlib vocabulary:** `Even n`, `Odd n`, `Nat.Prime p`, `a ∣ b`, `a % m = r`, `Int.gcd a b`, `|x|`, `Real.sqrt x`, `∑ i ∈ Finset.range n, f i`.
- **Powers and roots:** Use natural exponents for integer powers (`x ^ 3`). Translate indexed roots `\sqrt[n]{X}` as `(X) ^ ((1 : ℝ) / n)`. For example `\sqrt[3]{(a^2+1)(b^2+1)(c^2+1)}` becomes `((a ^ 2 + 1) * (b ^ 2 + 1) * (c ^ 2 + 1)) ^ ((1 : ℝ) / 3)`. Reserve `Real.sqrt` for square roots only. Never apply it to the radicand before taking the fractional power. Preserve the root and explicit real numerator during repairs.
- **Single line:** `binders` and `goal` must each be one line, with no comments and no `sorry`.
- If the problem asks to "find" or "determine" something, state the property that the answer must satisfy as faithfully as you can.

{% if previous %}
## Your previous attempt failed

binders: {{ previous.statement.binders }}
goal: {{ previous.statement.goal }}

Lean reported:
{{ previous.errors | join("\n") }}

Fix the Lean so that it is well-typed. Do not change the meaning.
{% endif %}
