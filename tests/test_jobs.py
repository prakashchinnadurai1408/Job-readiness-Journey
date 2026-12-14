"""Canonical job ranking and weekly in-app delivery regression tests."""

# Pytest registers these imported fixtures; function parameters use their names.
# ruff: noqa: F401, F811
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import sqlalchemy as sa
import pytest

from db import schema_v1 as t
from tests.test_automation import (
    endpoint,
    candidate,
    invoke,
)  # noqa: F401 - pytest fixtures


@pytest.fixture
def jobs(endpoint, candidate):
    _, factory = endpoint
    with factory.begin() as db:
        db.execute(
            t.journey.update()
            .where(t.journey.c.id == candidate["journey"])
            .values(state="ROLE_FIT")
        )
        db.execute(
            t.candidate.update()
            .where(t.candidate.c.id == candidate["candidate"])
            .values(location="Chennai")
        )
        for name, weight in (("SQL", 3), ("Python", 1)):
            skill = uuid4()
            db.execute(t.skill.insert().values(id=skill, name=name))
            db.execute(
                t.role_skill.insert().values(
                    role_id=candidate["role"], skill_id=skill, weight=weight
                )
            )

    def add(
        title="Synthetic Analyst",
        company=None,
        location="Chennai",
        skills=None,
        url="https://jobs.example.test/role",
    ):
        key = uuid4()
        with factory.begin() as db:
            db.execute(
                t.job_posting.insert().values(
                    id=key,
                    source="licensed-test",
                    external_id=str(key),
                    title=title,
                    company=company or str(key),
                    location=location,
                    skills=["SQL", "Python"] if skills is None else skills,
                    url=url,
                )
            )
        return str(key)

    return add


def test_weighted_ranking_reasons_and_cross_portal_dedup(endpoint, candidate, jobs):
    client, factory = endpoint
    best = jobs(company="Example Bank")
    duplicate = jobs(company="  EXAMPLE bank  ")
    sql = jobs(skills=["SQL"], location="Mumbai")
    python = jobs(skills=["Python"], location="Mumbai")
    jobs(title="Unrelated position", skills=["Unknown"])
    for url in (
        "javascript:alert(1)",
        "https://[bad",
        "https://host:bad/path",
        "https://user:password@host/path",
    ):
        jobs(url=url)
    result = invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    assert result.status_code == 200, result.text
    matches = result.json()["matches"]
    assert len(matches) == 3
    assert matches[0]["job_id"] == min(best, duplicate)
    assert [m["score"] for m in matches] == [100, 77.5, 52.5]
    assert [m["job_id"] for m in matches[1:]] == [sql, python]
    assert matches[1]["gaps"] == ["python"]
    assert "target role title" in matches[0]["reason"]
    assert result.json()["state"] == "JOB_MATCHING"
    again = invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    assert again.json()["matches"] == matches
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(t.job_match)) == 3


@pytest.mark.parametrize(
    "name, expected",
    [
        (" C ", "c"),
        ("c++", "c++"),
        ("C#", "c#"),
        (" C  plus PLUS ", "c++"),
        ("c SHARP", "c#"),
        (".NET", ".net"),
        ("Node.js", "node.js"),
    ],
)
def test_skill_normalization_preserves_punctuation(name, expected):
    from backend.automation.jobs import normalized_skill

    assert normalized_skill(name) == expected


def test_distinct_c_skills_keep_weights_rankings_and_gaps(endpoint, candidate, jobs):
    client, factory = endpoint
    with factory.begin() as db:
        db.execute(
            t.role_skill.delete().where(t.role_skill.c.role_id == candidate["role"])
        )
        for name, weight in (("C", 1), ("C++", 3), ("C#", 6)):
            skill = uuid4()
            db.execute(t.skill.insert().values(id=skill, name=name))
            db.execute(
                t.role_skill.insert().values(
                    role_id=candidate["role"], skill_id=skill, weight=weight
                )
            )
    c = jobs(skills=[" c "])
    cpp = jobs(skills=["C plus plus"])
    csharp = jobs(skills=["c SHARP"])
    unrelated = jobs(title="Unrelated position", skills=["C--"])

    response = invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    assert response.status_code == 200, response.text
    matches = response.json()["matches"]
    assert [m["job_id"] for m in matches] == [csharp, cpp, c]
    assert [m["score"] for m in matches] == [80, 65, 55]
    assert [m["gaps"] for m in matches] == [["c", "c++"], ["c", "c#"], ["c#", "c++"]]
    assert all(m["reason"].startswith("1 of 3 role skills") for m in matches)
    with factory() as db:
        stored = db.execute(sa.select(t.job_match)).mappings().all()
        assert {str(row["job_id"]) for row in stored} == {c, cpp, csharp}
        assert unrelated not in {str(row["job_id"]) for row in stored}


def test_technical_titles_stay_distinct_in_matching_and_delivery(
    endpoint, candidate, jobs
):
    client, factory = endpoint
    cpp = jobs(title="C++ Developer", company="Example Bank")
    cpp_duplicate = jobs(title="  c++   DEVELOPER  ", company="EXAMPLE bank")
    csharp = jobs(title="C# Developer", company="Example Bank")
    csharp_duplicate = jobs(title=" c#\tdeveloper ", company="Example Bank")
    expected = {min(cpp, cpp_duplicate), min(csharp, csharp_duplicate)}

    response = invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    assert response.status_code == 200, response.text
    assert {m["job_id"] for m in response.json()["matches"]} == expected
    assert len(response.json()["matches"]) == 2

    response = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert response.status_code == 200, response.text
    assert len(response.json()["delivery_ids"]) == 2
    with factory() as db:
        delivered = (
            db.execute(
                sa.select(t.job_match.c.job_id).join(
                    t.job_delivery, t.job_delivery.c.match_id == t.job_match.c.id
                )
            )
            .scalars()
            .all()
        )
        assert {str(job_id) for job_id in delivered} == expected
    again = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert again.status_code == 200, again.text
    assert again.json()["delivery_ids"] == []


def test_weekly_cap_replay_and_next_week_delivery(
    endpoint, candidate, jobs, monkeypatch
):
    client, factory = endpoint
    clock = [datetime(2026, 12, 7, 8, tzinfo=timezone.utc)]
    monkeypatch.setattr(t, "now", lambda: clock[0])
    for _ in range(12):
        jobs()
    invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    request_id = str(uuid4())
    first = invoke(
        client,
        "WF-12",
        "dispatch.requested",
        candidate["journey"],
        {},
        request_id=request_id,
    )
    assert first.status_code == 200, first.text
    assert len(first.json()["delivery_ids"]) == 10
    replay = invoke(
        client,
        "WF-12",
        "dispatch.requested",
        candidate["journey"],
        {},
        request_id=request_id,
    )
    assert replay.json() == first.json()
    fresh = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert fresh.json()["delivery_ids"] == []
    clock[0] += timedelta(days=7)
    next_week = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert len(next_week.json()["delivery_ids"]) == 10
    with factory() as db:
        rows = db.execute(sa.select(t.job_delivery)).mappings().all()
        assert len(rows) == 20
        assert all(row["channel"] == "in_app" for row in rows)
        assert all(row["opened_at"] is None for row in rows)


def test_dispatch_rechecks_catalogue_and_state(endpoint, candidate, jobs):
    client, factory = endpoint
    key = jobs()
    response = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert response.status_code == 409
    invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    with factory.begin() as db:
        db.execute(
            t.job_posting.update()
            .where(t.job_posting.c.id == UUID(key))
            .values(title="Unrelated", skills=[])
        )
    response = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert response.status_code == 200
    assert response.json()["delivery_ids"] == []
    with factory.begin() as db:
        db.execute(
            t.journey.update()
            .where(t.journey.c.id == candidate["journey"])
            .values(state="REGISTERED")
        )
    assert (
        invoke(client, "WF-11", "jobs.requested", candidate["journey"], {}).status_code
        == 409
    )


def test_external_ranking_preserves_selection_and_rejects_ineligible_ids(
    endpoint, candidate, jobs
):
    client, factory = endpoint
    ids = sorted(jobs(company=f"Employer {i}") for i in range(15))
    invoke(client, "WF-11", "jobs.requested", candidate["journey"], {})
    selected = ids[-1]
    response = invoke(
        client,
        "WF-11",
        "jobs.ranked",
        candidate["journey"],
        {
            "ranked_jobs": [
                {
                    "job_id": selected,
                    "score": 99,
                    "reason": "Approved semantic relevance",
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    delivered = invoke(client, "WF-12", "dispatch.requested", candidate["journey"], {})
    assert delivered.status_code == 200 and len(delivered.json()["delivery_ids"]) == 1
    with factory() as db:
        actual = db.scalar(
            sa.select(t.job_match.c.job_id)
            .join(t.job_delivery)
            .where(t.job_delivery.c.id == UUID(delivered.json()["delivery_ids"][0]))
        )
    assert str(actual) == selected
    response = invoke(
        client,
        "WF-11",
        "jobs.ranked",
        candidate["journey"],
        {
            "ranked_jobs": [
                {"job_id": str(uuid4()), "score": 99, "reason": "Unapproved"}
            ]
        },
    )
    assert response.status_code == 422
