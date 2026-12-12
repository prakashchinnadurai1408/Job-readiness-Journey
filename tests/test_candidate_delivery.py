"""Candidate authentication, ownership and monotonic canonical engagement."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.candidate import api
from db import schema_v1 as t


def encoded(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def bearer(secret, candidate, *, claims=None, raw=None, version="v1"):
    now = int(time.time())
    claims = claims if claims is not None else {
        "aud": api.AUDIENCE, "candidate_id": str(candidate), "iat": now, "exp": now + 300}
    payload = encoded(raw if raw is not None else json.dumps(claims).encode())
    message = f"{version}.{payload}"
    signature = encoded(hmac.new(secret.encode(), message.encode(), hashlib.sha256).digest())
    return {"Authorization": f"Bearer {message}.{signature}"}


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    secret = secrets.token_hex(32)
    monkeypatch.setenv("CANDIDATE_TOKEN_SECRET", secret)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'candidate.db'}",
                              connect_args={"check_same_thread": False})

    @sa.event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    t.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    owners = [uuid4(), uuid4()]
    deliveries = [uuid4(), uuid4(), uuid4()]
    with factory.begin() as db:
        institution, batch = uuid4(), uuid4()
        db.execute(t.institution.insert().values(id=institution, name="Synthetic College"))
        db.execute(t.batch.insert().values(id=batch, institution_id=institution, name="Test"))
        for owner in owners:
            db.execute(t.candidate.insert().values(id=owner, batch_id=batch, name="Synthetic"))
        for index, delivery in enumerate(deliveries):
            job, match = uuid4(), uuid4()
            db.execute(t.job_posting.insert().values(
                id=job, source="test", external_id=str(job), title="Analyst",
                company="Synthetic", url="https://example.test/job", skills=["SQL"]))
            db.execute(t.job_match.insert().values(
                id=match, candidate_id=owners[index // 2], job_id=job,
                score=90, reason="Skill match", gaps=[]))
            db.execute(t.job_delivery.insert().values(
                id=delivery, match_id=match, channel="in_app",
                created_at=datetime(2026, 1, index + 1, tzinfo=timezone.utc)))
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, factory, secret, owners, deliveries
    engine.dispose()


def snapshot(factory):
    with factory() as db:
        return db.execute(sa.select(t.job_delivery).order_by(t.job_delivery.c.id)).all()


def test_retrieval_ownership_and_pagination(endpoint):
    client, factory, secret, owners, deliveries = endpoint
    headers = bearer(secret, owners[0])
    before = snapshot(factory)
    response = client.get("/candidate/deliveries", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert [item["id"] for item in response.json()["items"]] == [
        str(deliveries[1]), str(deliveries[0])]
    item = response.json()["items"][0]
    assert item["title"] == "Analyst" and item["score"] == 90
    assert "candidate_id" not in item
    page = client.get("/candidate/deliveries?limit=1&offset=1", headers=headers)
    assert [row["id"] for row in page.json()["items"]] == [str(deliveries[0])]
    assert client.get("/candidate/deliveries?offset=2", headers=headers).json()["items"] == []
    for query in ("limit=0", "limit=101", "offset=-1", "offset=10001", "limit=x"):
        assert client.get(f"/candidate/deliveries?{query}", headers=headers).status_code == 422
    for delivery in (deliveries[2], uuid4()):
        assert client.get(f"/candidate/deliveries/{delivery}", headers=headers).status_code == 404
    assert client.get(f"/candidate/deliveries/{deliveries[0]}", headers=headers).status_code == 200
    assert snapshot(factory) == before


def test_identity_cannot_be_overridden(endpoint):
    client, factory, secret, owners, deliveries = endpoint
    headers = bearer(secret, owners[0])
    headers["X-Candidate-ID"] = str(owners[1])
    before = snapshot(factory)
    for event in ("opened", "clicked", "applied"):
        response = client.post(
            f"/candidate/deliveries/{deliveries[2]}/{event}?candidate_id={owners[1]}",
            headers=headers, json={"candidate_id": str(owners[1]), "applied": True})
        assert response.status_code == 404
    response = client.get(f"/candidate/deliveries?candidate_id={owners[1]}", headers=headers)
    assert len(response.json()["items"]) == 2
    assert snapshot(factory) == before


def test_engagement_preserves_first_timestamps(endpoint, monkeypatch):
    client, factory, secret, owners, deliveries = endpoint
    headers = bearer(secret, owners[0])
    path = f"/candidate/deliveries/{deliveries[0]}"
    first = datetime(2026, 2, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(t, "now", lambda: first)
    opened = client.post(path + "/opened", headers=headers)
    assert opened.status_code == 200
    assert opened.json()["opened_at"] is not None
    assert opened.json()["clicked_at"] is None
    assert opened.json()["applied"] is False
    clicked = client.post(path + "/clicked", headers=headers)
    assert clicked.status_code == 200
    assert clicked.json()["clicked_at"] is not None
    applied = client.post(path + "/applied", headers=headers)
    assert applied.status_code == 200
    expected = applied.json()
    assert expected["applied"] is True
    monkeypatch.setattr(t, "now", lambda: datetime(2026, 3, 1, tzinfo=timezone.utc))
    for event in ("opened", "clicked", "applied"):
        replay = client.post(path + "/" + event, headers=headers,
                             json={"applied": False, "opened_at": None, "clicked_at": None})
        assert replay.status_code == 200
        assert replay.json() == expected
    before = snapshot(factory)
    assert client.post(path + "/reset", headers=headers).status_code == 422
    assert client.post(f"/candidate/deliveries/{uuid4()}/opened",
                       headers=headers).status_code == 404
    assert snapshot(factory) == before


def test_tracking_events_are_independent(endpoint):
    client, _, secret, owners, deliveries = endpoint
    path = f"/candidate/deliveries/{deliveries[0]}"
    headers = bearer(secret, owners[0])
    response = client.post(path + "/applied", headers=headers)
    assert response.status_code == 200
    assert response.json()["applied"] is True
    assert response.json()["opened_at"] is None
    assert response.json()["clicked_at"] is None
    response = client.post(path + "/clicked", headers=headers)
    assert response.json()["opened_at"] is None
    assert response.json()["clicked_at"] is not None


def test_invalid_authentication_has_no_database_access(endpoint, monkeypatch):
    client, factory, secret, owners, deliveries = endpoint
    now = int(time.time())
    valid = {"aud": api.AUDIENCE, "candidate_id": str(owners[0]),
             "iat": now, "exp": now + 300}
    headers = [{}, {"Authorization": "Basic nope"},
               {"Authorization": "Bearer " + "x" * 2049},
               bearer("different-key", owners[0]),
               bearer(secret, owners[0], version="v2"),
               bearer(secret, owners[0], raw=b"[]"),
               bearer(secret, owners[0], raw=b"\xff"),
               bearer(secret, owners[0], raw=b'{"aud":1,"aud":2}')]
    for changes in ({"aud": "automation"}, {"exp": now}, {"iat": now + 10},
                    {"exp": now + 901}, {"exp": True}, {"iat": str(now)},
                    {"candidate_id": "not-a-uuid"}, {"candidate_id": None},
                    {"candidate_id": 123}, {"extra": "claim"}):
        headers.append(bearer(secret, owners[0], claims={**valid, **changes}))
    missing_exp = dict(valid)
    del missing_exp["exp"]
    headers.append(bearer(secret, owners[0], claims=missing_exp))
    token = bearer(secret, owners[0])["Authorization"]
    headers.extend([{"Authorization": token + "="},
                    {"Authorization": token.rsplit(".", 1)[0] + ".!"}])
    before = snapshot(factory)

    def forbidden():
        pytest.fail("Authentication failure must not access the database")

    monkeypatch.setattr(api, "get_session_factory", forbidden)
    for header in headers:
        for method, path in (("GET", "/candidate/deliveries"),
                             ("GET", f"/candidate/deliveries/{deliveries[0]}"),
                             ("POST", f"/candidate/deliveries/{deliveries[0]}/applied")):
            response = client.request(method, path, headers=header)
            assert response.status_code == 401, response.text
            assert response.headers["www-authenticate"] == "Bearer"
            assert response.headers["cache-control"] == "no-store"
    assert snapshot(factory) == before


@pytest.mark.parametrize("secret_value", [None, "", "   "])
def test_missing_configuration_fails_closed(endpoint, monkeypatch, secret_value):
    client, _, secret, owners, _ = endpoint
    if secret_value is None:
        monkeypatch.delenv("CANDIDATE_TOKEN_SECRET")
    else:
        monkeypatch.setenv("CANDIDATE_TOKEN_SECRET", secret_value)
    monkeypatch.setenv("WEBHOOK_SECRET", secret)
    monkeypatch.setenv("SECRET_KEY", secret)

    def forbidden():
        pytest.fail("Missing configuration must not access the database")

    monkeypatch.setattr(api, "get_session_factory", forbidden)
    response = client.get("/candidate/deliveries", headers=bearer(secret, owners[0]))
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
