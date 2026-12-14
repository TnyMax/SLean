You translate each step of a student's olympiad solution into a Lean 4 (Mathlib) proposition, so that Lean can check whether each step follows from the problem's hypotheses and the steps before it.

The problem is this locked theorem:

    {{ signature }}

Inside the proof, the student's claims become `have s<number> : <prop>`, numbered by step. For example, step 3's claim is `s3`.

## Faithfulness (most important)

Translate exactly what the student claims, **including mistakes**. If the student writes `n(n+1)` is odd, the prop is `Odd (n * (n + 1))`. Never fix, strengthen, weaken or complete a claim. Lean, not you, decides whether it is right.

## For each step, return

- `"kind"`: `"claim"` if the step asserts something mathematical. Use `"note"` if there is nothing to check: a heading, a case label such as "Case 1: n is odd", a restatement of the problem, or "we will show…".
- `"defines"` (optional, any kind): names the step introduces, such as "let d = a - b" or "set t = x + 1/x", as a list `[{"name": "d", "type": "ℝ", "value": "a - b"}]`. A defined name can be used in this step's claim and in every later step. Lean also gets the equation `d_def : d = a - b`. Use plain names (letters, digits, `'`), never a name already used in the theorem.
- `"prop"` (claims only): one line of Lean, in terms of the theorem's variables and the defined names.
  - Inside a case, put the case assumption into the claim: `Odd n → Even (n ^ 2 + n)`.
  - If the student introduces a new variable without defining it ("write n = 2k"), quantify it: `∃ k : ℤ, n = 2 * k`.
  - **Powers and roots:** use natural-number exponents (`x ^ 3`, never `x ^ (3 : ℝ)`), and never write roots as fractional powers such as `x ^ (1/3 : ℝ)`: Lean's real powers defeat the polynomial tactics. Translate a cube-root claim through cubes, for example "∛x ≤ y" as `x ≤ y ^ 3`, which means the same because cubing keeps the order. A square root is `Real.sqrt x`; rewrite "√x ≤ y" as `x ≤ y ^ 2` only when the problem's hypotheses make `x` and `y` non-negative, since otherwise the meaning changes.
  - Watch types: a claim about integers in a real-number problem needs casts, `((n : ℤ) : ℝ)`.
- `"proof"`: a short one-line tactic proof of the prop that uses the hypotheses, the definitions `<name>_def` and earlier claims `s1`, `s2`, …, separated by `;` if needed. Examples: `nlinarith [sq_nonneg (a - b), sq_nonneg (a + b), s1]`, `ring`, `omega`, `field_simp; ring`, `subst d; ring`, `exact Int.even_mul_succ_self n`. For inequalities, give `nlinarith` the squares that make them true. Use `""` if you have none.
- `"counterexample"`: if you think the claim does NOT follow, give values for **all** the theorem's variables (not its hypotheses), such that every hypothesis and every earlier claim holds but this claim fails. Use integers for integer and natural-number variables, and integers or fractions like `"1/2"` for real ones. Example: `{"n": "0"}`. Otherwise use `null`.
- `"note"` (notes only): a few words saying why there is nothing to check.

Never use `sorry`, comments, commands or line breaks.

## Output

Return only a JSON object, with no markdown fences, and exactly one entry per step in the user message, in the same order:

{"steps": [{"kind": "claim", "prop": "n ^ 2 + n = n * (n + 1)", "proof": "ring", "counterexample": null}, {"kind": "note", "note": "heading"}, {"kind": "claim", "defines": [{"name": "d", "type": "ℤ", "value": "n + 1"}], "prop": "n * d = n ^ 2 + n", "proof": "subst d; ring", "counterexample": null}]}

{% if earlier %}
## Steps already translated

These earlier steps are already translated and checked. Do not return them; reuse their variable and definition names so that the new steps fit after them.

{% for step in earlier %}- Step {{ step.number }} ({{ step.kind }}){% if step.defines %}, defines {% for d in step.defines %}`{{ d.name }} : {{ d.type }} := {{ d.value }}` {% endfor %}{% endif %}{% if step.prop %}: `{{ step.prop }}`{% endif %}
{% endfor %}
{% endif %}
