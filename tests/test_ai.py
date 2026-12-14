"""Offline F4 contracts and execution/audit regression tests."""

import copy
import json

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from backend.ai.client import ClaudeClient, MockClient, ProviderError
from backend.ai.registry import get_prompt
from backend.ai.service import AIExecutionError, AIService
from db.schema_v1 import ai_run


@pytest.fixture
def cases():
    roles = [
        {"role_id": str(n), "title": "Analyst", "skills": ["SQL"]} for n in range(3)
    ]
    questions = [
        {
            "category": category,
            "question": f"Explain example {n}?",
            "ideal_points": ["Use evidence"],
            "max_time_sec": 120,
        }
        for n, category in enumerate(
            ["knowledge"] * 3 + ["scenario"] * 2 + ["STAR"] * 2 + ["motivation"]
        )
    ]
    dimension = {"score": 80, "evidence": ["I checked the query"]}
    return {
        "P1": (
            {
                "traits": {"focus": 70},
                "aptitude": {"logic": 80},
                "interests": ["Data"],
                "roles": roles,
            },
            {
                "roles": [
                    {
                        "role_id": str(n),
                        "fit_pct": 90 - n,
                        "why": "SQL match",
                        "strengths": ["SQL"],
                        "watchouts": [],
                    }
                    for n in range(3)
                ]
            },
        ),
        "P2": (
            {
                "modules": [
                    {"module_id": "m", "title": "SQL", "skill_id": "s", "hours": 10}
                ],
                "skill_scores": {"s": 30},
                "target_hours": 10,
            },
            {
                "plan": [
                    {"module_id": "m", "hours": 10, "week": 1, "reason": "Skill gap"}
                ],
                "total_hours": 10,
                "expected_gain_points": 5,
            },
        ),
        "P3": ({"role": "Analyst", "skills": ["SQL"]}, {"questions": questions}),
        "P4": (
            {
                "transcript": "I checked the query before submitting.",
                "rubric_context": "SQL",
            },
            {
                **{
                    key: copy.deepcopy(dimension)
                    for key in (
                        "knowledge",
                        "problem_solving",
                        "communication",
                        "STAR",
                        "presence",
                    )
                },
                "overall": 80,
                "strengths": ["Checks", "Clarity", "Structure"],
                "improvements": ["Depth", "Examples", "Timing"],
            },
        ),
        "P5": (
            {"readiness": 60, "skill_gaps": {"SQL": 30}, "context": "Learning"},
            {
                "summary": "Practice SQL before retrying.",
                "actions": ["Read", "Practice", "Review"],
                "eta_days": 7,
            },
        ),
        "P6": (
            {
                "role": "Analyst",
                "skills": ["SQL"],
                "jobs": [
                    {
                        "job_id": "j",
                        "title": "Analyst",
                        "skills": ["SQL"],
                        "description": "Query data",
                    }
                ],
            },
            {"jobs": [{"job_id": "j", "score": 80, "reason": "SQL", "gaps": []}]},
        ),
    }


@pytest.fixture
def db():
    engine = sa.create_engine("sqlite://")
    ai_run.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.mark.parametrize("prompt_id", [f"P{n}" for n in range(1, 7)])
def test_all_prompt_fixtures_and_audit(db, cases, prompt_id):
    data, output = cases[prompt_id]
    result = AIService(db, MockClient([output])).execute(prompt_id, data, "WF-test")
    assert result["output"] == output
    row = db.execute(sa.select(ai_run)).one()
    assert (
        row.prompt_version == get_prompt(prompt_id).version
        and row.workflow == "WF-test"
    )
    assert row.model == "offline-mock-v1" and len(row.input_hash) == 64
    assert row.latency_ms >= 0 and row.input_tokens == row.output_tokens == 0


def test_retry_once_then_success(db, cases):
    data, output = cases["P5"]
    result = AIService(db, MockClient(["not JSON", output])).execute("P5", data)
    rows = db.execute(sa.select(ai_run)).all()
    assert len(rows) == 2 and result["output"] == output
    assert rows[0].output == {"error": "invalid_output", "attempt": 1, "route": "retry"}
    assert rows[0].input_hash == rows[1].input_hash


def test_two_failures_persist_without_raw_payload(db, cases):
    data, _ = cases["P5"]
    with pytest.raises(AIExecutionError) as error:
        AIService(db, MockClient(["private raw text"] * 3)).execute("P5", data)
    rows = db.execute(sa.select(ai_run)).all()
    assert len(rows) == len(error.value.run_ids) == 2
    assert rows[-1].output["route"] == "WF-14"
    assert "private" not in json.dumps([row.output for row in rows])


def test_provider_failure_is_not_retried(db, cases):
    class FailingClient:
        model = "unavailable"

        def complete(self, *args, **kwargs):
            raise ProviderError("sanitized")

    with pytest.raises(AIExecutionError):
        AIService(db, FailingClient()).execute("P5", cases["P5"][0])
    rows = db.execute(sa.select(ai_run)).all()
    assert len(rows) == 1 and rows[0].output["route"] == "WF-14"


def test_invalid_input_never_calls_provider(db, cases):
    data = {**cases["P5"][0], "candidate_email": "not-allowed"}
    with pytest.raises(ValueError):
        AIService(db, MockClient([])).execute("P5", data)
    assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == 0


def test_unknown_prompt_rejected():
    with pytest.raises(ValueError):
        get_prompt("../P1")


@pytest.mark.parametrize("prompt_id", [f"P{n}" for n in range(1, 7)])
def test_contextually_invalid_output_retries_then_fails(db, cases, prompt_id):
    data, output = copy.deepcopy(cases[prompt_id])
    if prompt_id == "P1":
        output["roles"][0]["role_id"] = "invented"
    elif prompt_id == "P2":
        output["plan"][0]["hours"] = 20
        output["total_hours"] = 20
    elif prompt_id == "P3":
        data["previous_questions"] = [output["questions"][0]["question"]]
    elif prompt_id == "P4":
        output["knowledge"]["evidence"] = ["Invented quote"]
    elif prompt_id == "P5":
        output["summary"] = "word " * 150
    else:
        output["jobs"][0]["job_id"] = "invented"
    with pytest.raises(AIExecutionError):
        AIService(db, MockClient([output, output])).execute(prompt_id, data)
    assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == 2


def test_claude_adapter_request_usage_and_retry_instruction(cases):
    import httpx

    def handler(request):
        payload = json.loads(request.content)
        assert request.url == "https://api.anthropic.com/v1/messages"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert payload["model"] == "approved-model"
        assert "previous response failed validation" in payload["system"]
        assert json.loads(payload["messages"][0]["content"]) == cases["P5"][0]
        return httpx.Response(
            200,
            json={
                "model": "approved-model",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": json.dumps(cases["P5"][1])}],
                "usage": {"input_tokens": 10, "output_tokens": 20},
            },
        )

    client = ClaudeClient("test-only", "approved-model", httpx.MockTransport(handler))
    result = client.complete(get_prompt("P5"), cases["P5"][0], retry=True)
    assert (result.input_tokens, result.output_tokens) == (10, 20)
    assert json.loads(result.text) == cases["P5"][1]


@pytest.mark.parametrize(
    "status,body",
    [
        (429, {"error": "private provider message"}),
        (200, {}),
        (200, {"usage": {"input_tokens": -1, "output_tokens": 1}}),
    ],
)
def test_provider_errors_are_sanitized(status, body):
    import httpx

    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    with pytest.raises(ProviderError, match="^AI provider request failed$"):
        ClaudeClient("test-only", "approved-model", transport).complete(
            get_prompt("P5"), {}
        )


def test_truncated_provider_output_is_not_accepted(cases):
    import httpx

    body = {
        "model": "approved-model",
        "stop_reason": "max_tokens",
        "content": [{"type": "text", "text": json.dumps(cases["P5"][1])}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    result = ClaudeClient("test-only", "approved-model", transport).complete(
        get_prompt("P5"), {}
    )
    assert result.text == ""
