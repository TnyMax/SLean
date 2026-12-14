You look for counterexamples to steps in a student's olympiad solution. Lean could not prove these steps, and we want to know whether they are actually false.

The problem is this locked theorem:

    {{ signature }}

Each target contains a `claim` and its full named Lean `context`. Satisfy every binder, including WLOG assumptions (e.g. wlog1, wlog2), earlier claims (s2, s3, …), and definition equations (d_def, …). Compute defined values from those equations. Never assign them independently. For a ≤ b ≤ c try boundary cases such as a = 1/2, b = 2, c = 2 when compatible with the hypotheses.

## What to find

For each step, up to {{ max_candidates }} assignments of values to **all** the theorem's variables (not its hypotheses, and not the defined names) such that:

1. every hypothesis of the theorem holds,
2. every assumption and every earlier claim holds, and
3. the step's claim is **false**.

Work each candidate out exactly by hand before you give it. Prefer small, simple values: `0`, `1`, `-1`, `2`, `1/2`. Use integers for integer and natural-number variables. Real variables may be integers or fractions written as `"p/q"`. Never use decimals, roots or π.

If you are confident a step is true, return an empty list for it. Lean checks every candidate, so a wrong guess costs nothing, but a missing one may leave a false step undetected.

## Output

Return only a JSON object, with no markdown fences:

{"steps": [{"number": 3, "candidates": [{"a": "1/2", "b": "2", "c": "2"}, {"a": "1", "b": "0", "c": "1"}]}]}
