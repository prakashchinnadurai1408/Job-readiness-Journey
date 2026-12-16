"""Governance acceptance against the mounted app and real migration chain."""

# ruff: noqa: F401,F811
import io
import json
from datetime import timedelta
from uuid import UUID, uuid4
import httpx
import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from openpyxl import load_workbook
from tests.test_journey_delivery import (
    platform,
    provision,
    request,
    assessment,
    drain,
    ADMIN,
)
from db import schema_v1 as t
from db.schema_v9 import outbox, media, vault, policy, review, override
from backend.governance import delivery, semantic


def encrypted(monkeypatch):
    monkeypatch.setenv(
        "DATA_ENCRYPTION_KEYS", json.dumps({"test": Fernet.generate_key().decode()})
    )
    monkeypatch.setenv("DATA_ENCRYPTION_PRIMARY", "test")
    monkeypatch.setenv("PII_LOOKUP_SECRET", "p" * 40)


def ready_interviews(client, factory, provider, auth, role, definitions):
    assessment(client, auth, dict(kind="PSYCHOMETRIC"))
    drain(factory, provider)
    request(client, "/candidate/journey/role", dict(role_id=role["id"]), headers=auth)
    drain(factory, provider)
    for definition in definitions:
        assessment(client, auth, dict(kind="JD", definition_id=definition["id"]))
        drain(factory, provider)
    return client.get("/candidate/journey/interviews", headers=auth).json()


def test_consent_delivery_reconciliation_and_reports(platform):
    client, factory, _ = platform
    candidate, _, _, auth, _ = provision(client, factory)
    key = UUID(candidate["id"])
    with factory.begin() as db:
        delivery.queue_candidate(db, key, None, "Hello", "before-consent")
        assert db.scalar(sa.select(sa.func.count()).select_from(outbox)) == 0
    request(
        client,
        "/candidate/communication-preferences",
        dict(email=True, whatsapp=False, policy_version="v1"),
        "PUT",
        auth,
    )
    with factory.begin() as db:
        delivery.queue_candidate(db, key, None, "Hello", "welcome")
        delivery.queue_candidate(db, key, None, "Hello", "welcome")
    calls = []

    def uncertain(row, to, attachment=None):
        calls.append(to)
        raise TimeoutError()

    assert delivery.run_once(factory, uncertain)
    assert not delivery.run_once(factory, uncertain)
    with factory() as db:
        row = db.execute(sa.select(outbox)).mappings().one()
        assert row["status"] == "reconciliation" and len(calls) == 1
    request(
        client,
        f"/governance/deliveries/{row['id']}/resolve",
        dict(
            status="sent",
            reason="Provider receipt verified",
            provider_reference="receipt-123",
        ),
    )
    result = client.get("/governance/analytics", headers=ADMIN)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["summary"]["candidates"] == 1
    assert data["candidates"][0]["candidate_name"] == candidate["name"]
    assert data["candidates"][0]["batch_id"] == candidate["batch_id"]
    assert "candidate@example.test" not in result.text
    assert client.get("/governance/analytics", headers=auth).status_code == 403
    pdf = client.get("/governance/exports/pdf", headers=ADMIN)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    workbook = client.get("/governance/exports/xlsx", headers=ADMIN)
    assert workbook.status_code == 200, workbook.text
    wb = load_workbook(io.BytesIO(workbook.content))
    assert wb["Summary"]["A2"].value == 1
    assert "Candidates" in wb.sheetnames
    request(
        client,
        "/candidate/communication-preferences",
        dict(email=False, whatsapp=False, policy_version="v1"),
        "PUT",
        auth,
    )
    with factory.begin() as db:
        delivery.queue_candidate(db, key, None, "No send", "after-withdrawal")
        assert db.scalar(sa.select(sa.func.count()).select_from(outbox)) == 1


def test_encrypted_identity_and_privacy_request(platform, monkeypatch):
    encrypted(monkeypatch)
    client, factory, _ = platform
    candidate, _, _, auth, _ = provision(client, factory)
    key = UUID(candidate["id"])
    with factory() as db:
        row = (
            db.execute(sa.select(t.candidate).where(t.candidate.c.id == key))
            .mappings()
            .one()
        )
        assert row["name"] == "Private candidate" and row["email"].endswith(
            "@private.invalid"
        )
        cipher = db.scalar(
            sa.select(vault.c.ciphertext).where(vault.c.candidate_id == key)
        )
        assert (
            cipher.startswith("enc1:test:") and "candidate@example.test" not in cipher
        )
    request(
        client,
        "/candidate/fairness-profile",
        dict(gender="female", region="South", college_tier="tier_2", consent=True),
        "PUT",
        auth,
    )
    audit = client.get("/governance/bias-audit", headers=ADMIN).json()
    assert audit["groups"] == []
    response = client.delete("/candidate/fairness-profile", headers=auth)
    assert response.status_code == 200, response.text
    with factory() as db:
        from backend.governance.crypto import open_text

        private = json.loads(
            open_text(
                db.scalar(
                    sa.select(vault.c.ciphertext).where(vault.c.candidate_id == key)
                )
            )
        )
        assert "demographics" not in private
    erase = request(
        client,
        "/candidate/privacy-requests",
        dict(reason="Please remove my private information"),
        headers=auth,
    )
    request(client, f"/governance/privacy-requests/{erase['id']}/execute", None)
    assert client.get("/candidate/journey", headers=auth).status_code == 401
    with factory() as db:
        assert (
            db.scalar(
                sa.select(vault.c.candidate_id).where(vault.c.candidate_id == key)
            )
            is None
        )
        assert (
            db.scalar(sa.select(t.candidate.c.name).where(t.candidate.c.id == key))
            == "Erased candidate"
        )


def test_review_hold_and_original_score_preserved(platform, monkeypatch):
    encrypted(monkeypatch)
    client, factory, provider = platform
    _, role, definitions, auth, _ = provision(client, factory)
    scripts = ready_interviews(client, factory, provider, auth, role, definitions)
    for script in scripts:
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
    feedback = client.get("/candidate/journey/feedback", headers=auth).json()
    disputed = request(
        client,
        "/candidate/score-reviews",
        dict(
            interview_id=feedback[0]["id"],
            reason="The communication evidence is incomplete",
        ),
        headers=auth,
    )
    assert client.get("/candidate/journey", headers=auth).json()["review_pending"]
    assert (
        client.get(
            "/candidate/journey/report.pdf?certificate=true", headers=auth
        ).status_code
        == 409
    )
    result = request(
        client,
        f"/governance/reviews/{disputed['id']}/resolve",
        dict(
            decision="approved",
            reason="Rubric evidence reviewed by mentor",
            dimensions={
                k: 50
                for k in (
                    "knowledge",
                    "problem_solving",
                    "communication",
                    "STAR",
                    "presence",
                )
            },
        ),
    )
    assert result["status"] == "approved"
    with factory() as db:
        assert (
            db.scalar(
                sa.select(t.interview_attempt.c.overall_score).where(
                    t.interview_attempt.c.id == UUID(feedback[0]["id"])
                )
            )
            == 90
        )
        assert db.scalar(sa.select(override.c.score)) == 50
    assert (
        client.get("/candidate/journey", headers=auth).json()["journey"]["state"]
        == "LEARNING_B"
    )
    drain(factory, provider)
    plan = client.get("/candidate/journey", headers=auth).json()["learning"]
    assert plan and plan["items"]


def test_recording_encryption_owner_transcription_and_expiry(
    platform, monkeypatch, tmp_path
):
    encrypted(monkeypatch)
    monkeypatch.setenv("MEDIA_ROOT", str(tmp_path / "media"))
    client, factory, provider = platform
    _, role, definitions, auth, _ = provision(client, factory)
    script = ready_interviews(client, factory, provider, auth, role, definitions)[0]
    body = dict(
        stage_attempt_id=script["stage_attempt_id"],
        seq=script["seq"],
        mime="audio/webm",
        consent=True,
        policy_version="v1",
    )
    recording = request(client, "/candidate/media", body, headers=auth)
    data = b"\x1aE\xdf\xa3" + b"synthetic recording payload"
    key = recording["id"]
    assert (
        client.put(
            f"/candidate/media/{key}/chunks/1", content=data, headers=auth
        ).status_code
        == 409
    )
    assert (
        client.put(
            f"/candidate/media/{key}/chunks/0", content=data, headers=auth
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/candidate/media/{key}/chunks/0", content=b"different", headers=auth
        ).status_code
        == 409
    )
    request(client, f"/candidate/media/{key}/complete", None, headers=auth)
    from backend.governance import media as recorder

    assert data not in recorder.path(key, 0).read_bytes()
    playback = client.get(f"/candidate/media/{key}/content", headers=auth)
    assert playback.content == data
    assert (
        client.get(
            f"/candidate/media/{key}/content", headers={**auth, "Range": "bytes=4-8"}
        ).content
        == data[4:9]
    )
    monkeypatch.setenv(
        "TRANSCRIPTION_GATEWAY_URL", "https://stt.example.test/transcribe"
    )
    monkeypatch.setenv("TRANSCRIPTION_GATEWAY_TOKEN", "synthetic")
    request(client, f"/candidate/media/{key}/transcribe", None, headers=auth)
    transport = httpx.MockTransport(
        lambda r: httpx.Response(
            200, json={"transcript": "Reviewed synthetic response"}
        )
    )
    with httpx.Client(transport=transport) as gateway:
        assert recorder.process_once(factory, gateway)
        assert not recorder.process_once(factory, gateway)
    assert (
        client.get("/candidate/media", headers=auth).json()[0]["transcript"]
        == "Reviewed synthetic response"
    )
    with factory.begin() as db:
        db.execute(
            media.update()
            .where(media.c.id == UUID(key))
            .values(expires_at=t.now() - timedelta(days=1))
        )
    assert (
        client.get(f"/candidate/media/{key}/content", headers=auth).status_code == 410
    )
    assert recorder.expire(factory) == 1 and not recorder.path(key, 0).exists()


def test_semantic_gateway_validation_and_cosine(platform, monkeypatch):
    client, factory, _ = platform
    monkeypatch.setenv("EMBEDDING_GATEWAY_TOKEN", "synthetic")
    request(
        client,
        "/governance/embedding-policy",
        dict(
            enabled=True,
            endpoint="https://embedding.example.test/vectors",
            model="approved-v1",
            semantic_weight=0.3,
        ),
        "PUT",
    )
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(
            200, json={"model": "approved-v1", "vectors": [[1, 0], [0, 1]]}
        )

    with factory() as db, httpx.Client(
        transport=httpx.MockTransport(handler)
    ) as gateway:
        result = semantic.generate(
            db, dict(model="approved-v1", texts=["role", "job"]), gateway
        )
        assert result["output"]["vectors"] == [[1, 0], [0, 1]]
    assert calls[0].headers["Idempotency-Key"]
    assert semantic.cosine([1, 0], [1, 0]) == 1
    assert semantic.cosine([1, 0], [0, 1]) == 0
    for invalid in ([[0, 0]], [[float("nan"), 1]], [[1, 2], [1, 2, 3]]):
        with pytest.raises(ValueError):
            semantic.vectors(invalid, len(invalid))


def test_delivery_receipts_and_backfill(platform, monkeypatch):
    from tests.test_automation import signed
    from backend.governance.privacy import backfill
    from backend.governance.crypto import open_text

    client, factory, _ = platform
    candidate, _, _, auth, _ = provision(client, factory)
    request(
        client,
        "/candidate/communication-preferences",
        dict(email=True, whatsapp=False, policy_version="v1"),
        "PUT",
        auth,
    )
    with factory.begin() as db:
        delivery.queue_candidate(
            db, UUID(candidate["id"]), None, "Synthetic receipt check", "receipt-check"
        )
        key = db.scalar(sa.select(outbox.c.id))

    def unconfigured(*args, **kwargs):
        raise delivery.NotConfigured()

    assert delivery.run_once(factory, unconfigured)
    with factory() as db:
        row = db.execute(sa.select(outbox)).mappings().one()
        assert row["status"] == "pending" and row["attempts"] == 0
    path = "/integrations/delivery-receipts"
    payload = dict(
        event="delivery.receipt",
        journey_id=None,
        data=dict(
            outbox_id=str(key),
            provider_event_id="provider-1",
            provider_reference="receipt-1",
            status="delivered",
        ),
    )
    body = json.dumps(payload).encode()
    for _ in range(2):
        response = client.post(path, content=body, headers=signed(body, path))
        assert response.status_code == 200, response.text
    changed = json.dumps(
        payload | {"data": payload["data"] | {"status": "failed"}}
    ).encode()
    assert (
        client.post(path, content=changed, headers=signed(changed, path)).status_code
        == 409
    )
    encrypted(monkeypatch)
    assert backfill(factory) == 1
    assert backfill(factory) == 0
    with factory() as db:
        assert (
            db.scalar(
                sa.select(t.candidate.c.name).where(
                    t.candidate.c.id == UUID(candidate["id"])
                )
            )
            == "Private candidate"
        )
        from db.schema_v9 import account_private

        cipher = db.scalar(sa.select(account_private.c.email_cipher))
        assert open_text(cipher) == "candidate@example.test" and cipher.startswith(
            "enc1:"
        )
    assert client.get("/candidate/journey", headers=auth).status_code == 401


def test_staff_report_scope_and_weekly_subscription(platform):
    client, factory, _ = platform
    _, _, _, _, institution = provision(client, factory)
    foreign = request(client, "/api/v1/institutions", dict(name="Another institution"))
    batch = request(
        client,
        "/api/v1/batches",
        dict(name="Other cohort", institution_id=foreign["id"]),
    )
    candidate = request(
        client,
        "/api/v1/candidates",
        dict(name="Other candidate", email="other@example.test", batch_id=batch["id"]),
    )
    request(client, "/api/v1/journeys", dict(candidate_id=candidate["id"]))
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
    login = request(
        client,
        "/session/login",
        dict(email="tpo@example.test", password="synthetic-password-123"),
        headers={},
    )
    auth = {"Authorization": "Bearer " + login["access_token"]}
    assert (
        client.get("/governance/analytics", headers=auth).json()["summary"][
            "candidates"
        ]
        == 1
    )
    assert (
        client.get(
            "/governance/analytics?batch_id=" + batch["id"], headers=auth
        ).json()["summary"]["candidates"]
        == 0
    )
    assert (
        client.get(
            "/governance/analytics?institution_id=" + foreign["id"], headers=auth
        ).status_code
        == 403
    )
    assert delivery.schedule_reports(factory) == 0
    request(
        client, "/staff/report-subscription", dict(weekly_reports=True), "PUT", auth
    )
    assert delivery.schedule_reports(factory) == 1
    assert delivery.schedule_reports(factory) == 1
    assert client.get("/staff/report-subscription", headers=auth).json() == {
        "weekly_reports": True
    }
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(outbox)) == 1
    request(
        client, "/staff/report-subscription", dict(weekly_reports=False), "PUT", auth
    )
    with factory() as db:
        assert db.scalar(sa.select(outbox.c.status)) == "cancelled"
    assert client.get("/staff/report-subscription", headers=auth).json() == {
        "weekly_reports": False
    }


def test_report_uses_first_role_fit_audit_and_unknown_skill_gaps(platform):
    from backend.governance.analytics import cohort

    client, factory, _ = platform
    candidate, role, _, _, _ = provision(client, factory)
    now = t.now()
    with factory.begin() as db:
        journey = db.scalar(
            sa.select(t.journey.c.id).where(
                t.journey.c.candidate_id == UUID(candidate["id"])
            )
        )
        db.execute(
            t.journey.update()
            .where(t.journey.c.id == journey)
            .values(
                state="ROLE_FIT",
                target_role_id=UUID(role["id"]),
                created_at=now - timedelta(days=10),
                updated_at=now + timedelta(days=100),
            )
        )
        db.execute(
            t.event_log.insert().values(
                journey_id=journey,
                event_type="state.transitioned",
                actor="synthetic-test",
                created_at=now - timedelta(days=5),
                payload={"to": "ROLE_FIT"},
            )
        )
    with factory() as db:
        data = cohort(db)
        assert data["summary"]["median_days_to_fit"] == 5
        assert data["skill_gaps"][0]["gap"] is None
        assert data["skill_gaps"][0]["measured_candidates"] == 0
