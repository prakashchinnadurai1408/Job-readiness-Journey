"""Durable event boundary and single-attempt worker contracts on SQLite."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.events import api, worker
from db import schema_v1, schema_v2, schema_v3, schema_v7, schema_v8, schema_v9, schema_v10
from db.schema_v7 import event_inbox

TOKEN = "synthetic-event-test-token"


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    engine = sa.create_engine(
        f"sqlite:///{tmp_path / 'events.db'}", connect_args={"check_same_thread": False}
    )
    for schema in (schema_v1, schema_v2, schema_v3, schema_v7, schema_v8, schema_v9, schema_v10):
        schema.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setenv("EVENT_PUBLISH_TOKEN", TOKEN)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, factory
    engine.dispose()


def envelope(**changes):
    return dict(
        {
            "workflow_id": "WF-14",
            "event": "workflow.failed",
            "journey_id": None,
            "data": {},
        },
        **changes,
    )


def publish(client, payload=None, event_id=None, raw=None, headers=None):
    body = raw if raw is not None else json.dumps(payload or envelope()).encode()
    auth = {"Authorization": f"Bearer {TOKEN}", "x-event-id": event_id or str(uuid4())}
    if headers is not None:
        auth = headers
    return client.post("/events", content=body, headers=auth)


def rows(factory):
    with factory() as db:
        return [dict(row) for row in db.execute(sa.select(event_inbox)).mappings()]


def test_authentication_for_publish_and_sensitive_results(endpoint, monkeypatch):
    client, factory = endpoint
    event_id = str(uuid4())
    for auth in (
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {TOKEN}"},
    ):
        assert publish(client, headers=auth).status_code == 401
        assert client.get(f"/events/{event_id}", headers=auth).status_code == 401
    assert rows(factory) == []
    monkeypatch.delenv("EVENT_PUBLISH_TOKEN")
    assert publish(client).status_code == 503
    assert client.get(f"/events/{event_id}").status_code == 503
    assert rows(factory) == []


@pytest.mark.parametrize(
    "event_id", ["", "not-uuid", str(uuid4()).upper(), uuid4().hex]
)
def test_canonical_event_id(endpoint, event_id):
    client, factory = endpoint
    headers = {"Authorization": f"Bearer {TOKEN}", "x-event-id": event_id}
    assert publish(client, headers=headers).status_code == 422
    assert rows(factory) == []


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"{}",
        b"[]",
        json.dumps(envelope(extra=True)).encode(),
        json.dumps(envelope(data=[])).encode(),
        json.dumps(envelope(event=1)).encode(),
        json.dumps(envelope(journey_id="invalid")).encode(),
        json.dumps(envelope(workflow_id="WF-99")).encode(),
        json.dumps(envelope(workflow_id="WF-01")).encode(),
        json.dumps(
            {"event": "learning.assign", "journey_id": None, "data": {}}
        ).encode(),
        json.dumps(
            {"workflow_id": "WF-14", "event": "workflow.failed", "data": {}}
        ).encode(),
    ],
)
def test_strict_envelope_and_mapping_before_enqueue(endpoint, raw):
    client, factory = endpoint
    assert publish(client, raw=raw).status_code == 422
    assert rows(factory) == []


def test_body_size_and_explicit_learning_workflows(endpoint):
    client, factory = endpoint
    assert publish(client, raw=b" " * (api.MAX_BODY + 1)).status_code == 413
    assert rows(factory) == []
    for workflow in ("WF-05", "WF-08"):
        assert (
            publish(
                client, envelope(workflow_id=workflow, event="learning.assign")
            ).status_code
            == 202
        )
    assert len(rows(factory)) == 2


def test_enqueue_replay_conflict_and_get(endpoint):
    client, factory = endpoint
    event_id = str(uuid4())
    raw = json.dumps(envelope()).encode()
    first = publish(client, event_id=event_id, raw=raw)
    assert first.status_code == 202
    assert first.json()["status"] == "pending"
    assert publish(client, event_id=event_id, raw=raw).json() == first.json()
    assert publish(client, event_id=event_id, raw=raw).status_code == 200
    assert publish(client, event_id=event_id, raw=raw + b" ").status_code == 409
    (stored,) = rows(factory)
    assert stored["payload"] == raw.decode()
    assert stored["payload_hash"] == hashlib.sha256(raw).hexdigest()
    assert (
        client.get(
            f"/events/{event_id}", headers={"Authorization": f"Bearer {TOKEN}"}
        ).json()
        == first.json()
    )
    assert (
        client.get(
            f"/events/{uuid4()}", headers={"Authorization": f"Bearer {TOKEN}"}
        ).status_code
        == 404
    )


def test_processing_once_commits_claim_before_execution(endpoint, monkeypatch):
    client, factory = endpoint
    event_id = str(uuid4())
    publish(client, event_id=event_id)
    calls = []
    provider = object()

    def execute(actual_factory, client_factory, request_id, digest, workflow, payload):
        assert actual_factory is factory
        (stored,) = rows(factory)
        assert stored["status"] == "processing"
        assert stored["claimed_at"] is not None
        assert request_id == event_id
        assert digest == stored["payload_hash"]
        assert workflow == payload.workflow_id == "WF-14"
        assert client_factory() is provider
        calls.append(request_id)
        return 200, {"sensitive": "synthetic-result"}

    monkeypatch.setattr(worker, "execute_integrated", execute)
    monkeypatch.setattr(worker, "get_ai_client", lambda: provider)
    assert worker.run_once(factory)
    assert not worker.run_once(factory)
    assert calls == [event_id]
    (stored,) = rows(factory)
    assert stored["status"] == "succeeded"
    assert stored["finished_at"] is not None
    replay = publish(client, event_id=event_id)
    assert replay.json()["outcome"] == {"sensitive": "synthetic-result"}
    assert rows(factory) == [stored]


def test_real_execution_canonical_effects_once(endpoint):
    client, factory = endpoint
    ids = {key: uuid4() for key in ("institution", "batch", "candidate")}
    with factory.begin() as db:
        db.execute(
            schema_v1.institution.insert().values(
                id=ids["institution"], name="Synthetic"
            )
        )
        db.execute(
            schema_v1.batch.insert().values(
                id=ids["batch"], institution_id=ids["institution"], name="Synthetic"
            )
        )
        db.execute(
            schema_v1.candidate.insert().values(
                id=ids["candidate"], batch_id=ids["batch"], name="Synthetic"
            )
        )
    payload = envelope(
        workflow_id="WF-01",
        event="candidate.registered",
        data={"candidate_id": str(ids["candidate"])},
    )
    event_id = str(uuid4())
    assert publish(client, payload, event_id).status_code == 202
    assert worker.run_once(factory)
    assert not worker.run_once(factory)
    assert publish(client, payload, event_id).status_code == 200
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(schema_v1.journey)) == 1
        assert (
            db.scalar(sa.select(sa.func.count()).select_from(schema_v1.event_log)) == 1
        )
    (stored,) = rows(factory)
    assert stored["status"] == "succeeded"
    assert stored["outcome"]["state"] == "REGISTERED"


@pytest.mark.parametrize("kind", ["returned", "http", "unexpected"])
def test_failure_outcomes_never_retry_and_continue(endpoint, monkeypatch, caplog, kind):
    client, factory = endpoint
    publish(client)
    calls = []

    def execute(*args):
        calls.append(True)
        if kind == "http":
            raise HTTPException(503, "Provider unavailable")
        if kind == "unexpected":
            raise RuntimeError("SECRET-private-payload")
        return 422, {"detail": "Invalid workflow data"}

    monkeypatch.setattr(worker, "execute_integrated", execute)
    assert worker.run_once(factory)
    assert not worker.run_once(factory)
    (stored,) = rows(factory)
    assert stored["status"] == ("reconciliation" if kind == "unexpected" else "failed")
    assert "SECRET" not in caplog.text
    assert "SECRET" not in str(stored["outcome"])
    publish(client)
    assert worker.run_once(factory)
    assert len(calls) == 2


def test_crashed_processing_claim_is_not_reclaimed(endpoint):
    client, factory = endpoint
    publish(client)
    assert worker.claim_pending(factory) is not None
    assert not worker.run_once(factory)
    assert rows(factory)[0]["status"] == "processing"


def test_concurrent_claim_only_one_owner(endpoint):
    client, factory = endpoint
    publish(client)
    barrier = Barrier(2)

    def claim():
        barrier.wait(timeout=10)
        return worker.claim_pending(factory)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: claim(), range(2)))
    assert sum(result is not None for result in results) == 1
    assert rows(factory)[0]["status"] == "processing"


def test_failed_result_persistence_leaves_processing(endpoint, monkeypatch, caplog):
    client, factory = endpoint
    publish(client)
    monkeypatch.setattr(worker, "execute_integrated", lambda *args: (200, {}))

    def broken(*args):
        raise RuntimeError("SECRET-database-error")

    monkeypatch.setattr(worker, "complete", broken)
    assert worker.run_once(factory)
    assert rows(factory)[0]["status"] == "processing"
    assert not worker.run_once(factory)
    assert "SECRET" not in caplog.text


def test_real_workflow_failure_is_persisted_without_canonical_effects(endpoint):
    client, factory = endpoint
    payload = envelope(
        workflow_id="WF-01",
        event="candidate.registered",
        data={"candidate_id": str(uuid4())},
    )
    assert publish(client, payload).status_code == 202
    assert worker.run_once(factory)
    assert not worker.run_once(factory)
    (stored,) = rows(factory)
    assert stored["status"] == "failed"
    assert stored["status_code"] == 404
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(schema_v1.journey)) == 0
        assert (
            db.scalar(sa.select(sa.func.count()).select_from(schema_v1.event_log)) == 0
        )


def test_event_migration_round_trip():
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    revision = import_module("db.migrations.versions.0007_events")
    assert revision.revision == "0007"
    assert revision.down_revision == "0006"
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                revision.upgrade()
                assert "event_inbox" in sa.inspect(connection).get_table_names()
                connection.execute(
                    event_inbox.insert().values(
                        id=str(uuid4()), payload="{}", payload_hash="0" * 64
                    )
                )
                assert connection.scalar(sa.select(event_inbox.c.status)) == "pending"
                revision.downgrade()
                assert "event_inbox" not in sa.inspect(connection).get_table_names()
                revision.upgrade()
                assert (
                    connection.scalar(
                        sa.select(sa.func.count()).select_from(event_inbox)
                    )
                    == 0
                )
    finally:
        engine.dispose()
