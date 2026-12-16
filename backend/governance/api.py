"""Scoped reporting, consent, delivery operations and human review APIs."""

import hmac
import json
import os
from uuid import UUID, uuid4
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, Response, Query
from fastapi.responses import Response as BinaryResponse
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from backend.app.core import get_db
from backend.candidate.api import candidate_identity
from backend.journey.auth import principal
from backend.journey.candidate import owned
from backend.automation.api import AutomationRequest, signed_payload
from backend.governance.crypto import seal_text, open_text, enabled
from backend.governance.analytics import cohort, export_pdf, export_xlsx
from backend.governance.privacy import erase
from backend.governance.reviews import request_review, resolve
from db import schema_v1 as t
from db.schema_v9 import (
    preference,
    account_private,
    outbox,
    review,
    privacy_request,
    policy,
    vault,
    job_feedback,
    delivery_event,
)

router = APIRouter(tags=["governance and reporting"])


def actor(request: Request, response: Response):
    auth = request.headers.get("authorization", "")
    scheme, _, supplied = auth.partition(" ")
    expected = os.getenv("ADMIN_API_TOKEN", "")
    if (
        scheme.lower() == "bearer"
        and expected
        and hmac.compare_digest(supplied.encode(), expected.encode())
    ):
        return {"id": "admin-api", "role": "admin", "institution_id": None}
    user = principal(request, response)
    if user["role"] not in ("tpo", "mentor"):
        raise HTTPException(403, "Staff access required")
    return user


def scope(user, institution_id):
    if user["role"] != "admin":
        if institution_id and institution_id != user["institution_id"]:
            raise HTTPException(403, "Institution access denied")
        return user["institution_id"]
    return institution_id


def admin(user):
    if user["role"] != "admin":
        raise HTTPException(403, "Administrator access required")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContactPreferences(Strict):
    email: bool = Field(strict=True)
    whatsapp: bool = Field(strict=True)
    policy_version: str = Field(min_length=1, max_length=100)


@router.get("/candidate/communication-preferences")
def get_preferences(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    p = db.scalar(sa.select(policy.c.value).where(policy.c.key == "retention")) or {}
    row = (
        db.execute(
            sa.select(preference).where(preference.c.candidate_id == candidate_id)
        )
        .mappings()
        .first()
    )
    return {
        "email": bool(row and row["email"]),
        "whatsapp": bool(row and row["whatsapp"]),
        "policy_version": p.get("consent_version", "v1"),
    }


@router.put("/candidate/communication-preferences")
def save_preferences(
    value: ContactPreferences,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    owned(db, candidate_id)
    p = db.scalar(sa.select(policy.c.value).where(policy.c.key == "retention")) or {}
    if value.policy_version != p.get("consent_version", "v1"):
        raise HTTPException(409, "Consent policy changed; reload preferences")
    exists = db.scalar(
        sa.select(preference.c.candidate_id).where(
            preference.c.candidate_id == candidate_id
        )
    )
    db.execute(
        preference.update()
        .where(preference.c.candidate_id == candidate_id)
        .values(**value.model_dump(), updated_at=t.now())
        if exists
        else preference.insert().values(candidate_id=candidate_id, **value.model_dump())
    )
    for channel in ("email", "whatsapp"):
        if not getattr(value, channel):
            db.execute(
                outbox.update()
                .where(
                    outbox.c.candidate_id == candidate_id,
                    outbox.c.channel == channel,
                    outbox.c.status == "pending",
                )
                .values(status="cancelled")
            )
    db.execute(
        t.event_log.insert().values(
            event_type="communication.consent",
            actor="candidate",
            payload={"candidate_id": str(candidate_id), **value.model_dump()},
        )
    )
    return value.model_dump()


class Subscription(Strict):
    weekly_reports: bool = Field(strict=True)


@router.get("/staff/report-subscription")
def subscription(user=Depends(principal), db=Depends(get_db)):
    if user["role"] != "tpo":
        raise HTTPException(403, "TPO access required")
    value = db.scalar(
        sa.select(account_private.c.weekly_reports).where(
            account_private.c.account_id == user["id"]
        )
    )
    return {"weekly_reports": bool(value)}


@router.put("/staff/report-subscription")
def subscribe(value: Subscription, user=Depends(principal), db=Depends(get_db)):
    if user["role"] != "tpo":
        raise HTTPException(403, "TPO access required")
    changed = db.execute(
        account_private.update()
        .where(account_private.c.account_id == user["id"])
        .values(weekly_reports=value.weekly_reports)
    )
    if not changed.rowcount:
        raise HTTPException(409, "Account email must be configured by an administrator")
    if not value.weekly_reports:
        db.execute(
            outbox.update()
            .where(outbox.c.account_id == user["id"], outbox.c.status == "pending")
            .values(status="cancelled")
        )
    return value.model_dump()


@router.get("/governance/analytics")
def analytics(
    institution_id: UUID | None = None,
    batch_id: UUID | None = None,
    role_id: UUID | None = None,
    branch: str | None = Query(default=None, max_length=100),
    user=Depends(actor),
    db=Depends(get_db),
):
    return cohort(db, scope(user, institution_id), batch_id, role_id, branch)


@router.get("/governance/exports/{kind}")
def exports(
    kind: Literal["pdf", "xlsx"],
    institution_id: UUID | None = None,
    batch_id: UUID | None = None,
    role_id: UUID | None = None,
    branch: str | None = Query(default=None, max_length=100),
    user=Depends(actor),
    db=Depends(get_db),
):
    data = cohort(db, scope(user, institution_id), batch_id, role_id, branch)
    content = export_pdf(data) if kind == "pdf" else export_xlsx(data)
    mime = (
        "application/pdf"
        if kind == "pdf"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return BinaryResponse(
        content,
        media_type=mime,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="readiness-cohort.{kind}"',
        },
    )


@router.get("/candidate/journey/analytics.pdf")
def candidate_report(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    return BinaryResponse(
        export_pdf(cohort(db, candidate_id=candidate_id), "Your readiness progress"),
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="readiness-progress.pdf"',
        },
    )


class Dispute(Strict):
    interview_id: UUID
    reason: str = Field(min_length=10, max_length=2000)


@router.post("/candidate/score-reviews")
def dispute(
    value: Dispute, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    return request_review(db, candidate_id, value.interview_id, value.reason)


@router.get("/candidate/score-reviews")
def own_reviews(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    return [
        dict(r, reason=open_text(r["reason"]), resolution=open_text(r["resolution"]))
        for r in db.execute(
            sa.select(review)
            .where(review.c.candidate_id == candidate_id)
            .order_by(review.c.created_at.desc())
        ).mappings()
    ]


@router.get("/governance/reviews")
def reviews(user=Depends(actor), db=Depends(get_db)):
    if user["role"] not in ("admin", "mentor"):
        raise HTTPException(403, "Mentor or admin access required")
    stmt = (
        sa.select(review)
        .join(t.candidate)
        .join(t.batch)
        .where(review.c.status == "pending")
    )
    if user["role"] != "admin":
        stmt = stmt.where(t.batch.c.institution_id == user["institution_id"])
    return [
        dict(r, reason=open_text(r["reason"]))
        for r in db.execute(stmt.order_by(review.c.created_at).limit(200)).mappings()
    ]


class Decision(Strict):
    decision: Literal["approved", "rejected"]
    reason: str = Field(min_length=10, max_length=2000)
    dimensions: dict[str, float] | None = None


@router.post("/governance/reviews/{key}/resolve")
def resolve_review(key: UUID, value: Decision, user=Depends(actor), db=Depends(get_db)):
    if user["role"] not in ("admin", "mentor"):
        raise HTTPException(403, "Mentor or admin access required")
    return resolve(
        db,
        key,
        str(user["id"]),
        value.decision,
        value.reason,
        value.dimensions,
        scope(user, None),
    )


@router.get("/governance/deliveries")
def deliveries(user=Depends(actor), db=Depends(get_db)):
    admin(user)
    return [
        {
            k: r[k]
            for k in (
                "id",
                "candidate_id",
                "account_id",
                "channel",
                "kind",
                "status",
                "attempts",
                "error_code",
                "sent_at",
                "provider_reference",
            )
        }
        for r in db.execute(
            sa.select(outbox).order_by(outbox.c.created_at.desc()).limit(200)
        ).mappings()
    ]


class DeliveryResolution(Strict):
    status: Literal["sent", "cancelled"]
    reason: str = Field(min_length=10, max_length=2000)
    provider_reference: str | None = Field(default=None, max_length=250)


@router.post("/governance/deliveries/{key}/resolve")
def resolve_delivery(
    key: UUID, value: DeliveryResolution, user=Depends(actor), db=Depends(get_db)
):
    admin(user)
    row = (
        db.execute(sa.select(outbox).where(outbox.c.id == key).with_for_update())
        .mappings()
        .first()
    )
    if not row or row["status"] not in ("processing", "reconciliation", "failed"):
        raise HTTPException(409, "Only unresolved deliveries can be reconciled")
    if value.status == "sent" and not value.provider_reference:
        raise HTTPException(422, "A confirmed provider receipt is required")
    db.execute(
        outbox.update()
        .where(outbox.c.id == key)
        .values(
            status=value.status,
            provider_reference=value.provider_reference,
            sent_at=t.now() if value.status == "sent" else None,
            error_code=None,
        )
    )
    db.execute(
        t.event_log.insert().values(
            journey_id=row["journey_id"],
            event_type="delivery.reconciled",
            actor=str(user["id"]),
            payload={
                "outbox_id": str(key),
                "status": value.status,
                "reason": value.reason,
                "provider_reference": value.provider_reference,
            },
        )
    )
    if value.status == "sent":
        from backend.governance.delivery import materialize

        materialize(db, row)
    return {"status": value.status}


class Retention(Strict):
    recording_days: int = Field(ge=1, le=3650)
    private_event_days: int = Field(ge=1, le=3650)
    consent_version: str = Field(min_length=1, max_length=100)
    bias_min_group: int = Field(ge=5, le=1000)


@router.put("/governance/retention-policy")
def retention(value: Retention, user=Depends(actor), db=Depends(get_db)):
    admin(user)
    exists = db.scalar(sa.select(policy.c.key).where(policy.c.key == "retention"))
    db.execute(
        policy.update()
        .where(policy.c.key == "retention")
        .values(value=value.model_dump(), updated_at=t.now())
        if exists
        else policy.insert().values(key="retention", value=value.model_dump())
    )
    db.execute(
        t.event_log.insert().values(
            event_type="retention.configured",
            actor=str(user["id"]),
            payload=value.model_dump(),
        )
    )
    return value.model_dump()


@router.get("/governance/retention-policy")
def retention_policy(user=Depends(actor), db=Depends(get_db)):
    admin(user)
    return db.scalar(
        sa.select(policy.c.value).where(policy.c.key == "retention")
    ) or dict(
        recording_days=365,
        private_event_days=365,
        consent_version="v1",
        bias_min_group=10,
    )


class Erasure(Strict):
    reason: str = Field(min_length=10, max_length=2000)


@router.post("/candidate/privacy-requests")
def ask_erasure(
    value: Erasure, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    existing = db.scalar(
        sa.select(privacy_request.c.id).where(
            privacy_request.c.candidate_id == candidate_id,
            privacy_request.c.status == "pending",
        )
    )
    if existing:
        return {"id": existing, "status": "pending"}
    key = uuid4()
    db.execute(
        privacy_request.insert().values(
            id=key,
            candidate_id=candidate_id,
            kind="erase",
            reason=seal_text(value.reason),
            status="pending",
        )
    )
    return {"id": key, "status": "pending"}


@router.get("/governance/privacy-requests")
def privacy_requests(user=Depends(actor), db=Depends(get_db)):
    admin(user)
    return [
        dict(r, reason=open_text(r["reason"]))
        for r in db.execute(
            sa.select(privacy_request).where(privacy_request.c.status == "pending")
        ).mappings()
    ]


@router.post("/governance/privacy-requests/{key}/execute")
def execute_erasure(key: UUID, user=Depends(actor), db=Depends(get_db)):
    admin(user)
    return erase(db, key, str(user["id"]))


class Demographics(Strict):
    gender: Literal["female", "male", "non_binary", "prefer_not_to_say"]
    region: str = Field(min_length=1, max_length=100)
    college_tier: Literal["tier_1", "tier_2", "tier_3", "other"]
    consent: Literal[True]


@router.put("/candidate/fairness-profile")
def fairness_profile(
    value: Demographics, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    if not enabled():
        raise HTTPException(
            503, "Encrypted private storage is required for voluntary fairness data"
        )
    row = (
        db.execute(
            sa.select(vault)
            .where(vault.c.candidate_id == candidate_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(409, "Candidate private data must be migrated first")
    private = json.loads(open_text(row["ciphertext"]))
    private["demographics"] = value.model_dump() | {"consented_at": t.now().isoformat()}
    db.execute(
        vault.update()
        .where(vault.c.candidate_id == candidate_id)
        .values(ciphertext=seal_text(json.dumps(private)), updated_at=t.now())
    )
    return {"saved": True, "used_for_scoring": False}


@router.get("/governance/bias-audit")
def bias_audit(
    institution_id: UUID | None = None, user=Depends(actor), db=Depends(get_db)
):
    admin(user)
    data = cohort(db, scope(user, institution_id))
    p = db.scalar(sa.select(policy.c.value).where(policy.c.key == "retention")) or {}
    minimum = int(p.get("bias_min_group", 10))
    groups = {}
    suppressed = 0
    rows = {r["candidate_reference"]: r for r in data["candidates"]}
    for row in db.execute(sa.select(vault)).mappings():
        c = rows.get(str(row["candidate_id"]))
        if not c:
            continue
        demographic = json.loads(open_text(row["ciphertext"])).get("demographics", {})
        if not demographic.get("consent") or c["interview"] is None:
            continue
        for dimension in ("gender", "region", "college_tier"):
            key = (c["role"], dimension, demographic[dimension])
            groups.setdefault(key, []).append(c)
    result = []
    for (role, dimension, value), members in groups.items():
        if len(members) < minimum:
            suppressed += 1
            continue
        result.append(
            dict(
                role=role,
                dimension=dimension,
                group=value,
                count=len(members),
                mean_interview=round(
                    sum(r["interview"] for r in members) / len(members), 2
                ),
                role_fit_rate=round(
                    sum(r["state"] in ("ROLE_FIT", "JOB_MATCHING") for r in members)
                    / len(members),
                    4,
                ),
            )
        )
    return {
        "groups": result,
        "suppressed_groups": suppressed,
        "minimum_group": minimum,
        "interpretation": "Descriptive monitoring only; differences require contextual human review, not automatic candidate decisions.",
    }


@router.delete("/candidate/fairness-profile")
def withdraw_fairness(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    row = (
        db.execute(
            sa.select(vault)
            .where(vault.c.candidate_id == candidate_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if row:
        private = json.loads(open_text(row["ciphertext"]))
        private.pop("demographics", None)
        db.execute(
            vault.update()
            .where(vault.c.candidate_id == candidate_id)
            .values(ciphertext=seal_text(json.dumps(private)), updated_at=t.now())
        )
    db.execute(
        t.event_log.insert().values(
            event_type="fairness.consent_withdrawn",
            actor="candidate",
            payload={"candidate_id": str(candidate_id)},
        )
    )
    return {"withdrawn": True}


class Feedback(Strict):
    relevant: bool = Field(strict=True)


class EmbeddingPolicy(Strict):
    enabled: bool = Field(strict=True)
    endpoint: str = Field(default="", max_length=2000)
    model: str = Field(default="", max_length=200)
    semantic_weight: float = Field(default=0.3, ge=0, le=1)


@router.get("/governance/embedding-policy")
def embedding_policy(user=Depends(actor), db=Depends(get_db)):
    admin(user)
    from backend.governance.semantic import configured

    return configured(db)


@router.put("/governance/embedding-policy")
def configure_embedding(
    value: EmbeddingPolicy, user=Depends(actor), db=Depends(get_db)
):
    admin(user)
    from urllib.parse import urlsplit

    url = urlsplit(value.endpoint)
    if value.enabled and (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or not value.model.strip()
    ):
        raise HTTPException(422, "An approved HTTPS gateway and model are required")
    data = value.model_dump()
    exists = db.scalar(sa.select(policy.c.key).where(policy.c.key == "embedding"))
    db.execute(
        policy.update()
        .where(policy.c.key == "embedding")
        .values(value=data, updated_at=t.now())
        if exists
        else policy.insert().values(key="embedding", value=data)
    )
    db.execute(
        t.event_log.insert().values(
            event_type="embedding.configured", actor=str(user["id"]), payload=data
        )
    )
    return data


@router.get("/governance/reviews/{key}/evidence")
def review_evidence(key: UUID, user=Depends(actor), db=Depends(get_db)):
    if user["role"] not in ("admin", "mentor"):
        raise HTTPException(403, "Mentor or admin access required")
    stmt = sa.select(review).join(t.candidate).join(t.batch).where(review.c.id == key)
    if user["role"] != "admin":
        stmt = stmt.where(t.batch.c.institution_id == user["institution_id"])
    row = db.execute(stmt).mappings().first()
    if not row:
        raise HTTPException(404, "Review not found")
    scores = (
        db.execute(
            sa.select(t.interview_dimension_score).where(
                t.interview_dimension_score.c.interview_attempt_id
                == row["interview_id"]
            )
        )
        .mappings()
        .all()
    )
    return {
        "review_id": key,
        "dimensions": [dict(r, evidence=open_text(r["evidence"])) for r in scores],
    }


@router.put("/candidate/job-feedback/{job_id}")
def feedback(
    job_id: UUID,
    value: Feedback,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    match = db.scalar(
        sa.select(t.job_match.c.id).where(
            t.job_match.c.candidate_id == candidate_id, t.job_match.c.job_id == job_id
        )
    )
    if not match:
        raise HTTPException(404, "Matched job not found")
    condition = sa.and_(
        job_feedback.c.candidate_id == candidate_id, job_feedback.c.job_id == job_id
    )
    existing = db.scalar(sa.select(job_feedback.c.job_id).where(condition))
    db.execute(
        job_feedback.update()
        .where(condition)
        .values(relevant=value.relevant, updated_at=t.now())
        if existing
        else job_feedback.insert().values(
            candidate_id=candidate_id, job_id=job_id, relevant=value.relevant
        )
    )
    return value.model_dump()


class ProviderReceipt(Strict):
    outbox_id: UUID
    provider_event_id: str = Field(min_length=1, max_length=200)
    provider_reference: str = Field(min_length=1, max_length=250)
    status: Literal["accepted", "delivered", "read", "failed"]


@router.post("/integrations/delivery-receipts")
def receipt(
    request: Request,
    payload: AutomationRequest = Depends(signed_payload),
    db=Depends(get_db),
):
    if payload.event != "delivery.receipt" or payload.journey_id is not None:
        raise HTTPException(422, "Expected delivery.receipt with null journey_id")
    from pydantic import ValidationError

    try:
        value = ProviderReceipt.model_validate(payload.data)
    except ValidationError:
        raise HTTPException(422, "Invalid delivery receipt") from None
    row = (
        db.execute(
            sa.select(outbox).where(outbox.c.id == value.outbox_id).with_for_update()
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404, "Delivery not found")
    digest = request.state.automation_request_hash
    previous = (
        db.execute(
            sa.select(delivery_event).where(
                delivery_event.c.provider_event_id == value.provider_event_id
            )
        )
        .mappings()
        .first()
    )
    if previous:
        if previous["request_hash"] != digest:
            raise HTTPException(
                409, "Provider event ID already used for different content"
            )
        return {"recorded": True}
    if (
        row["provider_reference"]
        and row["provider_reference"] != value.provider_reference
    ):
        raise HTTPException(409, "Provider reference does not match delivery")
    db.execute(
        delivery_event.insert().values(
            outbox_id=row["id"],
            provider_event_id=value.provider_event_id,
            status=value.status,
            request_hash=digest,
        )
    )
    if row["status"] != "cancelled":
        if value.status != "failed" and row["status"] != "sent":
            from backend.governance.delivery import materialize

            db.execute(
                outbox.update()
                .where(outbox.c.id == row["id"])
                .values(
                    status="sent",
                    sent_at=t.now(),
                    provider_reference=value.provider_reference,
                    error_code=None,
                )
            )
            materialize(db, row)
        elif value.status == "failed":
            db.execute(
                outbox.update()
                .where(outbox.c.id == row["id"])
                .values(
                    status="sent" if row["status"] == "sent" else "cancelled",
                    error_code="provider_confirmed_failed",
                    provider_reference=value.provider_reference,
                )
            )
    db.execute(
        t.event_log.insert().values(
            journey_id=row["journey_id"],
            event_type="delivery.receipt",
            actor="provider",
            payload={"outbox_id": str(row["id"]), "status": value.status},
        )
    )
    return {"recorded": True}


class TranscriptionResolution(Strict):
    status: Literal["transcribed", "cancelled"]
    transcript: str | None = Field(default=None, min_length=1, max_length=50000)
    reason: str = Field(min_length=10, max_length=2000)


@router.get("/governance/transcriptions")
def pending_transcriptions(user=Depends(actor), db=Depends(get_db)):
    admin(user)
    from db.schema_v9 import media

    return [
        dict(r)
        for r in db.execute(
            sa.select(
                media.c.id, media.c.candidate_id, media.c.status, media.c.claimed_at
            ).where(media.c.status.in_(("transcribing", "reconciliation")))
        ).mappings()
    ]


@router.post("/governance/transcriptions/{key}/resolve")
def reconcile_transcription(
    key: UUID, value: TranscriptionResolution, user=Depends(actor), db=Depends(get_db)
):
    admin(user)
    from db.schema_v9 import media

    if value.status == "transcribed" and value.transcript is None:
        raise HTTPException(422, "A confirmed provider transcript is required")
    changed = db.execute(
        media.update()
        .where(
            media.c.id == key, media.c.status.in_(("transcribing", "reconciliation"))
        )
        .values(
            status=value.status,
            transcript=(
                seal_text(value.transcript) if value.status == "transcribed" else None
            ),
        )
    )
    if changed.rowcount != 1:
        raise HTTPException(409, "Only unresolved transcription can be reconciled")
    db.execute(
        t.event_log.insert().values(
            event_type="transcription.reconciled",
            actor=str(user["id"]),
            payload={
                "media_id": str(key),
                "status": value.status,
                "reason": value.reason,
            },
        )
    )
    return {"status": value.status}
