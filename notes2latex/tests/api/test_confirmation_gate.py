"""End-to-end test of the dual input + confirmation gate through the HTTP API."""

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from compiler.compiler import CompilerResult

OK = CompilerResult(success=True, pdf_path=None, errors=[], log_output="")
TRANSCRIBED = "% STEP\n\\( n^2 + n = n(n+1) \\)\n% STEP\n\\( n(n+1) \\text{ is odd} \\)"


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the app keeps its DB and job files under ./data
    from app import app
    from db.engine import engine, init_db

    await init_db()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await engine.dispose()


async def _wait_for_status(client, job_id: str, status: str) -> dict:
    for _ in range(100):
        job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
        if job["status"] == status:
            return job
        await asyncio.sleep(0.05)
    raise AssertionError(f"job never reached {status}: {job}")


async def test_typed_solution_pauses_until_confirmed(client):
    form = {
        "problem_statement": "Prove that n^2 + n is even for every integer n.",
        "typed_solution": "n^2 + n = n(n+1)\nn(n+1) is odd",
    }
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock, return_value=TRANSCRIBED),
        patch("agent.graph.compile_latex", return_value=OK),
    ):
        created = (await client.post("/api/v1/jobs", data=form)).json()
        job = await _wait_for_status(client, created["job_id"], "awaiting_confirmation")

    job_id = job["job_id"]
    assert job["input_mode"] == "text"
    assert job["problem_statement"].startswith("Prove that")

    review = (await client.get(f"/api/v1/jobs/{job_id}/steps")).json()
    assert review["confirmed"] is False
    assert review["typed_solution"] == form["typed_solution"]
    assert [s["number"] for s in review["steps"]] == [1, 2]

    # The student fixes nothing mathematical (the wrong "is odd" stays) but deletes nothing.
    edited = [{"page": s["page"], "latex": s["latex"]} for s in review["steps"]]
    confirmed = await client.post(f"/api/v1/jobs/{job_id}/confirm", json={"steps": edited})
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["steps"][1]["latex"] == r"\( n(n+1) \text{ is odd} \)"

    # The gate is one-way: a second confirmation is refused.
    again = await client.post(f"/api/v1/jobs/{job_id}/confirm", json={"steps": edited})
    assert again.status_code == 409


async def test_input_validation(client):
    no_problem = await client.post("/api/v1/jobs", data={"typed_solution": "x = 1"})
    assert no_problem.status_code == 400

    neither = await client.post("/api/v1/jobs", data={"problem_statement": "Find x."})
    assert neither.status_code == 400

    both = await client.post(
        "/api/v1/jobs",
        data={"problem_statement": "Find x.", "typed_solution": "x = 1"},
        files={"files": ("page.png", b"not really a png", "image/png")},
    )
    assert both.status_code == 400


async def test_reordered_merged_and_deleted_steps_are_saved_exactly(client):
    """The confirmation screen sends the final list; the server stores exactly that order."""
    transcribed = "% STEP\n\\( a \\)\n% STEP\n\\( b \\)\n% STEP\n\\( c \\)\n% STEP\nstray"
    form = {"problem_statement": "Show c.", "typed_solution": "a b c"}
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock, return_value=transcribed),
        patch("agent.graph.compile_latex", return_value=OK),
    ):
        job_id = (await client.post("/api/v1/jobs", data=form)).json()["job_id"]
        await _wait_for_status(client, job_id, "awaiting_confirmation")

    # The student swapped a and b, merged c into b, and deleted the stray line.
    edited = [
        {"page": 1, "latex": r"\( b \)" + "\n" + r"\( c \)"},
        {"page": 1, "latex": r"\( a \)"},
    ]
    response = await client.post(f"/api/v1/jobs/{job_id}/confirm", json={"steps": edited})
    assert [(s["number"], s["latex"]) for s in response.json()["steps"]] == [
        (1, "\\( b \\)\n\\( c \\)"),
        (2, r"\( a \)"),
    ]
    review = (await client.get(f"/api/v1/jobs/{job_id}/steps")).json()
    assert review["confirmed"] and [s["latex"] for s in review["steps"]] == [
        "\\( b \\)\n\\( c \\)",
        r"\( a \)",
    ]
