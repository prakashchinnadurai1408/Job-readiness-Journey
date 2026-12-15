"""Owned encrypted recording chunks, bounded uploads and governed transcription."""

import argparse
from datetime import timedelta
import hashlib
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4
import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from backend.app.core import get_db, get_session_factory
from backend.candidate.api import candidate_identity
from backend.governance.crypto import enabled, seal_text, open_text
from backend.journey.candidate import owned
from db import schema_v1 as t
from db.schema_v4 import interview_assignment
from db.schema_v9 import media, policy

router = APIRouter(prefix="/candidate/media", tags=["interview recordings"])
MAX_CHUNK = 196608
MAX_RECORDING = 25 * 1024 * 1024


def root():
    value = Path(os.getenv("MEDIA_ROOT", ".data/media")).resolve()
    value.mkdir(parents=True, exist_ok=True)
    return value


def path(key, index):
    base = root()
    value = (base / str(UUID(str(key))) / f"{int(index)}.enc").resolve()
    if not value.is_relative_to(base):
        raise HTTPException(400, "Invalid recording path")
    return value


def media_row(db, key, candidate_id, lock=False):
    stmt = sa.select(media).where(
        media.c.id == key,
        media.c.candidate_id == candidate_id,
        media.c.deleted_at.is_(None),
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.execute(stmt).mappings().first()
    if not row:
        raise HTTPException(404, "Recording not found")
    if row["expires_at"].replace(tzinfo=None) <= t.now().replace(tzinfo=None):
        raise HTTPException(410, "Recording has expired")
    return dict(row)


def public(row):
    return {
        k: row[k]
        for k in (
            "id",
            "stage_attempt_id",
            "seq",
            "mime",
            "size",
            "status",
            "expires_at",
        )
    } | {"transcript": open_text(row["transcript"])}


def require_encryption():
    if not enabled():
        raise HTTPException(
            503, "Configure encrypted recording storage before recording"
        )


def encrypt_bytes(value):
    import base64

    return seal_text(base64.b64encode(value).decode()).encode()


def decrypt_bytes(value):
    import base64

    return base64.b64decode(open_text(value.decode()))


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage_attempt_id: UUID
    seq: int = Field(ge=1, le=2)
    mime: str = Field(pattern=r"^(audio/webm|video/webm|audio/ogg)$")
    consent: bool = Field(strict=True)
    policy_version: str = Field(min_length=1, max_length=100)


@router.post("")
def start(value: Start, candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    require_encryption()
    j = owned(db, candidate_id, True)
    from backend.governance.reviews import held

    if not value.consent or j["state"] != "AI_INTERVIEW" or held(db, j["id"]):
        raise HTTPException(
            409, "An unlocked interview and recording consent are required"
        )
    assignment = db.scalar(
        sa.select(interview_assignment.c.id)
        .join(t.stage_attempt)
        .where(
            interview_assignment.c.stage_attempt_id == value.stage_attempt_id,
            interview_assignment.c.seq == value.seq,
            t.stage_attempt.c.journey_id == j["id"],
            t.stage_attempt.c.closed_at.is_(None),
        )
    )
    if not assignment:
        raise HTTPException(404, "Interview assignment not found")
    p = db.scalar(sa.select(policy.c.value).where(policy.c.key == "retention")) or {}
    days = int(p.get("recording_days", 365))
    if value.policy_version != str(p.get("consent_version", "v1")):
        raise HTTPException(409, "Recording consent policy has changed")
    key = uuid4()
    db.execute(
        media.insert().values(
            id=key,
            candidate_id=candidate_id,
            journey_id=j["id"],
            stage_attempt_id=value.stage_attempt_id,
            seq=value.seq,
            mime=value.mime,
            consent_version=value.policy_version,
            chunks=[],
            size=0,
            status="uploading",
            expires_at=t.now() + timedelta(days=days),
        )
    )
    db.execute(
        t.event_log.insert().values(
            journey_id=j["id"],
            event_type="recording.consent",
            actor="candidate",
            payload={"media_id": str(key), "policy_version": value.policy_version},
        )
    )
    return public(media_row(db, key, candidate_id))


@router.put("/{key}/chunks/{index}")
async def upload(
    key: UUID,
    index: int,
    request: Request,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    require_encryption()
    row = media_row(db, key, candidate_id, True)
    if (
        row["status"] != "uploading"
        or (
            t.now().replace(tzinfo=None) - row["created_at"].replace(tzinfo=None)
        ).total_seconds()
        > 1800
    ):
        raise HTTPException(409, "Recording upload is closed or expired")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_CHUNK:
            raise HTTPException(413, "Recording chunk exceeds size limit")
        data.extend(chunk)
    if not data or not 0 <= index < 512:
        raise HTTPException(422, "Invalid recording chunk")
    digest = hashlib.sha256(data).hexdigest()
    if index < len(row["chunks"]):
        if row["chunks"][index]["hash"] != digest:
            raise HTTPException(409, "Chunk index already contains different data")
        return {"size": row["size"], "chunks": len(row["chunks"])}
    if index != len(row["chunks"]) or row["size"] + len(data) > MAX_RECORDING:
        raise HTTPException(409, "Chunks must be sequential and total at most 25 MiB")
    if index == 0 and not (
        data.startswith(b"\x1aE\xdf\xa3") or data.startswith(b"OggS")
    ):
        raise HTTPException(422, "Recording must be WebM or Ogg media")
    destination = path(key, index)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(str(uuid4()) + ".tmp")
    temporary.write_bytes(encrypt_bytes(bytes(data)))
    temporary.replace(destination)
    chunks = row["chunks"] + [dict(index=index, hash=digest, size=len(data))]
    db.execute(
        media.update()
        .where(media.c.id == key)
        .values(chunks=chunks, size=row["size"] + len(data))
    )
    return {"size": row["size"] + len(data), "chunks": len(chunks)}


@router.post("/{key}/complete")
def complete(key: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    row = media_row(db, key, candidate_id, True)
    if row["status"] == "uploading":
        if not row["chunks"]:
            raise HTTPException(409, "Recording has no chunks")
        db.execute(media.update().where(media.c.id == key).values(status="stored"))
    return public(media_row(db, key, candidate_id))


@router.get("")
def recordings(candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    return [
        public(r)
        for r in db.execute(
            sa.select(media)
            .where(
                media.c.candidate_id == candidate_id,
                media.c.deleted_at.is_(None),
                media.c.expires_at > t.now(),
            )
            .order_by(media.c.created_at.desc())
            .limit(100)
        ).mappings()
    ]


def recording_bytes(row):
    data = bytearray()
    for chunk in row["chunks"]:
        value = decrypt_bytes(path(row["id"], chunk["index"]).read_bytes())
        if hashlib.sha256(value).hexdigest() != chunk["hash"]:
            raise HTTPException(503, "Recording integrity check failed")
        data.extend(value)
    return bytes(data)


@router.get("/{key}/content")
def content(
    key: UUID,
    request: Request,
    candidate_id=Depends(candidate_identity),
    db=Depends(get_db),
):
    row = media_row(db, key, candidate_id)
    if row["status"] == "uploading":
        raise HTTPException(409, "Recording is incomplete")
    data = recording_bytes(row)
    headers = {"Cache-Control": "no-store", "Accept-Ranges": "bytes"}
    range_value = request.headers.get("range")
    if range_value:
        import re

        match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_value)
        if not match:
            raise HTTPException(416, "Invalid media range")
        start = int(match[1])
        end = min(len(data) - 1, int(match[2]) if match[2] else len(data) - 1)
        if start > end or start >= len(data):
            raise HTTPException(416, "Media range unavailable")
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
        return Response(
            data[start : end + 1],
            status_code=206,
            media_type=row["mime"],
            headers=headers,
        )
    return Response(data, media_type=row["mime"], headers=headers)


@router.post("/{key}/transcribe")
def transcribe(key: UUID, candidate_id=Depends(candidate_identity), db=Depends(get_db)):
    row = media_row(db, key, candidate_id, True)
    if row["status"] not in ("stored", "queued", "transcribed"):
        raise HTTPException(
            409, "Recording cannot be queued again without reconciliation"
        )
    if not os.getenv("TRANSCRIPTION_GATEWAY_URL"):
        raise HTTPException(503, "Transcription integration is not configured")
    if row["status"] == "stored":
        db.execute(media.update().where(media.c.id == key).values(status="queued"))
    return public(media_row(db, key, candidate_id))


def process_once(factory=None, client=None):
    if client is None and os.getenv("TRANSCRIPTION_ENABLED", "false").lower() != "true":
        return False
    factory = factory or get_session_factory()
    with factory.begin() as db:
        stmt = (
            sa.select(media)
            .where(
                media.c.status == "queued",
                media.c.deleted_at.is_(None),
                media.c.expires_at > t.now(),
            )
            .order_by(media.c.created_at)
            .limit(1)
        )
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        found = db.execute(stmt).mappings().first()
        if not found:
            return False
        changed = db.execute(
            media.update()
            .where(media.c.id == found["id"], media.c.status == "queued")
            .values(status="transcribing", claimed_at=t.now())
        )
        if changed.rowcount != 1:
            return False
        row = dict(found)
    status = "reconciliation"
    transcript = None
    try:
        endpoint = os.environ["TRANSCRIPTION_GATEWAY_URL"]
        url = urlsplit(endpoint)
        if url.scheme != "https" or not url.hostname or url.username:
            raise ValueError("Invalid gateway")
        headers = {
            "Authorization": "Bearer " + os.environ["TRANSCRIPTION_GATEWAY_TOKEN"],
            "Idempotency-Key": str(row["id"]),
        }

        def execute(transport):
            with transport.stream(
                "POST",
                endpoint,
                headers=headers,
                files={
                    "recording": ("interview.webm", recording_bytes(row), row["mime"])
                },
                follow_redirects=False,
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 300000:
                        raise ValueError("Transcription response exceeds limit")
                import json

                text = json.loads(raw).get("transcript")
            if not isinstance(text, str) or not 0 < len(text) <= 50000:
                raise ValueError("Invalid transcript")
            return text

        if client:
            transcript = execute(client)
        else:
            with httpx.Client(timeout=120, trust_env=False) as transport:
                transcript = execute(transport)
        status = "transcribed"
    except Exception:
        logging.getLogger(__name__).error(
            "Transcription requires operator reconciliation"
        )
    with factory.begin() as db:
        db.execute(
            media.update()
            .where(
                media.c.id == row["id"],
                media.c.status == "transcribing",
                media.c.deleted_at.is_(None),
            )
            .values(status=status, transcript=seal_text(transcript))
        )
    return True


def expire(factory):
    with factory.begin() as db:
        rows = (
            db.execute(
                sa.select(media).where(
                    sa.or_(
                        media.c.expires_at <= t.now(),
                        sa.and_(
                            media.c.status == "uploading",
                            media.c.created_at < t.now() - timedelta(minutes=30),
                        ),
                    ),
                    media.c.deleted_at.is_(None),
                    media.c.status.not_in(("transcribing", "reconciliation")),
                )
            )
            .mappings()
            .all()
        )
        for row in rows:
            for chunk in row["chunks"]:
                target = path(row["id"], chunk["index"])
                target.unlink(missing_ok=True)
            # A process can stop after writing a chunk but before its DB commit.
            # Remove only our generated file names inside this expired UUID path.
            import re

            directory = path(row["id"], 0).parent
            if directory.is_dir():
                for target in directory.iterdir():
                    if (
                        re.fullmatch(
                            r"(?:\d{1,3}\.enc|[0-9a-f-]{36}\.tmp)", target.name
                        )
                        and target.resolve().is_relative_to(root())
                        and target.is_file()
                    ):
                        target.unlink(missing_ok=True)
            db.execute(
                media.update()
                .where(media.c.id == row["id"])
                .values(
                    deleted_at=t.now(), chunks=[], transcript=None, status="expired"
                )
            )
            db.execute(
                t.event_log.insert().values(
                    journey_id=row["journey_id"],
                    event_type="recording.expired",
                    actor="retention-worker",
                    payload={"media_id": str(row["id"])},
                )
            )
    return len(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    while True:
        try:
            expire(get_session_factory())
            from backend.governance.privacy import expire_private_events

            expire_private_events(get_session_factory())
            worked = process_once()
        except Exception:
            logging.getLogger(__name__).error("Media worker needs operator attention")
            worked = False
        if args.once:
            return
        if not worked:
            time.sleep(5)


if __name__ == "__main__":
    main()
