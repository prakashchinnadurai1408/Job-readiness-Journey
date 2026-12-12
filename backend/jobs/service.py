"""Licensed push adapter: atomic upserts, durable replay and minimal audit."""
import json
import os
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from db import schema_v1 as t
from db.schema_v3 import automation_receipt
from db.schema_v5 import job_detail


def license_reference(source):
    try:
        licenses = json.loads(os.environ.get("JOB_FEED_LICENSES_JSON", "{}"))
        if not isinstance(licenses, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or not v.strip()
                or len(v) > 200 for k, v in licenses.items()):
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(503, "Job feed licensing is not configured") from None
    if source not in licenses:
        raise HTTPException(403, "Job feed source is not licensed")
    return licenses[source]


def ingest(db, feed, request_id, request_hash, license_ref):
    """Receipt, postings, details and audit commit or roll back as a unit."""
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    with db.begin():
        claimed = db.execute(insert(automation_receipt).values(
            request_id=request_id, request_hash=request_hash).on_conflict_do_nothing(
                index_elements=["request_id"]))
        receipt = db.execute(sa.select(automation_receipt).where(
            automation_receipt.c.request_id == request_id)).mappings().one()
        if receipt["request_hash"] != request_hash:
            raise HTTPException(409, "Request ID already used for different content")
        if not claimed.rowcount:
            if receipt["response"] is None:
                raise HTTPException(409, "Request requires reconciliation")
            return receipt["response"]
        created = updated = 0
        for posting in feed.postings:
            values = posting.model_dump()
            detail = {key: values.pop(key) for key in job_detail.c.keys() if key != "job_id"}
            existing = db.scalar(sa.select(t.job_posting.c.id).where(
                t.job_posting.c.source == feed.source,
                t.job_posting.c.external_id == posting.external_id))
            created += existing is None
            updated += existing is not None
            statement = insert(t.job_posting).values(id=uuid4(), source=feed.source, **values)
            job_id = db.scalar(statement.on_conflict_do_update(
                index_elements=["source", "external_id"],
                set_={key: getattr(statement.excluded, key) for key in values}
            ).returning(t.job_posting.c.id))
            statement = insert(job_detail).values(job_id=job_id, **detail)
            db.execute(statement.on_conflict_do_update(
                index_elements=["job_id"], set_=detail))
        result = {"source": feed.source, "created": created, "updated": updated,
                  "total": len(feed.postings)}
        db.execute(t.event_log.insert().values(
            event_type="jobs.ingested", actor="licensed-feed", journey_id=None,
            payload={**result, "license_reference": license_ref}))
        db.execute(automation_receipt.update().where(
            automation_receipt.c.request_id == request_id).values(status_code=200, response=result))
    return result
