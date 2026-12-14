"""HTTP flow of the Lean stages: formalize → confirm statement → verify → report."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from compiler.compiler import CompilerResult

OK = CompilerResult(success=True, pdf_path=None, errors=[], log_output="")
TRANSCRIBED = "% STEP\n\\( n^2 + n = n(n+1) \\)\n% STEP\n\\( n(n+1) \\) is odd"
STATEMENT = {"binders": "(n : ℤ)", "goal": "Even (n ^ 2 + n)"}
STEPS = {
    "steps": [
        {"kind": "claim", "prop": "n ^ 2 + n = n * (n + 1)", "proof": "ring"},
        {"kind": "claim", "prop": "Odd (n * (n + 1))", "counterexample": {"n": "0"}},
    ]
}


@pytest.fixture
async def client(tmp_path, monkeypatch, fake_lean):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOTES2LATEX_LEAN_PROJECT_DIR", str(fake_lean))
    monkeypatch.setenv("FAKE_LEAN_PROVED", "step_1,step_2_refuted")
    from app import app
    from core.config import get_settings
    from db.engine import engine, init_db

    get_settings.cache_clear()
    await init_db()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c
    await engine.dispose()
    get_settings.cache_clear()


async def _wait(client, job_id: str, status: str) -> dict:
    for _ in range(200):
        job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
        if job["status"] == status:
            return job
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {status}: {job}")


async def test_lean_flow(client):
    llm = AsyncMock(side_effect=[json.dumps(STATEMENT), json.dumps(STEPS)])
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock, return_value=TRANSCRIBED),
        patch("agent.graph.compile_latex", return_value=OK),
        patch("verifier.formalize.acompletion", llm),
    ):
        form = {"problem_statement": "Prove n^2 + n is even.", "typed_solution": "..."}
        job_id = (await client.post("/api/v1/jobs", data=form)).json()["job_id"]
        await _wait(client, job_id, "awaiting_confirmation")
        steps = (await client.get(f"/api/v1/jobs/{job_id}/steps")).json()["steps"]
        await client.post(f"/api/v1/jobs/{job_id}/confirm", json={"steps": steps})

        # 1. Formalize the problem; the student sees the Lean statement.
        started = await client.post(f"/api/v1/jobs/{job_id}/statement/formalize", json={})
        assert started.json()["status"] == "formalizing"
        await _wait(client, job_id, "awaiting_statement")
        statement = (await client.get(f"/api/v1/jobs/{job_id}/statement")).json()
        assert statement["compiles"] and not statement["locked"]
        assert statement["signature"] == "theorem problem (n : ℤ) : Even (n ^ 2 + n)"

        # 2. Confirm it unchanged: it is locked and verification starts.
        locked = await client.post(f"/api/v1/jobs/{job_id}/statement/confirm", json=STATEMENT)
        assert locked.json()["locked"] is True
        job = await _wait(client, job_id, "completed")

    assert job["has_report"] is True
    report = (await client.get(f"/api/v1/jobs/{job_id}/report")).json()
    assert [s["verdict"] for s in report["steps"]] == ["VERIFIED", "ERROR_FOUND"]
    assert report["proof_verified"] is False


async def test_unsafe_statement_edit_is_rejected(client):
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock, return_value=TRANSCRIBED),
        patch("agent.graph.compile_latex", return_value=OK),
        patch("verifier.formalize.acompletion", AsyncMock(return_value=json.dumps(STATEMENT))),
    ):
        form = {"problem_statement": "Prove n^2 + n is even.", "typed_solution": "..."}
        job_id = (await client.post("/api/v1/jobs", data=form)).json()["job_id"]
        await _wait(client, job_id, "awaiting_confirmation")
        steps = (await client.get(f"/api/v1/jobs/{job_id}/steps")).json()["steps"]
        await client.post(f"/api/v1/jobs/{job_id}/confirm", json={"steps": steps})
        await client.post(f"/api/v1/jobs/{job_id}/statement/formalize", json={})
        await _wait(client, job_id, "awaiting_statement")

    edited = {"binders": "(n : ℤ)", "goal": "True := by\n#eval 1"}
    response = await client.post(f"/api/v1/jobs/{job_id}/statement/confirm", json=edited)
    assert response.status_code == 422
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["status"] == "awaiting_statement"


async def test_older_job_without_problem_text_is_refused(client):
    """A job confirmed before the problem box existed can't be formalized, and says why."""
    from db.engine import engine
    from db.models import JobStatus
    from db.repository import JobRepository
    from sqlmodel.ext.asyncio.session import AsyncSession

    async with AsyncSession(engine) as session:
        repo = JobRepository(session)
        await repo.create("oldjob000001", "demo", ["page.png"])  # pre-Step-1 defaults
        await repo.set_status("oldjob000001", JobStatus.CONFIRMED)

    response = await client.post("/api/v1/jobs/oldjob000001/statement/formalize", json={})
    assert response.status_code == 400
    assert "no official problem statement" in response.json()["detail"]
    job = (await client.get("/api/v1/jobs/oldjob000001")).json()
    assert job["status"] == "confirmed" and job["has_report"] is False


async def _completed_job(client) -> str:
    """Run a job through to a report (step 1 verified, step 2 refuted with n = 0)."""
    llm = AsyncMock(side_effect=[json.dumps(STATEMENT), json.dumps(STEPS)])
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock, return_value=TRANSCRIBED),
        patch("agent.graph.compile_latex", return_value=OK),
        patch("verifier.formalize.acompletion", llm),
    ):
        form = {"problem_statement": "Prove n^2 + n is even.", "typed_solution": "..."}
        job_id = (await client.post("/api/v1/jobs", data=form)).json()["job_id"]
        await _wait(client, job_id, "awaiting_confirmation")
        steps = (await client.get(f"/api/v1/jobs/{job_id}/steps")).json()["steps"]
        await client.post(f"/api/v1/jobs/{job_id}/confirm", json={"steps": steps})
        await client.post(f"/api/v1/jobs/{job_id}/statement/formalize", json={})
        await _wait(client, job_id, "awaiting_statement")
        await client.post(f"/api/v1/jobs/{job_id}/statement/confirm", json=STATEMENT)
        await _wait(client, job_id, "completed")
    return job_id


async def test_progress_counterexample_and_exports(client):
    job_id = await _completed_job(client)

    progress = (await client.get(f"/api/v1/jobs/{job_id}/verification/progress")).json()
    assert progress == {"stages": {"1": "done", "2": "done"}}

    report = (await client.get(f"/api/v1/jobs/{job_id}/report")).json()
    assert report["steps"][1]["counterexample"] == {"n": "0"}

    lean = await client.get(f"/api/v1/jobs/{job_id}/report/lean")
    assert lean.status_code == 200
    assert f'filename="slean_{job_id}.lean"' in lean.headers["content-disposition"]
    assert lean.text.startswith("import Mathlib") and "theorem problem (n : ℤ)" in lean.text

    markdown = await client.get(f"/api/v1/jobs/{job_id}/report/markdown")
    assert "| 2 | Counterexample Found |" in markdown.text
    assert "Prove n^2 + n is even." in markdown.text


async def test_reverify_from_an_edited_step(client, tmp_path):
    job_id = await _completed_job(client)
    fixed = {"steps": [{"kind": "claim", "prop": "Even (n * (n + 1))", "proof": "decide"}]}
    llm = AsyncMock(side_effect=[json.dumps(fixed)])
    with patch("verifier.formalize.acompletion", llm):
        response = await client.post(
            f"/api/v1/jobs/{job_id}/reverify",
            json={"from_step": 2, "latex": r"\( n(n+1) \) is even"},
        )
        assert response.json()["status"] == "verifying"
        await _wait(client, job_id, "completed")

    report = (await client.get(f"/api/v1/jobs/{job_id}/report")).json()
    assert report["steps"][0]["verdict"] == "VERIFIED"  # reused, not re-checked
    assert report["steps"][1]["lean"] == "Even (n * (n + 1))"
    steps = (await client.get(f"/api/v1/jobs/{job_id}/steps")).json()["steps"]
    assert steps[1]["latex"] == r"\( n(n+1) \) is even"
    edits = json.loads(
        (tmp_path / "data" / "jobs" / job_id / "output" / "step_edits.json").read_text("utf-8")
    )
    assert edits[0]["step"] == 2 and "odd" in edits[0]["before"]


async def test_reverify_is_refused_before_a_report_exists(client):
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock, return_value=TRANSCRIBED),
        patch("agent.graph.compile_latex", return_value=OK),
    ):
        form = {"problem_statement": "Prove n^2 + n is even.", "typed_solution": "..."}
        job_id = (await client.post("/api/v1/jobs", data=form)).json()["job_id"]
        await _wait(client, job_id, "awaiting_confirmation")
    response = await client.post(
        f"/api/v1/jobs/{job_id}/reverify", json={"from_step": 1, "latex": "x"}
    )
    assert response.status_code == 409


async def test_reverify_all_uses_saved_inputs(client, tmp_path):
    job_id = await _completed_job(client)
    output = tmp_path / "data" / "jobs" / job_id / "output"
    stale = output / "lean" / "obsolete.lean"
    stale.write_text("stale")
    saved = (output / "confirmed_steps.json").read_bytes()
    llm = AsyncMock(side_effect=[json.dumps(STATEMENT), json.dumps(STEPS)])
    with (
        patch("agent.graph.transcribe_text", new_callable=AsyncMock) as ocr,
        patch("verifier.formalize.acompletion", llm),
    ):
        response = await client.post(f"/api/v1/jobs/{job_id}/reverify-all", json={})
        assert response.status_code == 200
        assert (await _wait(client, job_id, "completed"))["has_report"]
        ocr.assert_not_called()
    assert not stale.exists() and saved == (output / "confirmed_steps.json").read_bytes()
    assert llm.call_count == 2
    assert "Prove n^2 + n is even." in llm.call_args_list[0].kwargs["messages"][1]["content"]
    progress = await client.get(f"/api/v1/jobs/{job_id}/verification/progress")
    assert progress.json()["stages"] == {"1": "done", "2": "done"}
