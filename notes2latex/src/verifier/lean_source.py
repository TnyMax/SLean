"""Build the Lean 4 files we ask Lean to check.

For every student claim ``k`` we write two independent theorems:

* ``step_k``: the claim follows from the problem's hypotheses and the earlier claims
  (passed in as hypotheses ``s1``, ``s2``, …). If Lean proves it, the step is VERIFIED.
* ``step_k_refuted``: NOT for all values satisfying those hypotheses does the claim hold.
  If Lean proves this (by checking the LLM's counterexample), the step is ERROR_FOUND.

Then ``conclusion`` asks whether the official goal follows from all the claims, and
``problem`` chains everything as ``have s1 … have s2 …`` inside the locked theorem. Each
theorem is followed by ``#print axioms`` so we can see whether it really needed ``sorry``.

Everything the LLM writes is untrusted: the student's own text reaches its prompt, and
Lean can run code. So every fragment must pass ``check_fragment`` before it goes in a file.
"""

import re
from dataclasses import dataclass

from verifier.models import FormalStatement, FormalStep

HEADER = ["import Mathlib", "", "set_option maxHeartbeats 400000", ""]
STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})

# Tried after the LLM's own proof, cheapest first. Each must close the goal by itself.
PROOF_TACTICS = ("norm_num", "simp_all", "omega", "linarith", "positivity", "nlinarith", "grind")
# After plugging in a counterexample, these evaluate the claim to False.
REFUTE_TACTICS = (
    "norm_num",
    "simp",
    "decide",
    "norm_num [Int.even_iff, Int.odd_iff, Nat.even_iff, Nat.odd_iff]",
)

# Anything that could start a new command, run code, or fake a proof.
_FORBIDDEN = re.compile(
    r"#(eval|print|check|exit|reduce|synth|guard\w*|help|find|time|where|lint|widget|html)\b"
    r"|@\["
    r"|\b(sorry|admit|axiom|axioms|native_decide|run_cmd|run_tac|run_elab|run_meta|unsafe"
    r"|implemented_by|extern|import|elab|elab_rules|macro|macro_rules|syntax|notation"
    r"|set_option|open|namespace|section|end|theorem|lemma|def|example|instance|abbrev"
    r"|attribute|opaque|initialize|builtin_initialize|IO|dbg_trace)\b"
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


def check_statement(statement: FormalStatement) -> FormalStatement:
    """Validate a formal statement; binders may be empty (a problem with no variables)."""
    binders = check_fragment(statement.binders, "Binders") if (statement.binders or "").strip() else ""
    return FormalStatement(binders=binders, goal=check_fragment(statement.goal, "Goal"))


@dataclass
class Declaration:
    name: str
    role: str  # "follows" | "refutes" | "conclusion" | "problem"
    step: int  # step number, 0 for conclusion/problem
    header_line: int  # 1-based line of "theorem …"; errors here mean bad formalization
    last_line: int  # 1-based, inclusive; covers the proof and the #print axioms line


@dataclass
class LeanFile:
    source: str
    declarations: list[Declaration]


def build_statement_check(statement: FormalStatement) -> str:
    """A file that only asks Lean whether the statement is well-formed."""
    return "\n".join([*HEADER, f"{statement.signature()} :=", "  by sorry", ""])


def build_verification_file(statement: FormalStatement, steps: list[FormalStep]) -> LeanFile:
    lines = list(HEADER)
    declarations: list[Declaration] = []

    def add(name: str, role: str, step: int, header: str, proof: list[str]) -> None:
        start = len(lines) + 1
        lines.append(header + " :=")  # proof starts on the next line, see header_line
        lines.append("  by")
        lines.extend("    " + tactic for tactic in proof)
        lines.append(f"#print axioms {name}")
        declarations.append(Declaration(name, role, step, start, len(lines)))
        lines.append("")

    claims = [s for s in steps if s.kind == "claim"]
    earlier: list[str] = []  # "(s1 : P1)" for claims already seen
    for step in claims:
        n = step.number
        context = _join(statement.binders, *earlier)
        add(f"step_{n}", "follows", n, _theorem(f"step_{n}", context, step.prop), [
            _first(step.proof, PROOF_TACTICS),
        ])  # fmt: skip
        add(
            f"step_{n}_refuted",
            "refutes",
            n,
            f"theorem step_{n}_refuted : ¬ {_for_all(context, step.prop)}",
            _refutation(step),
        )
        earlier.append(f"(s{n} : {step.prop})")

    add("conclusion", "conclusion", 0, _theorem("conclusion", _join(statement.binders, *earlier), statement.goal), [
        _first("assumption", PROOF_TACTICS),
    ])  # fmt: skip

    chain = [
        f"have s{s.number} : {s.prop} := by apply step_{s.number} <;> assumption" for s in claims
    ]
    add("problem", "problem", 0, statement.signature(), [*chain, "apply conclusion <;> assumption"])

    return LeanFile(source="\n".join(lines), declarations=declarations)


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


def _refutation(step: FormalStep) -> list[str]:
    """Assume the claim for all values, plug in the counterexample, and derive False."""
    tactics = ["intro h"]
    if step.counterexample:
        values = " ".join(f"({value})" for value in step.counterexample.values())
        tactics.append(f"specialize h {values}")
    tactics.append("revert h")
    tactics.append(_first("", REFUTE_TACTICS))
    return tactics
