"""Full mounted application, real migrations and candidate failure/retry journey."""

import json
from uuid import UUID, uuid4
from datetime import timedelta
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from backend.app import core
from backend.ai.client import Completion
from backend.events import worker
from db import schema_v1 as t
from db.schema_v5 import job_detail
from db.schema_v8 import question_usage, assessment_session


class Provider:
    model = "offline-acceptance"

    def __init__(self):
        self.calls = 0
        self.interview_score = 90

    def complete(self, prompt, data, retry=False):
        self.calls += 1
        if prompt.id == "P1":
            output = {
                "roles": sorted(
                    [
                        dict(
                            role_id=r["role_id"],
                            fit_pct=(
                                r.get("computed_fit")
                                if r.get("computed_fit") is not None
                                else 95 - i
                            ),
                            why="Matches measured strengths",
                            strengths=["Analysis"],
                            watchouts=["Practice"],
                        )
                        for i, r in enumerate(data["roles"][:3])
                    ],
                    key=lambda r: -r["fit_pct"],
                )
            }
        elif prompt.id == "P3":
            output = {
                "questions": [
                    dict(
                        category=c,
                        question=f"Scenario {self.calls} question {i}",
                        ideal_points=["Use evidence"],
                        max_time_sec=120,
                    )
                    for i, c in enumerate(
                        ["knowledge"] * 3
                        + ["scenario"] * 2
                        + ["STAR"] * 2
                        + ["motivation"]
                    )
                ]
            }
        elif prompt.id == "P4":
            output = {
                name: dict(
                    score=self.interview_score, evidence=[data["transcript"][:30]]
                )
                for name in (
                    "knowledge",
                    "problem_solving",
                    "communication",
                    "STAR",
                    "presence",
                )
            }
            output |= dict(
                overall=self.interview_score,
                strengths=["One", "Two", "Three"],
                improvements=["A", "B", "C"],
            )
        else:
            output = dict(
                summary="Keep practising the measured gaps and complete the next stage.",
                actions=["Study", "Practise", "Review"],
                eta_days=7,
            )
        return Completion(json.dumps(output), self.model)


@pytest.fixture
def platform(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path/'journey.db'}"
    for name, value in dict(
        DATABASE_URL=url,
        SECRET_KEY="synthetic-api-secret",
        ADMIN_API_TOKEN="synthetic-admin",
        SESSION_TOKEN_SECRET="s" * 40,
        CANDIDATE_TOKEN_SECRET="c" * 40,
        EVENT_PUBLISH_TOKEN="synthetic-events",
        JOB_LINK_SECRET="j" * 40,
        WEBHOOK_SECRET="synthetic-automation-test-secret",
        JD_QUESTIONS_PER_TEST="2",
    ).items():
        monkeypatch.setenv(name, value)
    command.upgrade(Config("alembic.ini"), "head")
    engine = sa.create_engine(url, connect_args={"check_same_thread": False})
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(core, "_engine", engine)
    monkeypatch.setattr(core, "_session_factory", factory)
    from backend.app.config import get_settings

    get_settings.cache_clear()
    from backend.app.main import app

    provider = Provider()
    monkeypatch.setattr(worker, "get_ai_client", lambda: provider)
    with TestClient(app) as client:
        yield client, factory, provider
    engine.dispose()
    get_settings.cache_clear()


ADMIN = {"Authorization": "Bearer synthetic-admin"}


def request(client, path, body, method="POST", headers=ADMIN):
    result = client.request(method, path, json=body, headers=headers)
    assert result.status_code in (200, 201, 202), result.text
    return result.json()


def drain(factory, provider):
    for _ in range(30):
        if not worker.run_once(factory, lambda: provider):
            from db.schema_v7 import event_inbox

            with factory() as db:
                failed = [
                    dict(r)
                    for r in db.execute(
                        sa.select(
                            event_inbox.c.status,
                            event_inbox.c.payload,
                            event_inbox.c.outcome,
                        ).where(event_inbox.c.status.in_(("failed", "reconciliation")))
                    ).mappings()
                ]
            assert not failed, failed
            return
    pytest.fail("Worker did not drain")


def provision(client, factory):
    institution = request(client, "/api/v1/institutions", {"name": "Example College"})
    batch = request(
        client, "/api/v1/batches", dict(name="2027", institution_id=institution["id"])
    )
    candidate = request(
        client,
        "/api/v1/candidates",
        dict(name="Candidate", email="candidate@example.test", batch_id=batch["id"]),
    )
    request(client, "/api/v1/journeys", dict(candidate_id=candidate["id"]))
    request(
        client,
        "/admin/journey/accounts",
        dict(
            email=candidate["email"],
            password="synthetic-password-123",
            role="candidate",
            candidate_id=candidate["id"],
        ),
    )
    skill = request(client, "/api/v1/skills", dict(name="Analysis", category="Domain"))
    roles = [
        request(client, "/api/v1/roles", dict(name=f"Analyst {i}")) for i in range(3)
    ]
    role = roles[0]
    request(
        client,
        f"/api/v1/roles/{role['id']}/skills",
        dict(role_id=role["id"], skill_id=skill["id"], weight=1),
    )
    request(
        client,
        f"/admin/journey/roles/{role['id']}/profile",
        dict(
            jd_text="Analyse data and solve business problems.",
            trait_weights={"traits.analysis": 1, "aptitude.logic": 1},
            rubric_skills={"communication": [skill["id"]]},
        ),
        "PUT",
    )
    request(client, "/admin/journey/thresholds", {"cooloff_days": 0}, "PUT")
    for group in (
        "traits.analysis",
        "aptitude.logic",
        "interests.analysis",
        "work_style.analysis",
    ):
        request(
            client,
            "/admin/journey/questions",
            dict(
                kind="PSYCHOMETRIC",
                bank_id="psychometric",
                dimension=group,
                prompt="Choose the best description: " + group,
                options=["Often", "Sometimes"],
                answer={"0": 100, "1": 50},
                weight=1,
            ),
        )
    definitions = []
    for seq in (1, 2):
        bank = f"bank-{seq}"
        definitions.append(
            request(
                client,
                "/admin/journey/jd-definitions",
                dict(
                    role_id=role["id"],
                    seq=seq,
                    title=f"JD {seq}",
                    duration_min=45,
                    question_bank_id=bank,
                ),
                "PUT",
            )
        )
        for i in range(6):
            request(
                client,
                "/admin/journey/questions",
                dict(
                    kind="JD",
                    bank_id=bank,
                    skill_id=skill["id"],
                    prompt=f"Question {seq}-{i}",
                    options=["Correct", "Incorrect"],
                    answer=0,
                    weight=1,
                ),
            )
    request(
        client,
        "/admin/journey/modules",
        dict(
            role_id=role["id"],
            skill_id=skill["id"],
            title="Targeted study",
            hours=80,
            level="Foundation",
            content_url="https://learning.example.test/module",
            track="BOTH",
        ),
    )
    for track in ("A", "B"):
        request(
            client,
            "/admin/journey/questions",
            dict(
                kind="QUIZ",
                bank_id=f"quiz:{role['id']}:{track}",
                prompt="Learning check",
                options=["Correct", "Incorrect"],
                answer=0,
                weight=1,
            ),
        )
    login = request(
        client,
        "/session/login",
        dict(email=candidate["email"], password="synthetic-password-123"),
        headers={},
    )
    return (
        candidate,
        role,
        definitions,
        {"Authorization": "Bearer " + login["access_token"]},
        institution,
    )


def assessment(client, auth, start, option=0):
    row = request(client, "/candidate/journey/assessments", start, headers=auth)
    assert all("answer" not in q and "weight" not in q for q in row["questions"])
    result = request(
        client,
        f"/candidate/journey/assessments/{row['id']}/submit",
        dict(answers={q["id"]: option for q in row["questions"]}),
        headers=auth,
    )
    return row, result


def learn(client, auth, factory, provider):
    plan = client.get("/candidate/journey", headers=auth).json()["learning"]
    assert plan["due_date"] and plan["items"][0]["week_no"] == 1
    for item in plan["items"]:
        request(
            client,
            f"/candidate/journey/learning/{item['id']}/progress",
            dict(progress_pct=100),
            "PUT",
            auth,
        )
    assessment(client, auth, dict(kind="QUIZ", plan_id=plan["plan_id"]))
    drain(factory, provider)


def test_candidate_fail_learn_retry_interview_then_jobs(platform):
    client, factory, provider = platform
    candidate, role, definitions, auth, _ = provision(client, factory)
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/api/v1/candidates").status_code == 401
    assert client.get("/api/v1/candidates", headers=auth).status_code == 401
    assessment(client, auth, dict(kind="PSYCHOMETRIC"))
    drain(factory, provider)
    request(client, "/candidate/journey/role", dict(role_id=role["id"]), headers=auth)
    drain(factory, provider)
    for definition in definitions:
        assessment(client, auth, dict(kind="JD", definition_id=definition["id"]), 1)
        drain(factory, provider)
    assert (
        client.get("/candidate/journey", headers=auth).json()["journey"]["state"]
        == "LEARNING_A"
    )
    learn(client, auth, factory, provider)
    for definition in definitions:
        assessment(client, auth, dict(kind="JD", definition_id=definition["id"]), 0)
        drain(factory, provider)
    dashboard = client.get("/candidate/journey", headers=auth).json()
    assert dashboard["journey"]["state"] == "AI_INTERVIEW"
    provider.interview_score = 70
    for script in client.get("/candidate/journey/interviews", headers=auth).json():
        assert all("ideal_points" not in q for q in script["questions"])
        request(
            client,
            "/candidate/journey/interviews",
            dict(
                stage_attempt_id=script["stage_attempt_id"],
                seq=script["seq"],
                answers=["I gathered evidence and solved the case."] * 8,
                consent=True,
            ),
            headers=auth,
        )
        drain(factory, provider)
    assert (
        client.get("/candidate/journey", headers=auth).json()["journey"]["state"]
        == "LEARNING_B"
    )
    learn(client, auth, factory, provider)
    provider.interview_score = 90
    with factory.begin() as db:
        for i in range(10):
            db.execute(
                t.job_posting.insert().values(
                    source="licensed-test",
                    external_id=str(i),
                    title=role["name"],
                    company=f"Employer {i}",
                    location="Chennai",
                    skills=["Analysis"],
                    url=f"https://jobs.example.test/{i}",
                    posted_at=t.now().date(),
                )
            )
    for script in client.get("/candidate/journey/interviews", headers=auth).json():
        if script["closed"]:
            continue
        request(
            client,
            "/candidate/journey/interviews",
            dict(
                stage_attempt_id=script["stage_attempt_id"],
                seq=script["seq"],
                answers=["I gathered fresh evidence and solved the case."] * 8,
                consent=True,
            ),
            headers=auth,
        )
        drain(factory, provider)
    dashboard = client.get("/candidate/journey", headers=auth).json()
    assert dashboard["journey"]["state"] == "JOB_MATCHING"
    assert dashboard["readiness"][0]["band"] == "Job Ready"
    deliveries = client.get("/candidate/deliveries", headers=auth).json()["items"]
    assert len(deliveries) == 10
    summary = client.get("/candidate/journey/report.pdf?certificate=true", headers=auth)
    assert summary.status_code == 200 and summary.content.startswith(b"%PDF-1.4")
    assert b"JOB READINESS CERTIFICATE" in summary.content
    tracked = client.get(
        f"/candidate/journey/job-links/{deliveries[0]['id']}", headers=auth
    ).json()["path"]
    redirect = client.get(tracked, follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"].startswith(
        "https://jobs.example.test/"
    )
    assert (
        client.get(
            tracked[:-1] + ("0" if tracked[-1] != "0" else "1"), follow_redirects=False
        ).status_code
        == 404
    )
    request(
        client, f"/candidate/deliveries/{deliveries[0]['id']}/clicked", {}, headers=auth
    )
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(question_usage)) == 8
    assert (
        request(client, "/session/logout", {}, headers=auth)["status"] == "signed_out"
    )
    assert client.get("/candidate/journey", headers=auth).status_code == 401


def test_assessment_resume_ownership_timer_and_preferences(platform):
    client, factory, provider = platform
    candidate, role, definitions, auth, institution = provision(client, factory)
    first = request(
        client,
        "/candidate/journey/assessments",
        dict(kind="PSYCHOMETRIC"),
        headers=auth,
    )
    q = first["questions"][0]["id"]
    request(
        client,
        f"/candidate/journey/assessments/{first['id']}/answers",
        dict(answers={q: 1}),
        "PUT",
        auth,
    )
    resumed = request(
        client,
        "/candidate/journey/assessments",
        dict(kind="PSYCHOMETRIC"),
        headers=auth,
    )
    assert resumed["id"] == first["id"] and resumed["answers"][q] == 1
    assert first["expires_at"].endswith("Z") or first["expires_at"].endswith("+00:00")
    # Trusted candidate token with another identity cannot read this session.
    from tests.test_candidate_delivery import bearer

    foreign = bearer("c" * 40, uuid4())
    assert (
        client.get(
            f"/candidate/journey/assessments/{first['id']}", headers=foreign
        ).status_code
        == 404
    )
    with factory.begin() as db:
        db.execute(
            assessment_session.update()
            .where(assessment_session.c.id == UUID(first["id"]))
            .values(expires_at=t.now() - timedelta(seconds=1))
        )
    assert (
        client.put(
            f"/candidate/journey/assessments/{first['id']}/answers",
            json=dict(answers={q: 0}),
            headers=auth,
        ).status_code
        == 409
    )
    request(
        client,
        "/candidate/preferences",
        dict(
            experience_months=24,
            preferred_locations=["Remote"],
            employment_types=["full_time"],
            minimum_salary="500000.00",
            currency="INR",
        ),
        "PUT",
        auth,
    )
    assert (
        client.get("/candidate/preferences", headers=auth).json()["minimum_salary"]
        == "500000"
    )
    # Staff scope is persisted, not caller-controlled through query parameters.
    request(
        client,
        "/admin/journey/accounts",
        dict(
            email="tpo@example.test",
            password="synthetic-password-123",
            role="tpo",
            institution_id=institution["id"],
        ),
    )
    token = request(
        client,
        "/session/login",
        dict(email="tpo@example.test", password="synthetic-password-123"),
        headers={},
    )["access_token"]
    staff = {"Authorization": "Bearer " + token}
    assert (
        client.get(
            "/staff/dashboard?institution_id=" + str(uuid4()), headers=staff
        ).status_code
        == 200
    )
    assert client.get("/candidate/journey", headers=staff).status_code == 403


def test_mentor_release_audit_and_job_eligibility(platform):
    client, factory, provider = platform
    candidate, role, definitions, auth, _ = provision(client, factory)
    with factory.begin() as db:
        j = (
            db.execute(
                sa.select(t.journey).where(
                    t.journey.c.candidate_id == UUID(candidate["id"])
                )
            )
            .mappings()
            .one()
        )
        db.execute(
            t.journey.update()
            .where(t.journey.c.id == j["id"])
            .values(target_role_id=UUID(role["id"]), state="JD_ASSESSMENT")
        )
        for cycle in (1, 2):
            db.execute(
                t.stage_attempt.insert().values(
                    journey_id=j["id"],
                    stage="JD",
                    cycle_no=cycle,
                    avg_score=20,
                    decision="LEARNING_A",
                    threshold_used=90,
                    started_at=t.now(),
                    closed_at=t.now(),
                )
            )
        stage = uuid4()
        db.execute(
            t.stage_attempt.insert().values(
                id=stage, journey_id=j["id"], stage="JD", cycle_no=3, started_at=t.now()
            )
        )
    from backend.automation.service import execute_atomic
    from backend.automation.api import AutomationRequest

    for seq, definition in enumerate(definitions, 1):
        with factory() as db:
            status, result = execute_atomic(
                db,
                str(uuid4()),
                str(uuid4()),
                "WF-04",
                AutomationRequest(
                    event="jd.scored",
                    journey_id=j["id"],
                    data=dict(
                        stage_attempt_id=str(stage),
                        seq=seq,
                        jd_def_id=definition["id"],
                        score=20,
                    ),
                ),
            )
        assert status == 200
    assert result["state"] == "MENTOR_FLAG"
    flags = client.get("/admin/journey/mentor-flags", headers=ADMIN).json()
    assert len(flags) == 1
    request(
        client,
        f"/admin/journey/mentor-flags/{flags[0]['id']}/release",
        dict(reason="Reviewed the evidence and approved targeted remediation."),
    )
    drain(factory, provider)
    assert (
        client.get("/candidate/journey", headers=auth).json()["journey"]["state"]
        == "LEARNING_A"
    )
    # Neither administrators nor workers can edit or erase existing audit records.
    with pytest.raises(sa.exc.IntegrityError), factory.begin() as db:
        db.execute(t.event_log.update().values(actor="changed"))
    with pytest.raises(sa.exc.IntegrityError), factory.begin() as db:
        db.execute(t.event_log.delete())
    request(
        client,
        "/candidate/preferences",
        dict(
            experience_months=24,
            preferred_locations=["Chennai"],
            employment_types=["full_time"],
            minimum_salary="1000",
            currency="INR",
        ),
        "PUT",
        auth,
    )
    with factory.begin() as db:
        db.execute(
            t.journey.update().where(t.journey.c.id == j["id"]).values(state="ROLE_FIT")
        )
        for kind in (
            "good",
            "inactive",
            "expired",
            "old",
            "experience",
            "salary",
            "type",
            "location",
        ):
            job = uuid4()
            db.execute(
                t.job_posting.insert().values(
                    id=job,
                    source="licensed",
                    external_id=kind,
                    title=role["name"],
                    company=kind,
                    location="Mumbai" if kind == "location" else "Chennai",
                    skills=["Analysis"],
                    url="https://jobs.example.test/" + kind,
                    posted_at=t.now().date()
                    - timedelta(days=40 if kind == "old" else 1),
                )
            )
            db.execute(
                job_detail.insert().values(
                    job_id=job,
                    min_experience_months=36 if kind == "experience" else 0,
                    max_experience_months=60,
                    employment_type="part_time" if kind == "type" else "full_time",
                    salary_min=0,
                    salary_max=500 if kind == "salary" else 2000,
                    currency="INR",
                    active=kind != "inactive",
                    expires_at=(
                        t.now() - timedelta(days=1) if kind == "expired" else None
                    ),
                )
            )
    matches = client.get(f"/api/v1/journeys/{j['id']}/job-matches", headers=ADMIN)
    assert matches.status_code == 200, matches.text
    assert [r["company"] for r in matches.json()] == ["good"]


def test_licensed_json_poll_validation_replay_and_secret_handling(
    platform, monkeypatch
):
    import httpx
    from backend.jobs.sources import LicensedJSONSource, poll

    client, factory, provider = platform
    monkeypatch.setenv(
        "JOB_FEED_LICENSES_JSON", json.dumps({"licensed-test": "Agreement-123"})
    )
    feed = dict(
        source="licensed-test",
        postings=[
            dict(
                external_id="job1",
                title="Analyst",
                company="Example",
                url="https://jobs.example.test/1",
                skills=["SQL"],
            )
        ],
    )

    def handler(request):
        assert request.headers["Authorization"] == "Bearer synthetic-source-token"
        return httpx.Response(200, json=feed)

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        source = LicensedJSONSource(
            "licensed-test",
            "https://feed.example.test/jobs",
            "synthetic-source-token",
            transport,
        )
        assert poll(factory, [source]) == 1
        assert poll(factory, [source]) == 1
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(t.job_posting)) == 1
        audit = db.execute(sa.select(t.event_log.c.payload)).scalars().all()
        assert "synthetic-source-token" not in json.dumps(audit)
    with pytest.raises(ValueError):
        LicensedJSONSource("licensed-test", "http://insecure.example.test/jobs")
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json=feed | {"source": "other"})
        )
    ) as transport:
        with pytest.raises(ValueError):
            LicensedJSONSource(
                "licensed-test", "https://feed.example.test/jobs", client=transport
            ).fetch()


def test_integration_callback_signature_exact_replay_and_assignment_contract(platform):
    client, factory, provider = platform
    candidate, role, definitions, auth, _ = provision(client, factory)
    from tests.test_automation import signed

    with factory() as db:
        journey = db.scalar(
            sa.select(t.journey.c.id).where(
                t.journey.c.candidate_id == UUID(candidate["id"])
            )
        )
    path = "/integrations/psychometric"
    body = json.dumps(
        dict(
            event="psychometric.submitted",
            journey_id=str(journey),
            data=dict(
                traits={"analysis": 80},
                aptitude={"logic": 80},
                interests={"analysis": 80},
                fit_score=80,
            ),
        )
    ).encode()
    headers = signed(body, path)
    first = client.post(path, content=body, headers=headers)
    assert first.status_code == 202, first.text
    replay = client.post(path, content=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == first.json()["id"]
    altered = body + b" "
    conflict = client.post(
        path,
        content=altered,
        headers=signed(altered, path, request_id=headers["x-webhook-request-id"]),
    )
    assert conflict.status_code == 409
    assert client.post(path, content=body, headers={}).status_code == 401
    path = "/integrations/assignments/poll"
    poll_body = json.dumps(
        dict(event="assignments.requested", journey_id=None, data=dict(limit=20))
    ).encode()
    assignments = client.post(path, content=poll_body, headers=signed(poll_body, path))
    assert assignments.status_code == 200, assignments.text
    assert len(assignments.json()["items"]) == 1
    assert "email" not in json.dumps(
        assignments.json()
    ) and "password" not in json.dumps(assignments.json())
