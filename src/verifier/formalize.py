"""Ask the LLM to translate the problem and the confirmed steps into Lean.

The LLM only *proposes* Lean. Lean decides, and the student confirms the statement, so a
bad translation can make a step UNDECIDED but can never make a wrong step VERIFIED.
"""

import json
from pathlib import Path

from jinja2 import BaseLoader, Environment

from agent.config import AgentConfig
from agent.utils.steps import Step
from agent.utils.text import strip_code_fences
from clients.llm.client import acompletion
from verifier.lean_source import UnsafeLeanError, check_fragment
from verifier.models import FormalStatement, FormalStep, StatementCheck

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
        _prompt("statement", previous=previous),
        f"<problem>\n{problem}\n</problem>",
    )
    return FormalStatement(binders=str(data.get("binders", "")), goal=str(data.get("goal", "")))


async def formalize_steps(
    statement: FormalStatement,
    steps: list[Step],
    config: AgentConfig,
    feedback: list[dict] | None = None,
) -> list[FormalStep]:
    """Translate every step in one call, so variable names stay consistent between steps."""
    numbered = "\n".join(f"Step {s.number}: {s.latex}" for s in steps)
    data = await _ask_json(
        config,
        _prompt("steps", signature=statement.signature(), feedback=feedback),
        f"<steps>\n{numbered}\n</steps>",
    )
    items = data.get("steps") or []
    if len(items) != len(steps):
        raise ValueError(f"Expected {len(steps)} translated steps, got {len(items)}")
    return [_to_formal_step(step.number, item) for step, item in zip(steps, items)]


def _to_formal_step(number: int, item: dict) -> FormalStep:
    """Build a FormalStep, dropping anything that isn't safe to put in a Lean file."""
    if item.get("kind") != "claim":
        return FormalStep(number, "note", note=str(item.get("note") or "no mathematical claim"))
    try:
        prop = check_fragment(str(item.get("prop", "")), "Proposition")
    except UnsafeLeanError as exc:
        return FormalStep(number, "note", note=f"rejected translation ({exc})")

    proof = _safe_or_empty(str(item.get("proof") or ""))
    counterexample = {}
    for name, value in (item.get("counterexample") or {}).items():
        if not (_safe_or_empty(str(name)) and _safe_or_empty(str(value))):
            counterexample = {}  # a partial counterexample is useless, so drop it all
            break
        counterexample[str(name)] = str(value)
    return FormalStep(number, "claim", prop=prop, proof=proof, counterexample=counterexample)


def _safe_or_empty(text: str) -> str:
    try:
        return check_fragment(text, "Fragment")
    except UnsafeLeanError:
        return ""


async def _ask_json(config: AgentConfig, system_prompt: str, user_content: str) -> dict:
    text = await acompletion(
        model=config.model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        api_key=config.api_key,
    )
    text = strip_code_fences(text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("The model did not return JSON")
    return json.loads(text[start : end + 1])
