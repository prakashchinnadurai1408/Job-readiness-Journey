"""Owned readiness summaries, certification and expiring tracked job links."""

import hashlib
import hmac
import os
import textwrap
import time
from urllib.parse import urlsplit
from uuid import UUID
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, RedirectResponse
from backend.app.core import get_db
from backend.app.services import JourneyService
from backend.candidate.api import candidate_identity
from backend.journey.candidate import owned
from db import schema_v1 as t

router = APIRouter(tags=["readiness summaries"])


def pdf(lines):
    """Small, self-contained one-page PDF; no external fonts, scripts or URLs."""
    text = []
    for line in lines:
        for piece in textwrap.wrap(str(line), 90) or [""]:
            safe = (
                piece.encode("cp1252", "replace")
                .decode("latin1")
                .replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            text.append(f"({safe}) Tj T*")
    stream = ("BT /F1 11 Tf 15 TL 48 790 Td\n" + "\n".join(text[:48]) + "\nET").encode(
        "latin1"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for pos in offsets[1:]:
        result.extend(f"{pos:010d} 00000 n \n".encode())
    result.extend(
        f"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    return bytes(result)


@router.get("/candidate/journey/report.pdf")
def report(
    certificate: bool = False,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    j = owned(db, candidate_id)
    from backend.governance.reviews import held

    if certificate and held(db, j["id"]):
        raise HTTPException(409, "Certification is held for score review")
    if certificate and j["state"] not in ("ROLE_FIT", "JOB_MATCHING"):
        raise HTTPException(409, "Role Fit is required for certification")
    service = JourneyService(db)
    candidate = service.get_candidate(candidate_id)
    role = service.get_role(j["target_role_id"]) if j["target_role_id"] else None
    snapshots = service.get_readiness_history(j["id"], 1)
    lines = [
        "JOB READINESS CERTIFICATE" if certificate else "JOB READINESS SUMMARY",
        "",
        f"Candidate: {candidate['name']}",
        f"Role: {role['name'] if role else 'Not selected'}",
        f"Journey reference: {j['id']}",
        f"Issued: {t.now().date().isoformat()}",
        f"Status: {j['state']}",
        "",
    ]
    if certificate:
        lines += [
            "The candidate has cleared the configured JD and interview readiness gates.",
            "This certifies journey completion for the stated target role.",
            "",
        ]
    if snapshots:
        s = snapshots[0]
        lines += [
            f"Readiness Index: {s['ri']}/100 ({s['band']})",
            f"Distance: {s['gap_points']} points; {s['gap_hours']} hours; estimated {s['eta_days']} days.",
            "",
            s["narrative"],
            "",
        ]
    for attempt in db.execute(
        sa.select(t.stage_attempt)
        .where(
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.avg_score.is_not(None),
        )
        .order_by(t.stage_attempt.c.cycle_no, t.stage_attempt.c.stage)
    ).mappings():
        lines.append(
            f"{attempt['stage']} cycle {attempt['cycle_no']}: {attempt['avg_score']}; gate {attempt['threshold_used']}; {attempt['decision']}"
        )
    lines += [
        "",
        "Readiness is an assessment outcome; it is not a guarantee of employment.",
    ]
    return Response(
        pdf(lines),
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": (
                'attachment; filename="readiness-certificate.pdf"'
                if certificate
                else 'attachment; filename="readiness-summary.pdf"'
            ),
        },
    )


def link_signature(delivery_id, expiry):
    secret = os.getenv("JOB_LINK_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(503, "Job link tracking is not configured")
    return hmac.new(
        secret.encode(), f"{delivery_id}.{expiry}".encode(), hashlib.sha256
    ).hexdigest()


@router.get("/candidate/journey/job-links/{delivery_id}")
def job_link(
    delivery_id: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)
):
    from backend.candidate.api import _one

    _one(db, candidate_id, delivery_id)
    expiry = int(time.time()) + 7 * 86400
    return {
        # APP_BASE_PATH: public mount point when served behind a path prefix (e.g. /journey).
        "path": os.getenv("APP_BASE_PATH", "").rstrip("/")
        + f"/go/{delivery_id}?expires={expiry}&signature={link_signature(delivery_id,expiry)}"
    }


@router.get("/go/{delivery_id}")
def redirect_job(
    delivery_id: UUID,
    expires: int,
    signature: str = Query(max_length=64),
    db=Depends(get_db),
):
    if (
        not time.time() < expires <= time.time() + 7 * 86400 + 5
        or not hmac.compare_digest(signature, link_signature(delivery_id, expires))
    ):
        raise HTTPException(404, "Job link expired or invalid")
    from backend.governance.access import trusted_callback

    trusted_callback()
    row = db.execute(
        sa.select(t.job_posting.c.url)
        .select_from(t.job_delivery.join(t.job_match).join(t.job_posting))
        .where(t.job_delivery.c.id == delivery_id)
    ).first()
    if not row:
        raise HTTPException(404, "Job link not found")
    candidate = db.scalar(
        sa.select(t.job_match.c.candidate_id)
        .join(t.job_delivery)
        .where(t.job_delivery.c.id == delivery_id)
    )
    j = (
        db.execute(sa.select(t.journey).where(t.journey.c.candidate_id == candidate))
        .mappings()
        .first()
    )
    from backend.governance.reviews import held

    if not j or j["state"] not in ("ROLE_FIT", "JOB_MATCHING") or held(db, j["id"]):
        raise HTTPException(409, "Job readiness is held or no longer certified")
    url = urlsplit(row.url)
    if url.scheme not in ("https", "http") or not url.hostname or url.username:
        raise HTTPException(409, "Job URL is unavailable")
    db.execute(
        t.job_delivery.update()
        .where(t.job_delivery.c.id == delivery_id)
        .values(clicked_at=sa.func.coalesce(t.job_delivery.c.clicked_at, t.now()))
    )
    return RedirectResponse(
        row.url,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
