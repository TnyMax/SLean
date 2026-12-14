"""Build the Lean 4 files we ask Lean to check.

For every student claim ``k`` we write two independent theorems:

* ``step_k``: the claim follows from the problem's hypotheses, the names defined so far and
  the earlier claims (passed in as hypotheses ``s1``, ``s2``, …). Proved -> VERIFIED.
* ``step_k_refuted``: NOT for all values satisfying those hypotheses does the claim hold.
  If Lean proves this (by checking a counterexample), the step is ERROR_FOUND.

Then ``conclusion`` asks whether the official goal follows from all the claims, and
``problem`` chains everything inside the locked theorem. Each theorem is followed by
``#print axioms`` so we can see whether it really needed ``sorry``.

The same pieces are cut into separate files so they can run in parallel: a cheap
type-check file (are the translations valid Lean at all?), a proof file, a refutation
file, and later a counterexample file and a ``plausible`` shadow file.

Everything the LLM writes is untrusted: the student's own text reaches its prompt, and
Lean can run code. So every fragment must pass ``check_fragment`` before it goes in a file.
"""

import re
from dataclasses import dataclass
from itertools import combinations

from verifier.models import Definition, FormalStatement, FormalStep

HEADER = ["import Mathlib", "", "set_option maxHeartbeats 400000", ""]
STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})

# Parts of the verification file (see build_verification_file).
FOLLOWS, REFUTES, CONCLUSION, PROBLEM = "follows", "refutes", "conclusion", "problem"
ALL_PARTS = frozenset({FOLLOWS, REFUTES, CONCLUSION, PROBLEM})

# After plugging in a counterexample, these evaluate the claim to False.
REFUTE_TACTICS = (
    "norm_num",
    "simp",
    "decide",
    "norm_num [Int.even_iff, Int.odd_iff, Nat.even_iff, Nat.odd_iff]",
)

NUMBER_TYPES = frozenset({"ℕ", "ℤ", "ℚ", "ℝ", "ℂ", "Nat", "Int", "Rat", "Real", "Complex"})
INTEGER_TYPES = frozenset({"ℕ", "ℤ", "Nat", "Int"})
_HINT_TYPES = frozenset({"ℤ", "ℚ", "ℝ", "Int", "Rat", "Real"})  # where sq_nonneg (a - b) helps
_FUNCTION_TYPE = re.compile(r"^[ℕℤℚℝℂ](\s*→\s*[ℕℤℚℝℂ])+$")  # e.g. f : ℝ → ℝ
_NAME = re.compile(r"^[^\W\d][\w']*$")  # a plain Lean identifier such as d, x1 or a'
_REAL_ONLY = re.compile(r"Real\.|√|π|rexp|Complex")  # no ℚ version: skip the shadow check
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
# Reading the binders: which names are variables, and of what type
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


def leading_variables(binders: str) -> list[Variable]:
    """The variables declared before the first hypothesis, in order.

    Counterexample values are plugged in by position, and only these come first in
    ``∀ (a b : ℝ) (ha : 0 < a) …``, so they are the ones a counterexample must give.
    """
    variables = []
    for names, type_ in binder_groups(binders):
        if not (type_ in NUMBER_TYPES or _FUNCTION_TYPE.match(type_)):
            break
        variables.extend(Variable(name, type_) for name in names)
    return variables


def bind_values(binders: str, values: dict[str, str]) -> tuple[list[str], dict[str, str]] | None:
    """Arguments for ``specialize h …`` from a counterexample, plus the values actually used.

    Returns None if the candidate can't be used: a variable is missing, or a fraction is
    given for an integer variable (Lean would silently round 1/2 to 0 and we would then
    show the student a value that was never tested).
    """
    variables = leading_variables(binders)
    if not variables:  # nothing to plug in, or binders we can't read: keep the given order
        return [f"({value})" for value in values.values()], dict(values)
    used = {}
    for variable in variables:
        value = values.get(variable.name, "").strip()
        if not value or (variable.type in INTEGER_TYPES and re.search(r"[./]", value)):
            return None
        used[variable.name] = value
    return [f"(({value} : {v.type}))" for v, value in zip(variables, used.values())], used


def square_hints(statement: FormalStatement, steps: list[FormalStep]) -> str:
    """``sq_nonneg`` facts for nlinarith: squares of the main variables and their differences."""
    names = [v.name for v in leading_variables(statement.binders) if v.type in _HINT_TYPES]
    names += [d.name for s in steps for d in s.defines if d.type in _HINT_TYPES]
    names = names[:4]  # more hints make nlinarith slower, not smarter
    terms = names + [f"{a} - {b}" for a, b in combinations(names, 2)]
    if len(names) <= 2:
        terms += [f"{a} + {b}" for a, b in combinations(names, 2)]
    return ", ".join(f"sq_nonneg ({term})" for term in terms)


def proof_tactics(hints: str) -> tuple[str, ...]:
    """The waterfall tried after the LLM's own proof: every cheap tactic, then the slow ones.

    Each must close the goal by itself. ``subst_vars`` replaces defined names by their
    values and ``field_simp`` clears denominators, so the polynomial tactics apply. The
    order matters: if a slow tactic uses up Lean's time budget (maxHeartbeats), Lean stops
    the whole proof, so nothing placed after it is tried.
    """
    nl = f"nlinarith [{hints}]" if hints else "nlinarith"
    return (
        "norm_num",
        "simp_all",
        "omega",
        "ring_nf",
        "linarith",
        "positivity",
        "(field_simp; ring_nf)",
        "(subst_vars; ring_nf)",
        "(subst_vars; linarith)",
        nl,
        f"(ring_nf; {nl})",
        f"(field_simp; {nl})",
        f"(subst_vars; {nl})",
        "grind",
    )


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
        self.lines.append(header + " :=")  # proof starts on the next line, see header_line
        self.lines.append("  by")
        self.lines.extend("    " + tactic for tactic in proof)
        if axioms:
            self.lines.append(f"#print axioms {name}")
        self.declarations.append(Declaration(name, role, step, start, len(self.lines)))
        self.lines.append("")

    def build(self) -> LeanFile:
        return LeanFile(source="\n".join(self.lines), declarations=self.declarations)


def build_statement_check(statement: FormalStatement) -> str:
    """A file that only asks Lean whether the statement is well-formed."""
    return "\n".join([*HEADER, f"{statement.signature()} :=", "  by sorry", ""])


def build_typecheck_file(statement: FormalStatement, steps: list[FormalStep]) -> LeanFile:
    """Is each translation valid Lean? Fast: no proof search, every proof is ``sorry``.

    Earlier *claims* are left out of the context on purpose, so one bad claim can't make
    the following steps look bad too. Definitions stay in, because later steps use them.
    """
    builder = _FileBuilder()
    for step in steps:
        if step.kind == "claim" or step.defines:
            context = _context(statement, steps, step.number, claims=False)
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
    tactics = proof_tactics(square_hints(statement, steps))
    claims = [s for s in steps if s.kind == "claim"]

    for step in claims:
        if numbers is not None and step.number not in numbers:
            continue
        n = step.number
        context = _context(statement, steps, n)
        if FOLLOWS in parts:
            builder.add(f"step_{n}", FOLLOWS, n, _theorem(f"step_{n}", context, step.prop), [
                _first(step.proof, tactics),
            ])  # fmt: skip
        if REFUTES in parts:
            bound = bind_values(statement.binders, step.counterexample)
            args = bound[0] if bound and step.counterexample else []
            name = f"step_{n}_refuted"
            builder.add(name, REFUTES, n, *_refutation(name, context, step.prop, args))

    everything = _context(statement, steps, len(steps) + 1)
    if CONCLUSION in parts:
        builder.add("conclusion", CONCLUSION, 0, _theorem("conclusion", everything, statement.goal), [
            _first("assumption", tactics),
        ])  # fmt: skip
    if PROBLEM in parts:
        builder.add("problem", PROBLEM, 0, statement.signature(), [*_chain(steps), "apply conclusion <;> assumption"])  # fmt: skip
    return builder.build()


def build_counterexample_file(
    statement: FormalStatement, steps: list[FormalStep], candidates: dict[int, list[dict]]
) -> tuple[LeanFile, dict[str, dict[str, str]]]:
    """One refutation theorem per candidate assignment: ``step_k_cex_j``.

    Also returns ``theorem name -> values`` so a proved theorem can be shown to the student
    as "Counterexample: a = 1/2, b = 2".
    """
    builder = _FileBuilder()
    values_by_name: dict[str, dict[str, str]] = {}
    by_number = {s.number: s for s in steps}
    for number, assignments in candidates.items():
        step = by_number.get(number)
        if step is None or step.kind != "claim":
            continue
        context = _context(statement, steps, number)
        for j, values in enumerate(assignments, start=1):
            bound = bind_values(statement.binders, values)
            if bound is None or not bound[0]:
                continue
            name = f"step_{number}_cex_{j}"
            builder.add(name, REFUTES, number, *_refutation(name, context, step.prop, bound[0]))
            values_by_name[name] = bound[1]
    return builder.build(), values_by_name


def build_shadow_file(
    statement: FormalStatement, steps: list[FormalStep], numbers: set[int]
) -> LeanFile | None:
    """Random testing with Mathlib's ``plausible``, over ℚ instead of ℝ.

    Real numbers can't be computed with, so ``plausible`` can't test claims over ℝ; over ℚ
    it can. Whatever it finds is only a *candidate*: it is re-checked over the original
    types in the counterexample file, and only that Lean proof can mark a step wrong.
    Returns None if no step can be tested (no variables, or ℝ-only functions like √).
    """
    if not leading_variables(statement.binders):
        return None
    builder = _FileBuilder()
    for step in steps:
        if step.kind != "claim" or step.number not in numbers:
            continue
        context = _context(statement, steps, step.number)
        if _REAL_ONLY.search(context + step.prop):
            continue
        claim = _for_all(context, step.prop).replace("ℝ", "ℚ")
        name = f"step_{step.number}_shadow"
        builder.add(name, "shadow", step.number, f"theorem {name} : {claim}", ["plausible"], axioms=False)  # fmt: skip
    return builder.build() if builder.declarations else None


def parse_counterexample(message: str, binders: str) -> dict[str, str]:
    """Read ``x := 3`` lines from a "Found a counter-example!" message (only our variables)."""
    if "counter-example" not in message.lower():
        return {}
    wanted = {v.name for v in leading_variables(binders)}
    found = {m.group(1): m.group(2) for m in _COUNTEREXAMPLE_LINE.finditer(message)}
    values = {name: value for name, value in found.items() if name in wanted}
    return values if set(values) == wanted else {}


# ---------------------------------------------------------------------------
# Small pieces
# ---------------------------------------------------------------------------


def _context(
    statement: FormalStatement, steps: list[FormalStep], step_number: int, claims: bool = True
) -> str:
    """Binders for step *step_number*: the problem's, every name defined up to and including
    this step, and (if *claims*) every earlier claim as ``(s<k> : <prop>)``."""
    parts = [statement.binders]
    for step in steps:
        if step.number > step_number:
            break
        parts.extend(_definition_binders(d) for d in step.defines)
        if claims and step.kind == "claim" and step.number < step_number:
            parts.append(f"(s{step.number} : {step.prop})")
    return _join(*parts)


def _definition_binders(d: Definition) -> str:
    return f"({d.name} : {d.type}) ({d.name}_def : {d.name} = {d.value})"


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
    return f"∀ {context}, {prop}" if context else f"({prop})"


def _first(own_proof: str, tactics: tuple[str, ...]) -> str:
    """``first | (a; done) | (b; done) …``: try each proof until one closes the goal."""
    attempts = [t for t in (own_proof, *tactics) if t]
    return "first " + " ".join(f"| ({t}; done)" for t in attempts)


def _refutation(name: str, context: str, prop: str, args: list[str]) -> tuple[str, list[str]]:
    """Assume the claim for all values, plug in the counterexample, and derive False."""
    tactics = ["intro h"]
    if args:
        tactics.append("specialize h " + " ".join(args))
    tactics += ["revert h", _first("", REFUTE_TACTICS)]
    return f"theorem {name} : ¬ {_for_all(context, prop)}", tactics
