"""Build the Lean 4 files we ask Lean to check.

For every student claim ``k`` we write up to two independent theorems:

* ``step_k``: the claim follows from the problem's hypotheses, the names defined so far,
  any WLOG assumptions and the earlier claims (``s1``, ``s2``, …). Proved -> VERIFIED.
* ``step_k_refuted`` / ``step_k_cex_j``: a *witness* theorem. It fixes concrete values
  with ``let`` (``let a : ℝ := 1/2``, and every definition such as ``let d : ℝ := …``) and
  states that at those values every hypothesis, assumption and earlier claim holds, and
  the claim fails. If Lean proves that, the step is ERROR_FOUND.

Then ``conclusion`` asks whether the official goal follows from all the claims, and
``problem`` chains everything inside the locked theorem (left out when a WLOG assumption
was made, because nothing here proves the assumption). Each theorem is followed by
``#print axioms`` so we can see whether it really needed ``sorry``.

The same pieces are cut into separate files so they can run in parallel: a cheap
type-check file (are the translations valid Lean at all?), a proof file, a refutation
file, and later a counterexample file and a ``plausible`` shadow file.

Everything the LLM writes is untrusted: the student's own text reaches its prompt, and
Lean can run code. So every fragment must pass ``check_fragment`` before it goes in a file.
"""

import re
from dataclasses import dataclass, field
from itertools import combinations, permutations

from verifier.models import Definition, FormalStatement, FormalStep

HEADER = ["import Mathlib", "", "set_option maxHeartbeats 1000000", ""]
STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})

# Parts of the verification file (see build_verification_file).
FOLLOWS, REFUTES, CONCLUSION, PROBLEM = "follows", "refutes", "conclusion", "problem"
ALL_PARTS = frozenset({FOLLOWS, REFUTES, CONCLUSION, PROBLEM})

PARITY = "norm_num [Int.even_iff, Int.odd_iff, Nat.even_iff, Nat.odd_iff]"
# Facts about concrete numbers: evaluate them (min/max need their definitions unfolded).
NUMERIC_TACTICS = ("norm_num", "norm_num [min_def, max_def]", "simp", "decide", PARITY)
MIN_MAX_LEMMAS = "ge_iff_le, gt_iff_lt, le_min_iff, min_le_iff, le_max_iff, max_le_iff"

NUMBER_TYPES = frozenset({"ℕ", "ℤ", "ℚ", "ℝ", "ℂ", "Nat", "Int", "Rat", "Real", "Complex"})
INTEGER_TYPES = frozenset({"ℕ", "ℤ", "Nat", "Int"})
_NATURAL_TYPES = frozenset({"ℕ", "Nat"})
_HINT_TYPES = frozenset({"ℤ", "ℚ", "ℝ", "Int", "Rat", "Real"})  # where sq_nonneg (a - b) helps
_FUNCTION_TYPE = re.compile(r"^[ℕℤℚℝℂ](\s*→\s*[ℕℤℚℝℂ])+$")  # e.g. f : ℝ → ℝ
_NAME = re.compile(r"^[^\W\d][\w']*$")  # a plain Lean identifier such as d, x1 or a'
_REAL_ONLY = re.compile(r"Real\.|√|π|rexp|Complex")  # no ℚ version: skip the shadow check
_UNDECIDABLE = re.compile(r"[∀∃]")  # plausible can't test such a hypothesis
_MIN_MAX = re.compile(r"\b(min|max)\b")
# "∀ x y : ℝ, …" or "∀ (x y : ℝ), …" -> names "x y", type "ℝ", body "…"
_FORALL = re.compile(r"^∀\s*\(?\s*([^\W\d][\w' ]*?)\s*:\s*([^,()]+?)\s*\)?\s*,\s*(.+)$")
_COUNTEREXAMPLE_LINE = re.compile(r"^\s*([^\W\d][\w']*)\s*:=\s*(.+?)\s*$", re.MULTILINE)

# Anything that could start a new command, run code, or fake a proof.
_FORBIDDEN = re.compile(
    r"#(eval|print|check|exit|reduce|synth|guard\w*|help|find|time|where|lint|widget|html)\b"
    r"|@\["
    r"|\b(sorry|admit|axiom|axioms|native_decide|run_cmd|run_tac|run_elab|run_meta|unsafe"
    r"|implemented_by|extern|import|elab|elab_rules|macro|macro_rules|syntax|notation"
    r"|set_option|open|namespace|section|end|theorem|lemma|def|example|instance|abbrev"
    r"|attribute|opaque|initialize|builtin_initialize|IO|dbg_trace|plausible)\b"
)


class UnsafeLeanError(ValueError):
    """An LLM- or user-written fragment we refuse to put in a Lean file."""


def check_fragment(text: str | None, what: str) -> str:
    """Return *text* stripped, or raise if it is empty, multi-line or contains a command."""
    if text is None:
        raise UnsafeLeanError(f"{what} is empty (LLM returned None)")
    text = text.strip()
    if not text:
        raise UnsafeLeanError(f"{what} is empty")
    if "\n" in text or "\r" in text:
        raise UnsafeLeanError(f"{what} must be a single line")
    if any(token in text for token in ("--", "/-", "-/", "#", "`")):
        raise UnsafeLeanError(f"{what} contains a comment or command")
    if match := _FORBIDDEN.search(text):
        raise UnsafeLeanError(f"{what} contains forbidden Lean: {match.group(0)!r}")
    return text


def check_name(text: str) -> str:
    """A name the student defines must be a plain identifier (it is pasted into binders)."""
    text = text.strip()
    if not _NAME.match(text):
        raise UnsafeLeanError(f"{text!r} is not a valid Lean name")
    return check_fragment(text, "Name")


def check_statement(statement: FormalStatement) -> FormalStatement:
    """Validate a formal statement; binders may be empty (a problem with no variables)."""
    binders = (
        check_fragment(statement.binders, "Binders") if (statement.binders or "").strip() else ""
    )
    return FormalStatement(binders=binders, goal=check_fragment(statement.goal, "Goal"))


# ---------------------------------------------------------------------------
# Reading the binders: which names are variables, and which are hypotheses
# ---------------------------------------------------------------------------


@dataclass
class Variable:
    name: str
    type: str


def binder_groups(binders: str) -> list[tuple[list[str], str]]:
    """``(a b : ℝ) (ha : 0 < a)`` -> ``[(["a", "b"], "ℝ"), (["ha"], "0 < a")]``."""
    groups, depth, start = [], 0, 0
    for i, char in enumerate(binders):
        if char == "(":
            depth += 1
            if depth == 1:
                start = i + 1
        elif char == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                names, colon, type_ = binders[start:i].partition(":")
                if colon:
                    groups.append((names.split(), type_.strip()))
    return groups


def _is_variable_type(type_: str) -> bool:
    return type_ in NUMBER_TYPES or bool(_FUNCTION_TYPE.match(type_))


def binder_variables(binders: str) -> list[Variable]:
    """Every variable of the problem, in order: ``(a b : ℝ) (ha : 0 < a)`` -> a, b."""
    return [
        Variable(name, type_)
        for names, type_ in binder_groups(binders)
        if _is_variable_type(type_)
        for name in names
    ]


def binder_hypotheses(binders: str) -> list[tuple[str, str]]:
    """Every hypothesis of the problem: ``(ha : 0 < a)`` -> ``("ha", "0 < a")``."""
    return [
        (name, type_)
        for names, type_ in binder_groups(binders)
        if not _is_variable_type(type_)
        for name in names
    ]


def witness_values(binders: str, values: dict[str, str]) -> dict[str, str] | None:
    """The values of a counterexample candidate, in declaration order, or None if unusable.

    Unusable: a variable has no value, or an integer variable gets a fraction or a natural
    number a negative value (Lean would round or reject it, and we would then show the
    student a value that was never tested).
    """
    used = {}
    for variable in binder_variables(binders):
        value = str(values.get(variable.name, "")).strip()
        if not value:
            return None
        if variable.type in INTEGER_TYPES and re.search(r"[./]", value):
            return None
        if variable.type in _NATURAL_TYPES and value.startswith("-"):
            return None
        used[variable.name] = value
    return used


# ---------------------------------------------------------------------------
# What a step can see
# ---------------------------------------------------------------------------


@dataclass
class Scope:
    """Everything available to the step being checked, besides the problem's own binders."""

    definitions: list[Definition] = field(default_factory=list)  # from this step and earlier
    hypotheses: list[tuple[str, str]] = field(default_factory=list)  # (name, prop), in order
    claims: dict[str, FormalStep] = field(default_factory=dict)  # "s2" -> the step it came from


def assumption_names(steps: list[FormalStep]) -> list[tuple[int, str, str]]:
    """``(step number, name, prop)`` for every WLOG assumption: wlog1, wlog2, … in order."""
    found = []
    for step in steps:
        for prop in step.assumes:
            found.append((step.number, f"wlog{len(found) + 1}", prop))
    return found


def scope_of(steps: list[FormalStep], step_number: int, claims: bool = True) -> Scope:
    """What step *step_number* may use: definitions and assumptions made up to and including
    this step, and (if *claims*) every earlier claim as ``s<k>``."""
    scope = Scope()
    assumptions = {}
    for number, name, prop in assumption_names(steps):
        assumptions.setdefault(number, []).append((name, prop))
    for step in steps:
        if step.number > step_number:
            break
        scope.definitions.extend(step.defines)
        scope.hypotheses.extend(assumptions.get(step.number, []))
        if claims and step.kind == "claim" and step.number < step_number:
            scope.hypotheses.append((f"s{step.number}", step.prop))
            scope.claims[f"s{step.number}"] = step
    return scope


def step_context(statement: FormalStatement, scope: Scope) -> str:
    """Binders for a step theorem: the problem's, then definitions, then hypotheses.

    Definitions come first because they only use the problem's variables (and earlier
    definitions), while assumptions and claims may use the defined names.
    """
    definitions = [f"({d.name} : {d.type}) ({d.name}_def : {d.name} = {d.value})" for d in scope.definitions]  # fmt: skip
    hypotheses = [f"({name} : {prop})" for name, prop in scope.hypotheses]
    return _join(statement.binders, *definitions, *hypotheses)


# ---------------------------------------------------------------------------
# Tactics
# ---------------------------------------------------------------------------


def square_hints(names: list[str]) -> str:
    """``sq_nonneg`` facts for nlinarith: squares of the given names and their differences."""
    names = names[:4]  # more hints make nlinarith slower, not smarter
    terms = names + [f"{a} - {b}" for a, b in combinations(names, 2)]
    if len(names) <= 2:
        terms += [f"{a} + {b}" for a, b in combinations(names, 2)]
    return ", ".join(f"sq_nonneg ({term})" for term in terms)


def hint_names(statement: FormalStatement, scope: Scope) -> list[str]:
    """Names worth squaring for this step: only those actually in its scope."""
    names = [v.name for v in binder_variables(statement.binders) if v.type in _HINT_TYPES]
    return names + [d.name for d in scope.definitions if d.type in _HINT_TYPES]


def lemma_instances(statement: FormalStatement, scope: Scope) -> list[str]:
    """Apply earlier universal claims to the names in scope.

    For ``s2 : ∀ x y : ℝ, x * y ≥ 1 → P x y`` and names a, b, c, d this gives
    ``s2 a b (by assumption)``, ``s2 c d (by assumption)``, … Each premise is looked up
    among the hypotheses (students usually prove ``a * b ≥ 1`` as an earlier step), so an
    instance whose premise isn't there simply fails and is skipped.
    """
    typed = [(v.name, v.type) for v in binder_variables(statement.binders)]
    typed += [(d.name, d.type) for d in scope.definitions]
    instances = []
    for name, prop in scope.hypotheses:
        if not (match := _FORALL.match(prop)):
            continue
        arity, type_ = len(match.group(1).split()), match.group(2)
        premises = " (by assumption)" * _top_level_arrows(match.group(3))
        candidates = [n for n, t in typed if t == type_][:4]
        for args in list(permutations(candidates, arity))[:12]:
            instances.append(f"{name} {' '.join(args)}{premises}")
    return instances


def _top_level_arrows(text: str) -> int:
    """How many premises ``A → B → C`` has: arrows outside any brackets."""
    depth, count = 0, 0
    for char in text:
        depth += char in "([{⟨"
        depth -= char in ")]}⟩"
        count += char == "→" and depth == 0
    return count


def proof_tactics(statement: FormalStatement, scope: Scope, prop: str) -> tuple[str, ...]:
    """The waterfall tried after the LLM's own proof for one step.

    Each must close the goal by itself. Cheap tactics come first: if a slow one uses up
    Lean's time budget (maxHeartbeats), Lean stops the whole proof and nothing after it is
    tried. Folding a definition back (``rw [← d_def]`` turns ``(a + b + c) / 3`` into ``d``)
    keeps polynomials small; substituting it (``subst_vars``) expands them, so that is last.
    """
    hints = square_hints(hint_names(statement, scope))
    nl = f"nlinarith [{hints}]" if hints else "nlinarith"
    fold = "".join(f"(try rw [← {d.name}_def]); " for d in scope.definitions)
    text = step_context(statement, scope) + " " + prop

    tactics = ["norm_num", "simp_all", "omega", "ring_nf", "linarith", "positivity"]
    tactics.append("(field_simp; ring_nf)")
    if scope.definitions:
        tactics += [f"({fold}ring_nf)", f"({fold}linarith)", "(subst_vars; ring_nf)"]
    if _MIN_MAX.search(text):
        unfold = f"simp only [{MIN_MAX_LEMMAS}] at *; (try casesm* _ ∧ _)"
        tactics += [f"({unfold}; linarith)", f"({unfold}; {nl})"]
    # Earlier lemmas applied to the names in scope, each kept only if it can be built.
    instances = "; ".join(
        f"(try have inst{k} := {term})"
        for k, term in enumerate(lemma_instances(statement, scope), 1)
    )
    if instances:
        tactics.append(f"({instances}; linarith)")
    if scope.definitions:
        tactics.append(f"({fold}{nl})")
    tactics += [nl, f"(ring_nf; {nl})", f"(field_simp; {nl})"]
    if instances:  # nlinarith also multiplies pairs of them (the mul_le_mul step)
        tactics += [f"({instances}; {fold}nlinarith)", f"({instances}; {fold}{nl})"]
    if scope.definitions:
        tactics.append(f"(subst_vars; {nl})")
    tactics.append("grind")
    return tuple(tactics)


def fact_tactics(prop: str, own_proof: str = "") -> tuple[str, ...]:
    """Prove a hypothesis or earlier claim at a concrete witness (after the lets are unfolded).

    Most such facts are plain numbers (``0 < 1/2``); an earlier universal claim
    (``∀ x y : ℝ, …``) is proved again, first with the proof the LLM gave for it.
    """
    match = _FORALL.match(prop)
    # A number fact: evaluate it first. A universal claim: its own proof is the best bet.
    tactics = [own_proof, *NUMERIC_TACTICS] if match else [*NUMERIC_TACTICS, own_proof]
    if match:
        names = match.group(1).split()
        intro = f"intro {' '.join(names)}; intros"
        hints = square_hints(names)
        tactics += [f"({intro}; ring_nf)", f"({intro}; positivity)", f"({intro}; nlinarith [{hints}])"]  # fmt: skip
    tactics.append("grind")
    return tuple(t for t in tactics if t)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


@dataclass
class Declaration:
    name: str
    role: str  # "typecheck" | "follows" | "refutes" | "conclusion" | "problem" | "shadow"
    step: int  # step number, 0 for conclusion/problem
    header_line: int  # 1-based line of "theorem …"; errors here mean bad formalization
    last_line: int  # 1-based, inclusive; covers the proof and the #print axioms line


@dataclass
class LeanFile:
    source: str
    declarations: list[Declaration]


class _FileBuilder:
    def __init__(self) -> None:
        self.lines = list(HEADER)
        self.declarations: list[Declaration] = []

    def add(
        self, name: str, role: str, step: int, header: str, proof: list[str], axioms: bool = True
    ) -> None:
        start = len(self.lines) + 1
        # The statement may span several lines (witness theorems); the proof starts after it.
        self.lines.extend((header + " :=").split("\n"))
        self.lines.append("  by")
        self.lines.extend("    " + tactic for tactic in proof)
        if axioms:
            self.lines.append(f"#print axioms {name}")
        self.declarations.append(Declaration(name, role, step, start, len(self.lines)))
        self.lines.append("")

    def comment(self, text: str) -> None:
        self.lines.extend([f"-- {text}", ""])

    def build(self) -> LeanFile:
        return LeanFile(source="\n".join(self.lines), declarations=self.declarations)


def build_statement_check(statement: FormalStatement) -> str:
    """A file that only asks Lean whether the statement is well-formed."""
    return "\n".join([*HEADER, f"{statement.signature()} :=", "  by sorry", ""])


def build_typecheck_file(
    statement: FormalStatement, steps: list[FormalStep], only: int | None = None
) -> LeanFile:
    """Is each translation valid Lean? Fast: no proof search, every proof is ``sorry``.

    Earlier *claims* are left out of the context on purpose, so one bad claim can't make
    the following steps look bad too. Definitions and assumptions stay in (and are checked
    here), because later steps use them.
    """
    builder = _FileBuilder()
    for step in steps:
        if only is not None and step.number != only:
            continue
        if step.kind == "claim" or step.defines or step.assumes:
            context = step_context(statement, scope_of(steps, step.number, claims=False))
            goal = step.prop if step.kind == "claim" else "True"
            name = f"typecheck_{step.number}"
            builder.add(name, "typecheck", step.number, _theorem(name, context, goal), ["sorry"], axioms=False)  # fmt: skip
    return builder.build()


def build_verification_file(
    statement: FormalStatement,
    steps: list[FormalStep],
    parts: frozenset[str] = ALL_PARTS,
    numbers: set[int] | None = None,
) -> LeanFile:
    """Theorems for the claims in *numbers* (all if None), limited to the given *parts*.

    Every claim keeps all earlier claims as hypotheses, even ones not checked in this
    file, so the result for a step never depends on how the work is split into files.
    """
    builder = _FileBuilder()
    has_variables = bool(binder_variables(statement.binders))

    for step in steps:
        if step.kind != "claim" or (numbers is not None and step.number not in numbers):
            continue
        n = step.number
        scope = scope_of(steps, n)
        if FOLLOWS in parts:
            tactics = proof_tactics(statement, scope, step.prop)
            header = _theorem(f"step_{n}", step_context(statement, scope), step.prop)
            builder.add(f"step_{n}", FOLLOWS, n, header, [_first(step.proof, tactics)])
        if REFUTES in parts:
            # The LLM's own counterexample, if any; a step with no variables needs none.
            values = witness_values(statement.binders, step.counterexample)
            if (step.counterexample and values) or not has_variables:
                header, proof = witness_theorem(f"step_{n}_refuted", statement, steps, step, values or {})  # fmt: skip
                builder.add(f"step_{n}_refuted", REFUTES, n, header, proof)

    everything = scope_of(steps, max((s.number for s in steps), default=0) + 1)
    if CONCLUSION in parts:
        tactics = proof_tactics(statement, everything, statement.goal)
        header = _theorem("conclusion", step_context(statement, everything), statement.goal)
        builder.add("conclusion", CONCLUSION, 0, header, [_first("assumption", tactics)])
    if PROBLEM in parts:
        if any(s.assumes for s in steps):
            builder.comment(
                "`theorem problem` is not assembled: the solution assumes something without "
                "proof (WLOG), and nothing here proves that the assumption loses no generality."
            )
        else:
            builder.add("problem", PROBLEM, 0, statement.signature(), [*_chain(steps), "apply conclusion <;> assumption"])  # fmt: skip
    return builder.build()


def witness_theorem(
    name: str,
    statement: FormalStatement,
    steps: list[FormalStep],
    step: FormalStep,
    values: dict[str, str],
) -> tuple[str, list[str]]:
    """Keep the conjunction in the theorem type and prove its facts in dependency order."""
    scope = scope_of(steps, step.number)
    lets = [f"let {v.name} : {v.type} := {values[v.name]}" for v in binder_variables(statement.binders)]  # fmt: skip
    lets += [f"let {d.name} : {d.type} := {d.value}" for d in scope.definitions]

    facts = [(n, p, "") for n, p in binder_hypotheses(statement.binders)]
    facts += [(n, p, c.proof if (c := scope.claims.get(n)) else "") for n, p in scope.hypotheses]
    conjuncts = [f"({prop})" for _, prop, _ in facts] + [f"¬ ({step.prop})"]

    header = "\n".join([f"theorem {name} :", *(f"    {line}" for line in lets), "    " + " ∧ ".join(conjuncts)])  # fmt: skip
    # Repeat the lets locally so earlier facts can be referenced by name. The final
    # conjunction is definitionally equal to the let-bound theorem statement.
    proof = list(lets)
    for d in scope.definitions:
        proof.append(f"have {d.name}_def : {d.name} = {d.value} := rfl")
    names = [v.name for v in binder_variables(statement.binders)]
    names.extend(d.name for d in scope.definitions)
    unfold = ", ".join(names)

    def numeric(tactics: tuple[str, ...]) -> str:
        if unfold:
            tactics = (f"norm_num [{unfold}, min_def, max_def]", *tactics)
        return _first("", tactics)

    for fact_name, prop, own_proof in facts:
        tactics = fact_tactics(prop, own_proof)
        script = _first("", tactics) if _FORALL.match(prop) else numeric(tactics)
        proof.extend([f"have {fact_name} : {prop} := by", "  " + script])
    proof.append(f"have h_failure : ¬ ({step.prop}) := by")
    proof.append("  " + numeric((*NUMERIC_TACTICS, "(push_neg; norm_num)")))
    if facts:
        terms = ", ".join([n for n, _, _ in facts] + ["h_failure"])
        proof.append("change " + " ∧ ".join(conjuncts))
        proof.append(f"exact ⟨{terms}⟩")
    else:
        proof.append("exact h_failure")
    return header, proof


def build_counterexample_file(
    statement: FormalStatement, steps: list[FormalStep], candidates: dict[int, list[dict]],
    initial: LeanFile | None = None,
) -> tuple[LeanFile, dict[str, dict[str, str]]]:
    """One witness theorem per candidate assignment: ``step_k_cex_j``.

    Also returns ``theorem name -> values`` so a proved theorem can be shown to the student
    as "Counterexample: a = 1/2, b = 2".
    """
    builder = _FileBuilder()
    if initial is not None:
        builder.lines = initial.source.split("\n")
        builder.declarations = list(initial.declarations)
    values_by_name: dict[str, dict[str, str]] = {}
    by_number = {s.number: s for s in steps}
    for number, assignments in candidates.items():
        step = by_number.get(number)
        if step is None or step.kind != "claim":
            continue
        for j, candidate in enumerate(assignments, start=1):
            values = witness_values(statement.binders, candidate)
            if not values:
                continue
            name = f"step_{number}_cex_{j}"
            builder.add(name, REFUTES, number, *witness_theorem(name, statement, steps, step, values))  # fmt: skip
            values_by_name[name] = values
    return builder.build(), values_by_name


def build_shadow_file(
    statement: FormalStatement, steps: list[FormalStep], numbers: set[int]
) -> LeanFile | None:
    """Random testing with Mathlib's ``plausible``, over ℚ instead of ℝ.

    Real numbers can't be computed with, so ``plausible`` can't test claims over ℝ; over ℚ
    it can. Definitions are ``let``s inside the statement, unfolded by ``dsimp only``:
    if ``d`` were a separate ``∀ d, d = … →``, plausible would pick ``d`` at random and
    almost never satisfy the equation. Hypotheses plausible can't decide (those with ∀ or
    ∃) are left out. That is safe, because whatever it finds is only a *candidate*: it is
    re-checked over the original types in the counterexample file, and only that Lean
    proof can mark a step wrong. Returns None if no step can be tested.
    """
    variables = [g for g in binder_groups(statement.binders) if _is_variable_type(g[1])]
    if not variables:
        return None
    problem_hypotheses = [
        (names, prop)
        for names, prop in binder_groups(statement.binders)
        if not _is_variable_type(prop) and not _UNDECIDABLE.search(prop)
    ]
    outer = " ".join(f"({' '.join(names)} : {type_})" for names, type_ in variables + problem_hypotheses)  # fmt: skip

    builder = _FileBuilder()
    for step in steps:
        if step.kind != "claim" or step.number not in numbers:
            continue
        scope = scope_of(steps, step.number)
        lets = "".join(f"let {d.name} : {d.type} := {d.value}; " for d in scope.definitions)
        inner = " ".join(f"({n} : {p})" for n, p in scope.hypotheses if not _UNDECIDABLE.search(p))  # fmt: skip
        claim = f"∀ {outer}, {lets}{_for_all(inner, step.prop)}"
        if _REAL_ONLY.search(claim):
            continue
        name = f"step_{step.number}_shadow"
        proof = (["dsimp only"] if lets else []) + ["plausible"]
        builder.add(name, "shadow", step.number, f"theorem {name} : {claim.replace('ℝ', 'ℚ')}", proof, axioms=False)  # fmt: skip
    return builder.build() if builder.declarations else None


def parse_counterexample(message: str, binders: str) -> dict[str, str]:
    """Read ``x := 3`` lines from a "Found a counter-example!" message (only our variables)."""
    if "counter-example" not in message.lower():
        return {}
    wanted = {v.name for v in binder_variables(binders)}
    found = {m.group(1): m.group(2) for m in _COUNTEREXAMPLE_LINE.finditer(message)}
    values = {name: value for name, value in found.items() if name in wanted}
    return values if set(values) == wanted else {}


# ---------------------------------------------------------------------------
# Small pieces
# ---------------------------------------------------------------------------


def _chain(steps: list[FormalStep]) -> list[str]:
    """The body of ``problem``: introduce each defined name, then each claim, in order."""
    lines = []
    for s in steps:
        for d in s.defines:
            lines.append(f"obtain ⟨{d.name}, {d.name}_def⟩ : ∃ {d.name} : {d.type}, {d.name} = {d.value} := ⟨_, rfl⟩")  # fmt: skip
        if s.kind == "claim":
            lines.append(f"have s{s.number} : {s.prop} := by apply step_{s.number} <;> assumption")
    return lines


def _join(*parts: str) -> str:
    return " ".join(p for p in parts if p)


def _theorem(name: str, context: str, prop: str) -> str:
    return _join(f"theorem {name}", context, ":", prop)


def _for_all(context: str, prop: str) -> str:
    return f"∀ {context}, {prop}" if context else prop


def _first(own_proof: str, tactics: tuple[str, ...]) -> str:
    """``first | (a; done) | (b; done) …``: try each proof until one closes the goal."""
    attempts = [t for t in (own_proof, *tactics) if t]
    return "first " + " ".join(f"| ({t}; done)" for t in attempts)
