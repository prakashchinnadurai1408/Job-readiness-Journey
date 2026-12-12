"""Preference ownership, strict replacement validation and transaction conflicts."""
from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.candidate import api, preferences
from db import schema_v1 as t
from test_automation import endpoint, candidate  # noqa: F401
from test_candidate_delivery import bearer

SECRET = "synthetic-preference-test-secret"
PATH = "/candidate/preferences"


@pytest.fixture
def preference_endpoint(endpoint, candidate, monkeypatch):
    _, factory = endpoint
    monkeypatch.setenv("CANDIDATE_TOKEN_SECRET", SECRET)
    monkeypatch.setattr(preferences, "get_session_factory", lambda: factory)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, factory, bearer(SECRET, candidate["candidate"])


def test_defaults_replace_and_clear(preference_endpoint, candidate):
    client, factory, headers = preference_endpoint
    defaults = {"experience_months": None, "preferred_locations": [],
                "employment_types": [], "minimum_salary": None, "currency": None}
    response = client.get(PATH, headers=headers)
    assert response.status_code == 200
    assert response.json() == defaults
    assert response.headers["cache-control"] == "no-store"
    values = {"experience_months": 24, "preferred_locations": ["Chennai", "Remote"],
              "employment_types": ["full_time", "contract"],
              "minimum_salary": "12345.67", "currency": "INR"}
    response = client.put(PATH, json=values, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == values
    assert response.headers["cache-control"] == "no-store"
    assert client.get(PATH, headers=headers).json() == values
    table = preferences._table()
    with factory() as db:
        row = db.execute(sa.select(table)).mappings().one()
        assert row["candidate_id"] == candidate["candidate"]
        assert row["minimum_salary"] == Decimal("12345.67")
    for _ in range(2):
        assert client.put(PATH, json={}, headers=headers).json() == defaults
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 1


@pytest.mark.parametrize("body", [
    {"experience_months": -1}, {"experience_months": 1201},
    {"experience_months": True}, {"experience_months": "12"},
    {"experience_months": 1.5}, {"preferred_locations": ["x"] * 21},
    {"preferred_locations": ["x" * 201]}, {"preferred_locations": [""]},
    {"preferred_locations": ["   "]}, {"preferred_locations": [1]},
    {"preferred_locations": "Remote"}, {"preferred_locations": None},
    {"employment_types": ["permanent"]}, {"employment_types": ["full_time"] * 5},
    {"minimum_salary": "-1", "currency": "INR"},
    {"minimum_salary": "NaN", "currency": "INR"},
    {"minimum_salary": "Infinity", "currency": "INR"},
    {"minimum_salary": True, "currency": "INR"},
    {"minimum_salary": "1"}, {"currency": "INR"},
    {"minimum_salary": "1", "currency": "inr"},
    {"minimum_salary": "1", "currency": "US"},
    {"candidate_id": str(uuid4())}, {"extra": 1}, [], None,
])
def test_validation_has_no_effect(preference_endpoint, body):
    client, factory, headers = preference_endpoint
    response = client.put(PATH, json=body, headers=headers)
    assert response.status_code == 422, response.text
    assert response.headers["cache-control"] == "no-store"
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(preferences._table())) == 0


def test_authentication_and_missing_candidate(preference_endpoint):
    client, factory, headers = preference_endpoint
    for method in (client.get, client.put):
        assert method(PATH).status_code == 401
        assert method(PATH, headers={"Authorization": "Bearer invalid"}).status_code == 401
        missing = method(PATH, headers=bearer(SECRET, uuid4()), **(
            {"json": {}} if method == client.put else {}))
        assert missing.status_code == 404
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(preferences._table())) == 0


def test_owned_identity_cannot_be_overridden(preference_endpoint, candidate):
    client, factory, headers = preference_endpoint
    other = uuid4()
    with factory.begin() as db:
        db.execute(t.candidate.insert().values(
            id=other, batch_id=candidate["batch"], name="Other synthetic candidate"))
    headers["X-Candidate-ID"] = str(other)
    response = client.put(PATH + f"?candidate_id={other}", headers=headers,
                          json={"experience_months": 18})
    assert response.status_code == 200
    assert client.get(PATH, headers=bearer(SECRET, other)).json()["experience_months"] is None
    assert client.get(PATH, headers=headers).json()["experience_months"] == 18
    assert client.get("/candidate/deliveries", headers=headers).status_code == 200


def test_bounded_and_malformed_body(preference_endpoint):
    client, _, headers = preference_endpoint
    for content, status in ((b"{" , 422), (b"[]", 422),
                            (b" " * (preferences.MAX_BODY + 1), 413)):
        response = client.put(PATH, headers=headers, content=content)
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("error", [
    IntegrityError("insert", {}, Exception("unique constraint")),
    OperationalError("update", {}, Exception("database is locked")),
])
def test_conflicts_roll_back(preference_endpoint, monkeypatch, error):
    client, factory, headers = preference_endpoint
    assert client.put(PATH, headers=headers, json={"experience_months": 12}).status_code == 200
    session_class = factory.class_
    original = session_class.execute

    def conflict(self, statement, *args, **kwargs):
        result = original(self, statement, *args, **kwargs)
        if getattr(statement, "is_update", False):
            raise error
        return result

    with monkeypatch.context() as patch:
        patch.setattr(session_class, "execute", conflict)
        response = client.put(PATH, headers=headers, json={"experience_months": 24})
    assert response.status_code == 409
    assert response.headers["cache-control"] == "no-store"
    assert client.get(PATH, headers=headers).json()["experience_months"] == 12
