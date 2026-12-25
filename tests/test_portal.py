"""PluginLive portal API: start from the student portal, Behaviour scores, role, institute settings."""
import json
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from db import schema_v1 as t
from tests.test_automation import signed
from tests.test_external_stages import callback
from tests.test_journey_delivery import drain, platform, provision  # noqa: F401

EMAIL = "Portal.Student@Example.test"
INSTITUTE = "11111111-2222-3333-4444-555555555555"


def portal(client, path, event, data, status=200):
    full = f"/portal/{path}"
    body = json.dumps(dict(event=event, journey_id=None, data=data)).encode()
    response = client.post(full, content=body, headers=signed(body, full))
    assert response.status_code == status, response.text
    return response.json()


def start(client, interests=("Investigative",)):
    return portal(client, "students/start", "portal.start", dict(
        email=EMAIL, name="Portal Student", institute_ref=INSTITUTE, institute_name="Portal College",
        interests=list(interests),
    ))


def test_portal_requires_a_signature_and_a_known_event(platform):
    client, _, _ = platform
    body = json.dumps(dict(event="portal.view", journey_id=None, data=dict(email=EMAIL))).encode()
    assert client.post("/portal/students/view", content=body, headers={}).status_code == 401
    portal(client, "students/view", "portal.start", dict(email=EMAIL), 422)
    portal(client, "students/start", "portal.start", dict(email=EMAIL, name="x", institute_ref=INSTITUTE,
           institute_name="X", interests=["Nonsense"]), 422)


def test_student_journey_from_the_portal(platform, monkeypatch):
    monkeypatch.setenv("EXTERNAL_STAGES", "psychometric,jd,interview")
    client, factory, provider = platform
    _, role, definitions, auth, _ = provision(client, factory)
    assert portal(client, "students/view", "portal.view", dict(email=EMAIL)) == {"started": False}

    first = start(client)
    assert first["state"] == "REGISTERED" and first["created"] is True
    again = start(client)
    assert again["journey_id"] == first["journey_id"], "start is idempotent"
    assert again["created"] is False, "a second start is not a new enrolment"
    # The in-app psychometric sitting is replaced by PluginLive's Behaviour assessment.
    refused = client.post("/candidate/journey/assessments", json=dict(kind="PSYCHOMETRIC"), headers=auth)
    assert refused.status_code == 409

    view = portal(client, "students/view", "portal.view", dict(email=EMAIL.lower()))
    assert view["started"] and view["journey"]["state"] == "REGISTERED"
    assert view["settings"]["jd_pass"] == 90 and view["settings"]["audience"]["all_students"] is True
    assert "profile" not in view and view["timeline"][0]["label"] == "Started Job Readiness"

    # Too early for a role.
    portal(client, "students/role", "portal.role", dict(email=EMAIL, role_id=role["id"]), 409)

    journey = UUID(first["journey_id"])
    callback(client, "psychometric", "psychometric.submitted", journey, dict(
        traits={"analysis": 80, "Teamwork": 70}, aptitude={}, interests={}, fit_score=75,
    ))
    drain(factory, provider)
    view = portal(client, "students/view", "portal.view", dict(email=EMAIL))
    assert view["journey"]["state"] == "PSYCHOMETRIC_DONE"
    assert view["psychometric"]["interests"] == {"Investigative": 100.0}
    assert view["psychometric"]["recommendations"]

    # The institute lowers the role-test pass mark; it applies to this student's gate.
    settings = portal(client, "institutions/settings", "portal.settings", dict(
        institute_ref=INSTITUTE, update=dict(audience=dict(all_students=False, departments=["CSE"]),
                                             jd_pass=50, int_pass=60, max_cycles=2, cooloff_days=0)))
    assert settings["jd_pass"] == 50 and settings["max_cycles"] == 2
    assert settings["audience"] == {"all_students": False, "departments": ["CSE"]}

    portal(client, "students/role", "portal.role", dict(email=EMAIL, role_id=role["id"]))
    drain(factory, provider)
    with factory() as db:
        attempt = db.scalar(sa.select(t.stage_attempt.c.id).where(
            t.stage_attempt.c.journey_id == journey, t.stage_attempt.c.stage == "JD"))
        skill = db.scalar(sa.select(t.skill.c.id))
    # One role-based test per attempt (PluginLive runs JD): its score decides the gate.
    callback(client, "jd-assessment", "jd.scored", journey, dict(
        stage_attempt_id=str(attempt), seq=1, score=60,
        jd_def_id=next(d["id"] for d in definitions if d["seq"] == 1), question_set_id=str(uuid4()),
        skill_scores=[dict(skill_id=str(skill), score=60, max_score=100)],
    ))
    drain(factory, provider)
    view = portal(client, "students/view", "portal.view", dict(email=EMAIL))
    assert view["journey"]["state"] == "AI_INTERVIEW", "60 passes the institute's 50 (global is 90)"
    labels = [e["label"] for e in view["timeline"]]
    assert "Role selected" in labels and "Role-based test scored" in labels

    listing = portal(client, "institutions/students", "portal.students", dict(institute_ref=INSTITUTE))
    assert [(i["email"], i["state"]) for i in listing["items"]] == [(EMAIL.lower(), "AI_INTERVIEW")]
    assert portal(client, "institutions/students", "portal.students",
                  dict(institute_ref="unknown"))["items"] == []


def test_settings_for_an_unknown_institute_are_the_defaults(platform):
    client, _, _ = platform
    result = portal(client, "institutions/settings", "portal.settings", dict(institute_ref=INSTITUTE))
    assert (result["jd_pass"], result["int_pass"], result["max_cycles"], result["cooloff_days"]) == (60, 60, 3, 7)
    portal(client, "institutions/settings", "portal.settings", dict(
        institute_ref=INSTITUTE, update=dict(audience=dict(), jd_pass=101, int_pass=60, max_cycles=2,
                                             cooloff_days=0)), 422)


def test_start_reuses_an_enrolled_institution_despite_spacing_and_case(platform):
    client, factory, _ = platform
    provision(client, factory)  # enrols "Example College"
    portal(client, "students/start", "portal.start", dict(
        email=EMAIL, name="Portal Student", institute_ref=INSTITUTE, institute_name=" example college ", interests=[]))
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(t.institution)) == 1


def test_behaviour_report_roles_are_the_suggestions_best_score_first(platform, monkeypatch):
    monkeypatch.setenv("EXTERNAL_STAGES", "psychometric,jd,interview")
    client, factory, provider = platform
    _, role, _, _, _ = provision(client, factory)
    journey = UUID(start(client)["journey_id"])
    with factory() as db:
        existing = db.scalar(sa.select(t.role.c.name).where(t.role.c.id == UUID(role["id"])))

    callback(client, "psychometric", "psychometric.submitted", journey, dict(
        traits={"analysis": 80}, aptitude={}, interests={}, fit_score=75,
        report_roles=[dict(name="HR  Analyst", score=61.5), dict(name=existing.upper(), score=88),
                      dict(name="hr analyst", score=10)]
        + [dict(name=f"Report role {n:02d}", score=50 - n) for n in range(1, 18)],
    ))
    drain(factory, provider)
    view = portal(client, "students/view", "portal.view", dict(email=EMAIL))
    assert view["journey"]["state"] == "PSYCHOMETRIC_DONE"
    recs = view["psychometric"]["recommendations"]
    assert len(recs) == 19, "every report role is kept (duplicate name dropped), not only the top 3"
    assert [(r["role_name"], float(r["fit_pct"])) for r in recs[:3]] == [
        (existing, 88.0), ("HR Analyst", 61.5), ("Report role 01", 49.0)]
    assert recs[0]["role_id"] == role["id"], "an existing catalogue role is reused by name"
    assert all(r["why"] == "Matched in your Behaviour assessment report" for r in recs)

    # A role the report added to the catalogue can be chosen.
    portal(client, "students/role", "portal.role", dict(email=EMAIL, role_id=recs[1]["role_id"]))
    drain(factory, provider)
    view = portal(client, "students/view", "portal.view", dict(email=EMAIL))
    assert view["journey"]["target_role_id"] == recs[1]["role_id"]


def test_malformed_report_roles_are_refused(platform, monkeypatch):
    monkeypatch.setenv("EXTERNAL_STAGES", "psychometric,jd,interview")
    client, factory, provider = platform
    provision(client, factory)
    journey = UUID(start(client)["journey_id"])
    base = dict(traits={"analysis": 80}, aptitude={}, interests={}, fit_score=75)
    for bad in ([dict(name="HR Analyst")], [dict(name=" ", score=50)], [dict(name="X", score=101)], "HR"):
        callback(client, "psychometric", "psychometric.submitted", journey, dict(base, report_roles=bad))
        with pytest.raises(AssertionError, match="Expected"):
            drain(factory, provider)
        view = portal(client, "students/view", "portal.view", dict(email=EMAIL))
        assert view["journey"]["state"] == "REGISTERED", bad


def test_view_lists_open_matched_jobs_best_first(platform):
    from datetime import timedelta

    from db.schema_v5 import job_detail

    client, factory, _ = platform
    provision(client, factory)
    start(client)
    assert portal(client, "students/view", "portal.view", dict(email=EMAIL))["jobs"] == []
    with factory.begin() as db:
        candidate = db.scalar(sa.select(t.candidate.c.id).where(sa.func.lower(t.candidate.c.email) == EMAIL.lower()))
        for kind, score, expired in (("weak", 40, False), ("strong", 80, False), ("closed", 95, True)):
            job = uuid4()
            db.execute(t.job_posting.insert().values(
                id=job, source="licensed", external_id=kind, title="Analyst", company=kind,
                url=f"https://jobs.example.test/{kind}"))
            db.execute(job_detail.insert().values(
                job_id=job, active=True, expires_at=t.now() - timedelta(days=1) if expired else None))
            db.execute(t.job_match.insert().values(id=uuid4(), candidate_id=candidate, job_id=job, score=score))
    jobs = portal(client, "students/view", "portal.view", dict(email=EMAIL))["jobs"]
    assert [j["company"] for j in jobs] == ["strong", "weak"], "expired jobs are hidden"
    assert jobs[0]["url"] == "https://jobs.example.test/strong"
