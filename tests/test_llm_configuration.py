"""Offline configuration contract, security and provider-fallback regression tests."""
import copy
import importlib
import json

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.ai import admin, api
from backend.ai.client import ClaudeClient, Completion, GeminiClient, MockClient, ProviderError
from backend.ai.configuration import (
    ClientChain, LLMConfig, configured_client, load_config, save_config,
)
from backend.ai.service import AIExecutionError, AIService
from db.schema_v1 import ai_run
from db.schema_v6 import llm_config

CONFIG = {"enabled": True, "primary": {
    "provider": "gemini", "model": "gemini-2.5-flash", "credential_ref": "GEMINI_API_KEY"},
    "fallback": {"provider": "claude", "model": "claude-sonnet-4-5",
                 "credential_ref": "ANTHROPIC_API_KEY"}}
DATA = {"readiness": 60, "skill_gaps": {"SQL": 30}, "context": "Learning"}
OUTPUT = {"summary": "Practice SQL.", "actions": ["Read", "Practice", "Review"], "eta_days": 7}
PATH = "/admin/journey/llm-config"
AUTH = {"Authorization": "Bearer test-admin"}


@pytest.fixture
def setup(monkeypatch, tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'config.db'}",
                              connect_args={"check_same_thread": False})
    llm_config.create(engine)
    ai_run.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(admin, "get_session_factory", lambda: factory)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    monkeypatch.setenv("ADMIN_API_TOKEN", "test-admin")
    app = FastAPI()
    app.include_router(admin.router)
    with TestClient(app) as client:
        yield client, factory
    engine.dispose()


def test_config_default_roundtrip_and_singleton(setup):
    client, factory = setup
    default = client.get(PATH, headers=AUTH)
    assert default.status_code == 200
    assert default.json()["enabled"] is False
    assert default.headers["cache-control"] == "no-store"
    for fallback in (CONFIG["fallback"], None, CONFIG["primary"]):
        payload = {**CONFIG, "fallback": fallback}
        response = client.put(PATH, headers=AUTH, json=payload)
        assert response.status_code == 200
        assert response.json() == client.get(PATH, headers=AUTH).json() == payload
    with factory() as db:
        row = db.execute(sa.select(llm_config)).one()
        assert row.id == 1 and row.created_at and row.updated_at
        assert db.scalar(sa.select(sa.func.count()).select_from(llm_config)) == 1


@pytest.mark.parametrize("method", ["get", "put"])
def test_admin_auth_fails_closed(setup, monkeypatch, method):
    client, _ = setup
    request = getattr(client, method)
    kwargs = {"json": CONFIG} if method == "put" else {}
    for token in (None, "Bearer wrong", "Basic test-admin", "Bearer test-admin extra"):
        headers = {"Authorization": token} if token else {}
        assert request(PATH, headers=headers, **kwargs).status_code == 401
    monkeypatch.setenv("ADMIN_API_TOKEN", "")
    assert request(PATH, headers=AUTH, **kwargs).status_code == 503


@pytest.mark.parametrize("change", [
    {"primary": CONFIG["fallback"]},
    {"primary": {**CONFIG["primary"], "credential_ref": "DATABASE_URL"}},
    {"primary": {**CONFIG["primary"], "credential_ref": "ANTHROPIC_API_KEY"}},
    {"primary": {**CONFIG["primary"], "model": "https://evil.invalid/model"}},
    {"fallback": {**CONFIG["fallback"], "credential_ref": "GEMINI_API_KEY"}},
    {"fallback": {"provider": "claude"}},
    {"enabled": "true"},
    {"api_key": "private-secret-value"},
])
def test_invalid_config_is_rejected_without_echo(setup, change):
    client, factory = setup
    payload = {**copy.deepcopy(CONFIG), **change}
    response = client.put(PATH, headers=AUTH, json=payload)
    assert response.status_code == 422
    assert "private-secret-value" not in response.text
    with factory() as db:
        assert load_config(db).enabled is False


def test_credentials_resolved_only_server_side(setup, monkeypatch):
    client, factory = setup
    monkeypatch.setenv("GEMINI_API_KEY", "private-gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private-claude")
    assert client.put(PATH, headers=AUTH, json=CONFIG).status_code == 200
    chain = api.get_ai_client()
    assert isinstance(chain, ClientChain)
    assert isinstance(chain.primary, GeminiClient)
    assert isinstance(chain.fallback, ClaudeClient)
    assert chain.primary.api_key == "private-gemini"
    assert chain.fallback.api_key == "private-claude"
    assert "private-" not in client.get(PATH, headers=AUTH).text
    with factory() as db:
        assert "private-" not in str(db.execute(sa.select(llm_config)).all())
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(HTTPException) as error:
        api.get_ai_client()
    assert error.value.status_code == 503


@pytest.mark.parametrize("primary_responses,fallback_responses,expected_attempts", [
    ([], [OUTPUT], 2),
    (["invalid", "invalid"], ["invalid", OUTPUT], 4),
    ([OUTPUT], [], 1),
])
def test_fallback_audits_every_attempt(setup, primary_responses, fallback_responses,
                                      expected_attempts):
    _, factory = setup
    primary, fallback = MockClient(primary_responses), MockClient(fallback_responses)
    primary.model, fallback.model = "gemini-test", "claude-test"
    with factory() as db:
        result = AIService(db, ClientChain(primary, fallback)).execute("P5", DATA)
        rows = db.execute(sa.select(ai_run)).all()
        assert len(rows) == len(result["run_ids"]) == expected_attempts
        assert {str(row.id) for row in rows} == set(result["run_ids"])
        assert result["run_id"] == result["run_ids"][-1]
        assert result["output"] == OUTPUT
        assert len({row.input_hash for row in rows}) == 1
        if expected_attempts > 1:
            assert any(row.output.get("route") == "fallback" for row in rows)
            assert {row.model for row in rows} == {"gemini-test", "claude-test"}


@pytest.mark.parametrize("responses,expected_attempts", [([], 2), (["private raw"] * 2, 4)])
def test_fallback_exhaustion_is_bounded_and_safe(setup, responses, expected_attempts):
    _, factory = setup
    with factory() as db:
        chain = ClientChain(MockClient(responses), MockClient(responses))
        with pytest.raises(AIExecutionError) as error:
            AIService(db, chain).execute("P5", DATA)
        rows = db.execute(sa.select(ai_run)).all()
        assert len(rows) == len(error.value.run_ids) == expected_attempts
        assert {str(row.id) for row in rows} == set(error.value.run_ids)
        assert rows[-1].output["route"] == "WF-14"
        assert "private raw" not in json.dumps([row.output for row in rows])


def test_disabled_config_and_legacy_mode_cannot_enable_ai(setup, monkeypatch):
    _, factory = setup
    monkeypatch.setenv("AI_MODE", "claude")
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    with pytest.raises(HTTPException) as error:
        api.get_ai_client()
    assert error.value.status_code == 503
    with factory() as db:
        save_config(db, LLMConfig.model_validate({**CONFIG, "fallback": None}))
    assert isinstance(api.get_ai_client(), GeminiClient)


def test_config_storage_failure_is_sanitized(setup):
    client, factory = setup
    with factory() as db:
        llm_config.drop(db.get_bind())
    for response in (client.get(PATH, headers=AUTH),
                     client.put(PATH, headers=AUTH, json=CONFIG)):
        assert response.status_code == 503
        assert response.json() == {"detail": "LLM configuration unavailable"}
    with pytest.raises(HTTPException) as error:
        api.get_ai_client()
    assert error.value.status_code == 503


@pytest.mark.parametrize("change", [
    {"id": 2}, {"primary_provider": "claude"},
    {"primary_credential_ref": "DATABASE_URL"}, {"primary_model": ""},
    {"fallback_provider": "claude"},
    {"fallback_provider": "claude", "fallback_model": "claude-test",
     "fallback_credential_ref": "GEMINI_API_KEY"},
])
def test_database_constraints(setup, change):
    _, factory = setup
    values = {"id": 1, "enabled": True, "primary_provider": "gemini",
              "primary_model": "gemini-test", "primary_credential_ref": "GEMINI_API_KEY"}
    with factory() as db, pytest.raises(sa.exc.IntegrityError):
        db.execute(llm_config.insert().values(**{**values, **change}))
        db.commit()


def test_migration_upgrade_and_downgrade():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = importlib.import_module("db.migrations.versions.0006_llm_config")
    parent = importlib.import_module("db.migrations.versions.0005_jobs")
    assert migration.down_revision == parent.revision == "0005"
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            assert "journey_llm_config" in sa.inspect(connection).get_table_names()
            migration.downgrade()
            assert "journey_llm_config" not in sa.inspect(connection).get_table_names()
    engine.dispose()


@pytest.mark.parametrize("primary_invalid", [False, True])
def test_failed_model_metadata_is_not_persisted(setup, primary_invalid):
    _, factory = setup

    class UntrustedClient:
        model = "gemini-test"

        def complete(self, *args, **kwargs):
            if primary_invalid:
                return Completion("private raw output", "private-model-secret", 10, 20)
            raise ProviderError("private transport details")

    with factory() as db:
        result = AIService(db, ClientChain(UntrustedClient(), MockClient([OUTPUT]))).execute(
            "P5", DATA)
        rows = db.execute(sa.select(ai_run)).all()
        assert len(rows) == len(result["run_ids"]) == (3 if primary_invalid else 2)
        assert all(row.model == "gemini-test" for row in rows[:-1])
        assert "private" not in str(rows)
        assert rows[-2].output["route"] == "fallback"
        assert rows[0].input_tokens == (10 if primary_invalid else 0)


@pytest.mark.parametrize("field,value", [
    ("model", "private provider payload\nsecret"), ("model", "x" * 129),
    ("input_tokens", 2**31), ("output_tokens", 2**31),
])
def test_claude_malformed_metadata_is_sanitized(field, value):
    import httpx
    from backend.ai.registry import get_prompt

    body = {"model": "claude-test", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(OUTPUT)}],
            "usage": {"input_tokens": 10, "output_tokens": 20}}
    if field == "model":
        body[field] = value
    else:
        body["usage"][field] = value
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    client = ClaudeClient("test-only", "claude-test", transport)
    with pytest.raises(ProviderError, match="^AI provider request failed$"):
        client.complete(get_prompt("P5"), DATA)
