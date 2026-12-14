"""Overlap one translation with the student's review of the proposed statement."""

import asyncio

from agent.config import AgentConfig
from agent.utils.steps import Step
from verifier.formalize import formalize_steps
from verifier.models import FormalStatement, FormalStep

_pending = {}


def _key(statement, steps, config):
    return (
        statement,
        tuple((s.number, s.latex) for s in steps),
        config.model,
        config.temperature,
        config.max_tokens,
    )


def discard(job: str) -> None:
    if entry := _pending.pop(job, None):
        entry[1].cancel()


def start(job: str, statement: FormalStatement, steps: list[Step], config: AgentConfig) -> None:
    discard(job)

    async def translate():
        try:
            return await formalize_steps(statement, steps, config)
        except Exception:
            return None  # The normal path can try again after confirmation.

    task = asyncio.create_task(translate())
    _pending[job] = (_key(statement, steps, config), task)

    def expire():
        if job in _pending and _pending[job][1] is task:
            discard(job)

    asyncio.get_running_loop().call_later(1800, expire)


async def take(job, statement, steps, config) -> list[FormalStep] | None:
    entry = _pending.pop(job, None)
    if entry is None:
        return None
    key, task = entry
    if key != _key(statement, steps, config):
        task.cancel()
        return None
    return await task
