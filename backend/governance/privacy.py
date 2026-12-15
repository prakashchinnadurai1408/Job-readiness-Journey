"""Private candidate vault and explicit, reviewed erasure operations."""

import json
import sqlalchemy as sa
from fastapi import HTTPException
from backend.governance.crypto import (
    enabled,
    seal_text,
    open_text,
    email_lookup,
    seal_json,
)
from db import schema_v1 as t
from db.schema_v8 import account, interview_response, assessment_session
from db.schema_v9 import (
    vault,
    preference,
    outbox,
    privacy_request,
    media,
    event_scope,
    account_private,
    private_run_scope,
    private_receipt_scope,
    review,
    override,
)

PII = ("name", "email", "phone", "education", "location")


def protect(db, key, values):
    if not enabled():
        return values
    existing = (
        db.execute(sa.select(vault).where(vault.c.candidate_id == key))
        .mappings()
        .first()
    )
    private = json.loads(open_text(existing["ciphertext"])) if existing else {}
    private.update({k: values[k] for k in PII if k in values})
    payload = dict(
        ciphertext=seal_text(json.dumps(private)),
        email_digest=email_lookup(private["email"]) if private.get("email") else None,
        updated_at=t.now(),
    )
    # The canonical row must exist before the vault's foreign key is inserted.
    return {k: v for k, v in values.items() if k not in PII} | {
        "name": "Private candidate",
        "email": f"{key}@private.invalid",
        "phone": None,
        "education": None,
        "location": None,
    }, payload


def put_vault(db, key, payload):
    existing = db.scalar(
        sa.select(vault.c.candidate_id).where(vault.c.candidate_id == key)
    )
    db.execute(
        vault.update().where(vault.c.candidate_id == key).values(**payload)
        if existing
        else vault.insert().values(candidate_id=key, **payload)
    )


def reveal(db, row):
    row = dict(row)
    if not enabled():
        if row.get("email", "") and row["email"].endswith("@private.invalid"):
            raise HTTPException(
                503, "Private candidate data requires its encryption key"
            )
        return row
    found = db.execute(
        sa.select(vault.c.ciphertext).where(vault.c.candidate_id == row["id"])
    ).first()
    if found:
        private = json.loads(open_text(found.ciphertext))
        row.update({k: private.get(k) for k in PII})
    elif row.get("name") != "Erased candidate":
        if (
            __import__("os").getenv("REQUIRE_DATA_ENCRYPTION", "false").lower()
            == "true"
        ):
            raise HTTPException(
                503, "Existing candidate data must be migrated to private storage"
            )
    return row


def backfill(factory):
    if not enabled():
        raise RuntimeError("Configure encryption before migrating private data")
    count = 0
    with factory.begin() as db:
        for row in db.execute(sa.select(t.candidate)).mappings().all():
            if db.scalar(
                sa.select(vault.c.candidate_id).where(vault.c.candidate_id == row["id"])
            ):
                continue
            masked, payload = protect(db, row["id"], dict(row))
            masked.pop("id", None)
            db.execute(
                t.candidate.update()
                .where(t.candidate.c.id == row["id"])
                .values(**masked)
            )
            put_vault(db, row["id"], payload)
            count += 1
        for user in db.execute(sa.select(account)).mappings().all():
            if "@" in user["email"]:
                private = db.scalar(
                    sa.select(account_private.c.account_id).where(
                        account_private.c.account_id == user["id"]
                    )
                )
                if not private:
                    db.execute(
                        account_private.insert().values(
                            account_id=user["id"],
                            email_cipher=seal_text(user["email"]),
                            weekly_reports=False,
                        )
                    )
                db.execute(
                    account.update()
                    .where(account.c.id == user["id"])
                    .values(
                        email=email_lookup(user["email"]), version=account.c.version + 1
                    )
                )
        for item in db.execute(sa.select(account_private)).mappings().all():
            if not item["email_cipher"].startswith("enc1:"):
                db.execute(
                    account_private.update()
                    .where(account_private.c.account_id == item["account_id"])
                    .values(email_cipher=seal_text(item["email_cipher"]))
                )
        for table, column in (
            (interview_response, "transcript"),
            (t.interview_dimension_score, "evidence"),
        ):
            for item in db.execute(sa.select(table.c.id, table.c[column])).all():
                if item[1] and not item[1].startswith("enc1:"):
                    db.execute(
                        table.update()
                        .where(table.c.id == item.id)
                        .values(**{column: seal_text(item[1])})
                    )
        from db.schema_v7 import event_inbox

        for item in db.execute(sa.select(event_inbox)).mappings().all():
            original = open_text(item["payload"])
            try:
                payload = json.loads(original)
                from uuid import UUID

                journey_id = (
                    UUID(payload["journey_id"]) if payload.get("journey_id") else None
                )
            except (ValueError, TypeError, KeyError):
                journey_id = None
            if (
                journey_id
                and db.scalar(
                    sa.select(t.journey.c.id).where(t.journey.c.id == journey_id)
                )
                and not db.scalar(
                    sa.select(event_scope.c.event_id).where(
                        event_scope.c.event_id == item["id"]
                    )
                )
            ):
                db.execute(
                    event_scope.insert().values(
                        event_id=item["id"], journey_id=journey_id
                    )
                )
            if not item["payload"].startswith("enc1:"):
                db.execute(
                    event_inbox.update()
                    .where(event_inbox.c.id == item["id"])
                    .values(
                        payload=seal_text(item["payload"]),
                        outcome=seal_json(item["outcome"]),
                    )
                )
        from db.schema_v2 import ai_request
        from db.schema_v3 import automation_receipt

        for table, key, column in (
            (t.ai_run, "id", "output"),
            (ai_request, "request_id", "response"),
            (automation_receipt, "request_id", "response"),
            (outbox, "id", "payload"),
        ):
            for item in db.execute(sa.select(table.c[key], table.c[column])).all():
                if item[1] is not None and not (
                    isinstance(item[1], dict) and "$private" in item[1]
                ):
                    db.execute(
                        table.update()
                        .where(table.c[key] == item[0])
                        .values(**{column: seal_json(item[1])})
                    )
        db.execute(
            t.event_log.insert().values(
                event_type="privacy.backfilled",
                actor="privacy-worker",
                payload={"count": count},
            )
        )
    return count


def erase(db, request_id, actor):
    row = (
        db.execute(
            sa.select(privacy_request)
            .where(privacy_request.c.id == request_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if not row or row["status"] != "pending":
        raise HTTPException(409, "Privacy request is missing or already resolved")
    key = row["candidate_id"]
    # Share the workflow/AI lock before checking in-flight ownership claims.
    db.execute(
        sa.select(t.journey.c.id)
        .where(t.journey.c.candidate_id == key)
        .with_for_update()
    ).all()
    from db.schema_v2 import ai_request

    journeys = sa.select(t.journey.c.id).where(t.journey.c.candidate_id == key)
    receipts = sa.select(private_receipt_scope.c.request_id).where(
        private_receipt_scope.c.journey_id.in_(journeys)
    )
    if db.scalar(
        sa.select(ai_request.c.request_id)
        .where(
            ai_request.c.request_id.in_(receipts), ai_request.c.status_code.is_(None)
        )
        .limit(1)
    ):
        raise HTTPException(
            409, "Resolve in-flight AI requests before erasing private content"
        )
    # Fail closed around unresolved billable work; never destroy reconciliation evidence.
    from db.schema_v7 import event_inbox

    pending = db.scalar(
        sa.select(event_inbox.c.id)
        .join(event_scope, event_scope.c.event_id == event_inbox.c.id)
        .join(t.journey, t.journey.c.id == event_scope.c.journey_id)
        .where(
            t.journey.c.candidate_id == key,
            event_inbox.c.status.in_(("pending", "processing", "reconciliation")),
        )
        .limit(1)
    )
    if pending:
        raise HTTPException(
            409, "Resolve in-flight events before erasing private content"
        )
    if db.scalar(
        sa.select(outbox.c.id)
        .where(
            outbox.c.candidate_id == key,
            outbox.c.status.in_(("processing", "reconciliation")),
        )
        .limit(1)
    ):
        raise HTTPException(
            409, "Resolve in-flight deliveries before erasing private content"
        )
    if db.scalar(
        sa.select(media.c.id)
        .where(
            media.c.candidate_id == key,
            media.c.status.in_(("transcribing", "reconciliation")),
        )
        .limit(1)
    ):
        raise HTTPException(
            409, "Resolve in-flight transcription before erasing private content"
        )
    accounts = sa.select(account.c.id).where(account.c.candidate_id == key)
    db.execute(
        account_private.update()
        .where(account_private.c.account_id.in_(accounts))
        .values(email_cipher="[erased]", weekly_reports=False)
    )
    db.execute(
        account.update()
        .where(account.c.candidate_id == key)
        .values(
            active=False,
            version=account.c.version + 1,
            email=f"{key}@erased.invalid",
            password_hash="revoked",
        )
    )
    db.execute(
        t.candidate.update()
        .where(t.candidate.c.id == key)
        .values(
            name="Erased candidate",
            email=None,
            phone=None,
            education=None,
            location=None,
        )
    )
    db.execute(vault.delete().where(vault.c.candidate_id == key))
    db.execute(preference.delete().where(preference.c.candidate_id == key))
    db.execute(
        interview_response.update()
        .where(interview_response.c.candidate_id == key)
        .values(transcript="[erased]")
    )
    db.execute(
        assessment_session.update()
        .where(assessment_session.c.candidate_id == key)
        .values(answers={}, items=[], question_ids=[], result={})
    )
    db.execute(
        outbox.update()
        .where(outbox.c.candidate_id == key)
        .values(payload={}, status="cancelled")
    )
    db.execute(
        media.update()
        .where(media.c.candidate_id == key)
        .values(transcript=None, expires_at=t.now(), status="erase_pending")
    )
    journeys = sa.select(t.journey.c.id).where(t.journey.c.candidate_id == key)
    interviews = (
        sa.select(t.interview_attempt.c.id)
        .join(t.stage_attempt)
        .where(t.stage_attempt.c.journey_id.in_(journeys))
    )
    db.execute(
        t.interview_dimension_score.update()
        .where(t.interview_dimension_score.c.interview_attempt_id.in_(interviews))
        .values(evidence="[erased]")
    )
    db.execute(
        t.interview_attempt.update()
        .where(t.interview_attempt.c.id.in_(interviews))
        .values(transcript_url=None, recording_url=None)
    )
    db.execute(
        t.psychometric_result.update()
        .where(t.psychometric_result.c.candidate_id == key)
        .values(traits={}, aptitude={}, interests={})
    )
    db.execute(
        t.readiness_snapshot.update()
        .where(t.readiness_snapshot.c.journey_id.in_(journeys))
        .values(narrative=None)
    )
    psych = sa.select(t.psychometric_result.c.id).where(
        t.psychometric_result.c.candidate_id == key
    )
    db.execute(
        t.role_recommendation.update()
        .where(t.role_recommendation.c.psychometric_id.in_(psych))
        .values(rationale=None)
    )
    db.execute(
        review.update()
        .where(review.c.candidate_id == key)
        .values(reason="[erased]", resolution="[erased]")
    )
    from db.schema_v4 import recommendation_detail

    recommendations = sa.select(t.role_recommendation.c.id).where(
        t.role_recommendation.c.psychometric_id.in_(psych)
    )
    db.execute(
        recommendation_detail.update()
        .where(recommendation_detail.c.recommendation_id.in_(recommendations))
        .values(strengths=[], watchouts=[])
    )
    db.execute(
        override.update()
        .where(override.c.interview_id.in_(interviews))
        .values(reason="[erased]")
    )
    run_ids = sa.select(private_run_scope.c.run_id).where(
        private_run_scope.c.journey_id.in_(journeys)
    )
    db.execute(
        t.ai_run.update()
        .where(t.ai_run.c.id.in_(run_ids))
        .values(output={"redacted": True})
    )
    from db.schema_v2 import ai_request
    from db.schema_v3 import automation_receipt

    receipt_ids = sa.select(private_receipt_scope.c.request_id).where(
        private_receipt_scope.c.journey_id.in_(journeys)
    )
    db.execute(
        ai_request.update()
        .where(
            ai_request.c.request_id.in_(receipt_ids),
            ai_request.c.status_code.is_not(None),
        )
        .values(response={"redacted": True})
    )
    # Retain IDs/hashes and terminal receipts so erasure cannot re-enable execution.
    rows = (
        db.execute(
            sa.select(event_scope.c.event_id)
            .join(t.journey, t.journey.c.id == event_scope.c.journey_id)
            .where(t.journey.c.candidate_id == key)
        )
        .scalars()
        .all()
    )
    for event_id in rows:
        db.execute(
            event_inbox.update()
            .where(event_inbox.c.id == event_id)
            .values(payload='{"redacted":true}', outcome={"redacted": True})
        )
        db.execute(
            event_scope.update()
            .where(event_scope.c.event_id == event_id)
            .values(redacted_at=t.now())
        )
        db.execute(
            automation_receipt.update()
            .where(automation_receipt.c.request_id == event_id)
            .values(response={"redacted": True})
        )
    db.execute(
        privacy_request.update()
        .where(privacy_request.c.id == request_id)
        .values(status="completed", resolved_at=t.now(), actor=actor, reason="[erased]")
    )
    db.execute(
        t.event_log.insert().values(
            event_type="privacy.erased",
            actor=actor,
            payload={"request_id": str(request_id)},
        )
    )
    return {"status": "completed"}


def expire_private_events(factory):
    """Redact terminal private payloads without releasing their idempotency IDs."""
    from datetime import timedelta
    from db.schema_v7 import event_inbox
    from db.schema_v9 import policy
    from db.schema_v3 import automation_receipt
    from db.schema_v2 import ai_request

    with factory.begin() as db:
        settings = (
            db.scalar(sa.select(policy.c.value).where(policy.c.key == "retention"))
            or {}
        )
        cutoff = t.now() - timedelta(days=int(settings.get("private_event_days", 365)))
        rows = db.execute(
            sa.select(event_scope.c.event_id, event_scope.c.journey_id)
            .join(event_inbox, event_inbox.c.id == event_scope.c.event_id)
            .where(
                event_scope.c.redacted_at.is_(None),
                event_inbox.c.finished_at < cutoff,
                event_inbox.c.status.in_(("succeeded", "failed")),
            )
        ).all()
        for event_id, _ in rows:
            db.execute(
                event_inbox.update()
                .where(event_inbox.c.id == event_id)
                .values(payload='{"redacted":true}', outcome={"redacted": True})
            )
            db.execute(
                event_scope.update()
                .where(event_scope.c.event_id == event_id)
                .values(redacted_at=t.now())
            )
            db.execute(
                automation_receipt.update()
                .where(automation_receipt.c.request_id == event_id)
                .values(response={"redacted": True})
            )
        requests = (
            sa.select(private_receipt_scope.c.request_id)
            .join(
                ai_request,
                ai_request.c.request_id == private_receipt_scope.c.request_id,
            )
            .where(
                ai_request.c.created_at < cutoff, ai_request.c.status_code.is_not(None)
            )
        )
        db.execute(
            ai_request.update()
            .where(ai_request.c.request_id.in_(requests))
            .values(response={"redacted": True})
        )
        db.execute(
            t.ai_run.update()
            .where(
                t.ai_run.c.created_at < cutoff,
                t.ai_run.c.id.in_(sa.select(private_run_scope.c.run_id)),
            )
            .values(output={"redacted": True})
        )
    return len(rows)


def main():
    import argparse
    from backend.app.core import get_session_factory

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("backfill", "expire"))
    args = parser.parse_args()
    print(
        backfill(get_session_factory())
        if args.action == "backfill"
        else expire_private_events(get_session_factory())
    )


if __name__ == "__main__":
    main()
