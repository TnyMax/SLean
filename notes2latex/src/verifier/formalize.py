"""Ask the LLM to translate the problem and the confirmed steps into Lean.

The LLM only *proposes* Lean. Lean decides, and the student confirms the statement, so a
bad translation can make a step UNDECIDED but can never make a wrong step VERIFIED.

Five kinds of request:

* ``formalize_statement``: the problem as a theorem statement.
* ``formalize_steps``: every step at once, so variable names stay consistent.
* ``repair_steps``: Lean rejected some translations as invalid Lean (a typo, ℕ vs ℝ, a
  missing cast). Only those steps are sent back, with Lean's error, and only those may
  change: a translation Lean accepted is never rewritten, so a repair can't quietly
  weaken a claim until it becomes provable.
* ``propose_hints``: short tactic scripts for claims the first proof pass missed.
* ``propose_counterexamples``: concrete values that might break an undecided step. They
  are only candidates; Lean checks each one before any step is marked wrong.
"""

import json
import re
from pathlib import Path
from time import perf_counter

from verifier.timings import record

from jinja2 import BaseLoader, Environment

from agent.config import AgentConfig
from agent.utils.steps import Step
from clients.llm.client import acompletion
from verifier.lean_source import UnsafeLeanError, check_fragment, check_name, scope_of, step_context
from verifier.models import Definition, FormalStatement, FormalStep, StatementCheck

MAX_CANDIDATES = 3  # counterexample candidates per step

_PROMPTS = Path(__file__).parent / "prompts"
_jinja = Environment(loader=BaseLoader(), keep_trailing_newline=True)


def _prompt(name: str, **values: object) -> str:
    template = (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return _jinja.from_string(template).render(**values)


async def formalize_statement(
    problem: str, config: AgentConfig, previous: StatementCheck | None = None
) -> FormalStatement:
    data = await _ask_json(
        config,
        "statement",
        _prompt("statement", previous=previous),
        f"<problem>\n{problem}\n</problem>",
        statement=True,
    )
    return FormalStatement(binders=str(data.get("binders", "")), goal=str(data.get("goal", "")))


async def formalize_steps(
    statement: FormalStatement,
    steps: list[Step],
    config: AgentConfig,
    earlier: list[FormalStep] | None = None,
) -> list[FormalStep]:
    """Translate *steps* in one call. *earlier* are steps already translated (kept as-is)."""
    numbered = "\n".join(f"Step {s.number}: {s.latex}" for s in steps)
    data = await _ask_json(
        config,
        "steps",
        _prompt("steps", signature=statement.signature(), earlier=earlier or []),
        f"<steps>\n{numbered}\n</steps>",
    )
    items = data.get("steps") or []
    if len(items) != len(steps):
        raise ValueError(f"Expected {len(steps)} translated steps, got {len(items)}")
    return [to_formal_step(step.number, item) for step, item in zip(steps, items)]


async def repair_steps(
    statement: FormalStatement,
    steps: list[Step],
    formal: list[FormalStep],
    errors: dict[int, str],
    config: AgentConfig,
) -> list[FormalStep]:
    """Re-translate only the steps in *errors* (step number -> Lean error); keep the rest."""
    latex = {s.number: s.latex for s in steps}
    broken = [
        {
            "number": f.number,
            "latex": latex.get(f.number, ""),
            "lean": _describe(f),
            "error": errors[f.number],
        }  # fmt: skip
        for f in formal
        if f.number in errors
    ]
    data = await _ask_json(
        config,
        "repair",
        _prompt("repair", signature=statement.signature()),
        json.dumps({"steps": broken}, ensure_ascii=False),
    )
    fixed = {}
    for item in data.get("steps") or []:
        number = _int(item.get("number"))
        if number in errors:  # anything else the model sends back is ignored
            fixed[number] = to_formal_step(number, item)
    return [fixed.get(f.number, f) for f in formal]


def _targets(statement: FormalStatement, formal: list[FormalStep], numbers: set[int]) -> list[dict]:
    """Use exactly the binders Lean receives, including named assumptions and equations."""
    return [
        {
            "number": f.number,
            "claim": f.prop,
            "context": step_context(statement, scope_of(formal, f.number)),
        }
        for f in formal
        if f.number in numbers and f.kind == "claim"
    ]


async def propose_hints(
    statement: FormalStatement, formal: list[FormalStep], numbers: set[int], config: AgentConfig
) -> dict[int, str]:
    targets = _targets(statement, formal, numbers)
    if not targets:
        return {}
    data = await _ask_json(
        config, "hints", _prompt("hints"), json.dumps({"steps": targets}, ensure_ascii=False)
    )
    hints = {}
    for item in data.get("steps") or []:
        if not isinstance(item, dict):
            continue
        number = _int(item.get("number"))
        proof = item.get("proof")
        if number in numbers and isinstance(proof, str) and len(proof) <= 800:
            if safe := _safe_or_empty(proof):
                hints[number] = safe
    return hints


async def propose_counterexamples(
    statement: FormalStatement, formal: list[FormalStep], numbers: set[int], config: AgentConfig
) -> dict[int, list[dict]]:
    """Step number -> up to MAX_CANDIDATES assignments ``{"a": "1/2", "b": "2"}`` to test."""
    targets = _targets(statement, formal, numbers)
    if not targets:
        return {}
    data = await _ask_json(
        config,
        "falsify",
        _prompt("falsify", signature=statement.signature(), max_candidates=MAX_CANDIDATES),
        json.dumps({"steps": targets}, ensure_ascii=False),
    )
    found: dict[int, list[dict]] = {}
    for item in data.get("steps") or []:
        number = _int(item.get("number"))
        if number not in numbers:
            continue
        candidates = [_safe_values(c) for c in item.get("candidates") or []]
        found[number] = [c for c in candidates if c][:MAX_CANDIDATES]
    return found


def to_formal_step(number: int, item: dict) -> FormalStep:
    """Build a FormalStep, dropping anything that isn't safe to put in a Lean file."""
    try:
        defines = [_definition(d) for d in item.get("defines") or []]
        assumes = [check_fragment(str(a), "Assumption") for a in item.get("assumes") or []]
    except UnsafeLeanError as exc:
        return FormalStep(number, "failed", note=f"rejected definition or assumption ({exc})")

    if item.get("kind") != "claim":
        note = str(item.get("note") or "no mathematical claim")
        # A step that only assumes something ("WLOG a ≤ b ≤ c") is a WLOG step.
        kind = "wlog" if assumes else "note"
        return FormalStep(number, kind, note=note, defines=defines, assumes=assumes)
    try:
        prop = check_fragment(str(item.get("prop", "")), "Proposition")
    except UnsafeLeanError as exc:
        return FormalStep(number, "failed", note=f"rejected translation ({exc})")

    proof = _safe_or_empty(str(item.get("proof") or ""))
    counterexample = _safe_values(item.get("counterexample") or {})
    return FormalStep(
        number,
        "claim",
        prop=prop,
        proof=proof,
        counterexample=counterexample,
        defines=defines,
        assumes=assumes,
    )


def _definition(data: dict) -> Definition:
    return Definition(
        name=check_name(str(data.get("name", ""))),
        type=check_fragment(str(data.get("type", "")), "Type"),
        value=check_fragment(str(data.get("value", "")), "Value"),
    )


def _describe(step: FormalStep) -> dict:
    """A translation as the repair prompt shows it."""
    return {
        "kind": step.kind,
        "prop": step.prop,
        "defines": [vars(d) for d in step.defines],
        "assumes": step.assumes,
        "note": step.note,
    }


def _safe_values(values: object) -> dict[str, str]:
    """``{"a": "1/2"}`` with every name and value safe, or {} (a partial one is useless)."""
    if not isinstance(values, dict):
        return {}
    safe = {}
    for name, value in values.items():
        try:
            safe[check_name(str(name))] = check_fragment(str(value), "Value")
        except UnsafeLeanError:
            return {}
    return safe


def _safe_or_empty(text: str) -> str:
    try:
        return check_fragment(text, "Fragment")
    except UnsafeLeanError:
        return ""


def _int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


# These TeX commands start with valid JSON control escapes (e.g. form feed in \frac).
_TEX_ESCAPE = re.compile(
    r"\\(?:frac|forall|begin|beta|binom|boxed|bar|big|neq?|notin|nabla|right|rho|"
    r"rightarrow|rangle|text|times|theta|to|tan|tfrac|triangle)\b"
)
_JSON_ESCAPE = re.compile(r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})')
_FIELD = re.compile(r'\s*"[^"]*"\s*:')
_NEXT_TOKEN = re.compile(r"\s*(\S|$)")
_JSON_RETRIES = 2


def _parse_llm_json(raw: str) -> dict | list:
    """Extract one response and repair common syntax slips without editing Lean punctuation."""
    text = raw.strip()
    if not text.startswith(("{", "[")):
        fence = re.search(r"```(?:json)?\s*([\[{].*?)```", raw, re.I | re.S)
        if fence:
            text = fence[1]
    start = re.search(r"[\[{]", text)
    if not start:
        raise json.JSONDecodeError("Expected a JSON object or array", text, 0)

    out: list[str] = []
    stack: list[str] = []
    in_string = key = False
    previous = ""
    i = start.start()
    while i < len(text):
        char = text[i]
        i += 1
        if in_string:
            if char == "\\":
                escape = _JSON_ESCAPE.match(text, i - 1)
                if escape and not _TEX_ESCAPE.match(text, i - 1):
                    out.append(escape[0])
                    i = escape.end()
                else:
                    out.append("\\\\")
                continue
            if char == '"':
                # A key ends before a colon. A value ends before a separator or
                # closing bracket. Leave missing field separators for the retry.
                token = _NEXT_TOKEN.match(text, i)
                after = token[1]
                closes = key or after in ",}]" or bool(_FIELD.match(text, i))
                if stack[-1] == "[" and after == '"' and token.start(1) > i:
                    closes = True  # ambiguous adjacent array items require a retry
                if after == "," and stack[-1] == "{":
                    # Quoted phrases such as 'use "ring", then simplify' contain commas.
                    closes = _NEXT_TOKEN.match(text, token.end())[1] in '"}'
                if not closes:
                    out.append('\\"')
                    continue
                in_string = False
                previous = '"'
        elif not char.isspace():
            if char == '"':
                in_string = True
                key = stack[-1] == "{" and previous in "{,"
            elif char in "[{":
                stack.append(char)
            elif char in "]}":
                stack.pop()
                if not stack:
                    out.append(char)
                    break
            elif char == "," and _NEXT_TOKEN.match(text, i)[1] in "]}":
                if previous not in "[{,:":
                    continue
            previous = char
        out.append(char)
    return json.loads("".join(out), strict=False)


async def _ask_json(
    config: AgentConfig,
    kind: str,
    system_prompt: str,
    user_content: str,
    *,
    statement: bool = False,
) -> dict:
    request = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    messages = request
    retries = 0
    while True:
        start = perf_counter()
        try:
            raw = await acompletion(
                model=config.model,
                messages=messages,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
                api_key=config.api_key,
            )
        finally:
            record(config.output_dir, "llm", kind, start, False)
        try:
            data = _parse_llm_json(raw)
            if isinstance(data, dict):
                return data
            if not all(isinstance(item, dict) for item in data):
                raise json.JSONDecodeError("Expected an array of objects", raw, 0)
            if statement:
                if len(data) != 1:
                    raise json.JSONDecodeError("Expected one problem statement", raw, 0)
                return data[0]
            return {"steps": data}
        except json.JSONDecodeError as exc:
            if retries == _JSON_RETRIES:
                raise
            retries += 1
            messages = [
                *request,
                {"role": "assistant", "content": raw},
                {
                    "role": "user",
                    "content": (
                        f"JSON parsing failed: {exc}. Return only the complete corrected "
                        "response as strictly valid RFC 8259 JSON. Escape double quotes and "
                        "backslashes inside strings. No markdown, prose or trailing commas."
                    ),
                },
            ]
