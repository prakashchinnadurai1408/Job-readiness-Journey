"""LMS V1 learning integration: signed bridge calls, launch link, progress sync into WF-09."""
import json
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa

from backend.journey import lms
from db import schema_v1 as t
from tests.test_external_stages import callback
from tests.test_journey_delivery import assessment, drain, platform, provision  # noqa: F401

APP = "https://lms.example.test"
MODULE = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def lms_env(monkeypatch):
    monkeypatch.setenv("LMS_V1_APP_URL", APP + "/")
    monkeypatch.setenv("LMS_V1_FUNCTIONS_URL", APP + "/sb/functions/v1")
    monkeypatch.setenv("LMS_V1_ANON_KEY", "anon-jwt")
    monkeypatch.setenv("LMS_V1_BRIDGE_SECRET", "s3cret")


def test_module_id_only_for_lms_module_urls(lms_env):
    assert lms.module_id(f"{APP}/modules/{MODULE.upper()}") == MODULE
    assert lms.module_id(f"{APP}/modules/{MODULE}/") == MODULE
    assert lms.module_id(f"{APP}/modules/not-a-uuid") is None
    assert lms.module_id(f"https://other.example.test/modules/{MODULE}") is None
    assert lms.module_id(f"{APP}.evil.test/modules/{MODULE}") is None
    assert lms.module_id(None) is None


def test_signature_matches_the_lms_bridge():
    # Same vector as supabase/functions/jr-lms-bridge/logic.test.ts in LMS V1.
    assert lms.signature(
        "s3cret", "1800000000", "0f8fad5b-d9cb-469f-a165-70867728950e", b'{"action":"sync"}'
    ) == "sha256=487b5e04c681798c15e36899afed08056d0b05f37b5658422fda33c32b921903"


def test_unconfigured_integration_fails_loudly(monkeypatch):
    monkeypatch.delenv("LMS_V1_BRIDGE_SECRET", raising=False)
    monkeypatch.setenv("LMS_V1_APP_URL", APP)
    with pytest.raises(lms.LmsError) as err:
        lms.call("sync", {})
    assert err.value.status is None and "LMS_V1" in err.value.message


def test_quiz_pass_needs_an_attempt_and_an_80_average():
    assert not lms.quiz_passed([dict(best_quiz_pct=None)])
    assert lms.quiz_passed([dict(best_quiz_pct=90), dict(best_quiz_pct=70), dict(best_quiz_pct=None)])
    assert not lms.quiz_passed([dict(best_quiz_pct=90), dict(best_quiz_pct=60)])


def test_plan_update_never_lowers_progress_or_withdraws_a_pass():
    plan = dict(id=uuid4(), quiz_passed=True)
    item = dict(id=uuid4(), progress_pct=50, lms_module_id=MODULE)
    other = dict(id=uuid4(), progress_pct=20, lms_module_id=None)
    lower = [dict(module_id=MODULE, progress_pct=30, best_quiz_pct=10)]
    assert lms.plan_update(plan, [item, other], lower) is None
    data = lms.plan_update(plan, [item, other], [dict(module_id=MODULE, progress_pct=75, best_quiz_pct=None)])
    assert data["quiz_passed"] is True
    assert [p["progress_pct"] for p in data["progress"]] == [75.0, 20.0]


def to_learning(client, factory, provider, monkeypatch):
    """External JD scores of 50 fail the 90 gate, so WF-05 builds a Track A plan."""
    monkeypatch.setenv("EXTERNAL_STAGES", "jd,interview")
    candidate, role, definitions, auth, _ = provision(client, factory)
    assessment(client, auth, dict(kind="PSYCHOMETRIC"))
    drain(factory, provider)
    client.post("/candidate/journey/role", json=dict(role_id=role["id"]), headers=auth)
    drain(factory, provider)
    with factory.begin() as db:
        journey = db.scalar(sa.select(t.journey.c.id).where(t.journey.c.candidate_id == UUID(candidate["id"])))
        attempt = db.scalar(sa.select(t.stage_attempt.c.id).where(t.stage_attempt.c.journey_id == journey))
        skill = db.scalar(sa.select(t.skill.c.id))
        db.execute(t.learning_module.update().values(content_url=f"{APP}/modules/{MODULE}"))
    # One external role-based test per attempt (EXTERNAL_STAGES=jd).
    callback(client, "jd-assessment", "jd.scored", journey, dict(
        stage_attempt_id=str(attempt), seq=1, score=50,
        jd_def_id=next(d["id"] for d in definitions if d["seq"] == 1), question_set_id=str(uuid4()),
        skill_scores=[dict(skill_id=str(skill), score=50, max_score=100)],
    ))
    drain(factory, provider)
    assert client.get("/candidate/journey", headers=auth).json()["journey"]["state"] == "LEARNING_A"
    return journey, auth


def test_launch_and_sync_unlock_the_retake(platform, lms_env, monkeypatch):
    client, factory, provider = platform
    journey, auth = to_learning(client, factory, provider, monkeypatch)
    plan = client.get("/candidate/journey", headers=auth).json()["learning"]
    item = plan["items"][0]
    assert plan["lms"] is True and item["lms"] is True

    # Self-reported progress is refused for LMS V1 modules.
    refused = client.put(f"/candidate/journey/learning/{item['id']}/progress", json=dict(progress_pct=100), headers=auth)
    assert refused.status_code == 409

    # Launch: the bridge's one-time link is passed through; its refusals reach the student.
    real_call = lms.call
    calls = []

    def fake_call(action, payload, transport=None):
        calls.append((action, payload))
        return dict(url="https://lms.example.test/sb/auth/v1/verify?token=x")

    monkeypatch.setattr(lms, "call", fake_call)
    launched = client.post(f"/candidate/journey/learning/{item['id']}/launch", headers=auth)
    assert launched.status_code == 200 and launched.json()["url"].startswith("https://")
    assert calls[0][1]["module_id"] == MODULE and calls[0][1]["learner"]["email"] == "candidate@example.test"
    assert calls[0][1]["learner"]["institute"] == "Example College"

    def refuse(action, payload, transport=None):
        raise lms.LmsError(422, "A 10-digit mobile number is needed to create the LMS V1 account")

    monkeypatch.setattr(lms, "call", refuse)
    blocked = client.post(f"/candidate/journey/learning/{item['id']}/launch", headers=auth)
    assert blocked.status_code == 409 and "mobile" in blocked.json()["detail"]
    monkeypatch.setattr(lms, "call", real_call)

    # Sync: signed request; LMS V1 reports full progress and a passed quiz.
    seen = []

    def bridge(request):
        body = request.content
        expected = lms.signature("s3cret", request.headers["x-jr-timestamp"], request.headers["x-jr-request-id"], body)
        assert request.headers["x-jr-signature"] == expected
        assert request.url.path == "/sb/functions/v1/jr-lms-bridge"
        payload = json.loads(body)
        seen.append(payload)
        return httpx.Response(200, json=dict(lms_user_id=str(uuid4()), created=True, granted=1, modules=[
            dict(module_id=MODULE, progress_pct=100, best_quiz_pct=90, quiz_attempts=1)]))

    transport = httpx.MockTransport(bridge)
    assert lms.sync_all(factory, transport=transport) == dict(plans=1, updated=1, failed=0)
    assert seen[0]["action"] == "sync" and seen[0]["module_ids"] == [MODULE]
    # Same LMS figures again before the worker ran: the same event, never a second one.
    from db.schema_v7 import event_inbox

    with factory() as db:
        before = db.scalar(sa.select(sa.func.count()).select_from(event_inbox))
    lms.sync_all(factory, transport=transport)
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(event_inbox)) == before
    drain(factory, provider)
    with factory() as db:
        status = db.scalar(sa.select(t.learning_plan.c.status).where(t.learning_plan.c.journey_id == journey))
    assert status == "COMPLETED"
    # Cool-off is 0 in the fixture, so the follow-up retry opens the next JD cycle.
    dashboard = client.get("/candidate/journey", headers=auth).json()
    assert dashboard["journey"]["state"] == "JD_ASSESSMENT", dashboard


def test_bridge_outage_is_counted_not_raised(platform, lms_env, monkeypatch):
    client, factory, provider = platform
    to_learning(client, factory, provider, monkeypatch)
    down = httpx.MockTransport(lambda request: httpx.Response(503, json=dict(error="down")))
    assert lms.sync_all(factory, transport=down) == dict(plans=1, updated=0, failed=1)


def test_generated_course_unblocks_the_plan(platform, lms_env, monkeypatch):
    """A role with no catalogue: WF-05 blocks, the generated LMS V1 course is registered, the plan is built."""
    from backend.journey import courses

    client, factory, provider = platform
    monkeypatch.setenv("EXTERNAL_STAGES", "jd,interview")
    candidate, role, definitions, auth, _ = provision(client, factory)
    with factory.begin() as db:
        db.execute(t.learning_module.delete())
    assessment(client, auth, dict(kind="PSYCHOMETRIC"))
    drain(factory, provider)
    client.post("/candidate/journey/role", json=dict(role_id=role["id"]), headers=auth)
    drain(factory, provider)
    with factory.begin() as db:
        journey = db.scalar(sa.select(t.journey.c.id).where(t.journey.c.candidate_id == UUID(candidate["id"])))
        attempt = db.scalar(sa.select(t.stage_attempt.c.id).where(t.stage_attempt.c.journey_id == journey))
        skill = db.scalar(sa.select(t.skill.c.id))
    callback(client, "jd-assessment", "jd.scored", journey, dict(
        stage_attempt_id=str(attempt), seq=1, score=50,
        jd_def_id=next(d["id"] for d in definitions if d["seq"] == 1), question_set_id=str(uuid4()),
        skill_scores=[dict(skill_id=str(skill), score=50, max_score=100)],
    ))
    drain(factory, provider)
    with factory() as db:
        assert db.scalar(sa.select(t.learning_plan.c.id).where(t.learning_plan.c.journey_id == journey)) is None

    # Off by default: nothing is generated.
    assert courses.ensure_all(factory) == dict(roles=0, added=0, failed=0)
    monkeypatch.setenv("LMS_V1_COURSE_GENERATION", "on")
    course, practice, mock = (str(uuid4()) for _ in range(3))
    writes = []

    def bridge(request):
        payload = json.loads(request.content)
        assert payload["role"] == role["name"]
        ready = payload["action"] == "course_write" and len(writes) >= 1
        if payload["action"] == "course_write":
            writes.append(payload)
        return httpx.Response(200, json=dict(role=role["name"], modules=[
            dict(module_id=course, kind="course", title="Course", hours=30, track="BOTH", ready=ready,
                 pending_videos=0 if len(writes) >= 3 else 4),
            dict(module_id=practice, kind="practice", title="Practice tests", hours=30, track="BOTH", ready=True),
            dict(module_id=mock, kind="mock", title="Mock interviews", hours=30, track="B", ready=True),
        ]))

    transport = httpx.MockTransport(bridge)
    assert courses.ensure_all(factory, transport) == dict(roles=1, added=3, failed=0)
    assert len(writes) == 3  # keeps writing until the course is ready and its videos are attached
    drain(factory, provider)
    with factory() as db:
        plan = db.execute(sa.select(t.learning_plan).where(t.learning_plan.c.journey_id == journey)).mappings().one()
        urls = set(db.scalars(
            sa.select(t.learning_module.c.content_url)
            .join(t.learning_plan_item, t.learning_plan_item.c.module_id == t.learning_module.c.id)
            .where(t.learning_plan_item.c.plan_id == plan["id"])
        ))
    assert plan["status"] == "ASSIGNED" and plan["track"] == "A"
    assert urls <= {f"{APP}/modules/{course}", f"{APP}/modules/{practice}"}
    # Catalogue now covers Track A and B: the role is not generated again.
    assert courses.ensure_all(factory, transport) == dict(roles=0, added=0, failed=0)


def test_course_generation_outage_is_counted_not_raised(platform, lms_env, monkeypatch):
    from backend.journey import courses

    client, factory, provider = platform
    candidate, role, *_ = provision(client, factory)
    with factory.begin() as db:
        db.execute(t.learning_module.delete())
        db.execute(t.journey.update().values(target_role_id=UUID(role["id"]), state="ROLE_SELECTED"))
    monkeypatch.setenv("LMS_V1_COURSE_GENERATION", "on")
    down = httpx.MockTransport(lambda request: httpx.Response(503, json=dict(error="gateway down")))
    assert courses.ensure_all(factory, down) == dict(roles=1, added=0, failed=1)


def test_portal_testing_shortcut_completes_learning_and_unlocks_the_retake(platform, lms_env, monkeypatch):
    from tests.test_portal import portal

    client, factory, provider = platform
    journey, auth = to_learning(client, factory, provider, monkeypatch)
    items = client.get("/candidate/journey", headers=auth).json()["learning"]["items"]
    email = "candidate@example.test"

    monkeypatch.delenv("PORTAL_TEST_ACTIONS", raising=False)
    portal(client, "students/learning-complete", "portal.learning-complete",
           dict(email=email, item_id=items[0]["id"]), 403)

    monkeypatch.setenv("PORTAL_TEST_ACTIONS", "true")
    portal(client, "students/learning-complete", "portal.learning-complete",
           dict(email=email, item_id=str(uuid4())), 404)
    for item in items:
        state = client.get("/candidate/journey", headers=auth).json()["journey"]["state"]
        if state != "LEARNING_A":
            break
        portal(client, "students/learning-complete", "portal.learning-complete", dict(email=email, item_id=item["id"]))
        drain(factory, provider)
    with factory() as db:
        done = db.scalar(sa.select(sa.func.count()).select_from(t.learning_plan_item).where(
            t.learning_plan_item.c.progress_pct == 100))
    assert done >= 1
    assert client.get("/candidate/journey", headers=auth).json()["journey"]["state"] == "JD_ASSESSMENT", \
        "a completed plan starts the new role-based test attempt as LMS progress would"
    # The plan is closed now: another click is refused.
    portal(client, "students/learning-complete", "portal.learning-complete",
           dict(email=email, item_id=items[-1]["id"]), 409)
