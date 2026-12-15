"""Opt-in outbox with durable claims, bounded retries and no ambiguous re-send."""

import argparse
from datetime import timedelta
from email.message import EmailMessage
import logging
import os
import smtplib
import ssl
import time
from urllib.parse import urlsplit
from uuid import uuid4
import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from backend.app.core import get_session_factory
from backend.governance.crypto import seal_json, open_json, open_text
from backend.governance.privacy import reveal
from db import schema_v1 as t
from db.schema_v8 import account
from db.schema_v9 import outbox, preference, account_private

logger = logging.getLogger(__name__)


class NotConfigured(Exception):
    pass


class Rejected(Exception):
    pass


class Retryable(Exception):
    pass


def insert_once(db, **values):
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    values["payload"] = seal_json(values["payload"])
    db.execute(
        insert(outbox)
        .values(id=uuid4(), created_at=t.now(), **values)
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
    )


def queue_candidate(db, candidate_id, journey_id, text, key, kind="state", extra=None):
    pref = (
        db.execute(
            sa.select(preference).where(preference.c.candidate_id == candidate_id)
        )
        .mappings()
        .first()
    )
    if not pref:
        return
    for channel in ("email", "whatsapp"):
        if pref[channel]:
            insert_once(
                db,
                candidate_id=candidate_id,
                journey_id=journey_id,
                channel=channel,
                kind=kind,
                dedupe_key=f"{key}:{channel}",
                status="pending",
                attempts=0,
                available_at=t.now(),
                payload=dict(
                    subject="Your Job Readiness Journey", text=text, **(extra or {})
                ),
            )


def schedule_reports(factory):
    now = t.now()
    week = (now.date() - timedelta(days=now.weekday())).isoformat()
    with factory.begin() as db:
        users = db.execute(
            sa.select(account.c.id, account.c.institution_id)
            .join(account_private)
            .where(
                account.c.role == "tpo",
                account.c.active.is_(True),
                account_private.c.weekly_reports.is_(True),
            )
        ).all()
        for user in users:
            insert_once(
                db,
                account_id=user.id,
                journey_id=None,
                candidate_id=None,
                channel="email",
                kind="weekly_report",
                dedupe_key=f"weekly:{week}:{user.id}",
                status="pending",
                attempts=0,
                available_at=now,
                payload=dict(
                    subject=f"Weekly readiness report — {week}",
                    text="Your institution's weekly readiness report is attached.",
                    institution_id=str(user.institution_id),
                    week=week,
                ),
            )
    return len(users)


def claim(factory):
    with factory.begin() as db:
        stmt = (
            sa.select(outbox)
            .where(outbox.c.status == "pending", outbox.c.available_at <= t.now())
            .order_by(outbox.c.created_at, outbox.c.id)
            .limit(1)
        )
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        row = db.execute(stmt).mappings().first()
        if not row:
            return None
        changed = db.execute(
            outbox.update()
            .where(outbox.c.id == row["id"], outbox.c.status == "pending")
            .values(
                status="processing", claimed_at=t.now(), attempts=outbox.c.attempts + 1
            )
        )
        if changed.rowcount != 1:
            return None
        return dict(
            row, attempts=row["attempts"] + 1, payload=open_json(row["payload"])
        )


def recipient(factory, row):
    with factory() as db:
        if row["candidate_id"]:
            if row["kind"] == "jobs" and row["journey_id"]:
                from backend.governance.reviews import held

                state = db.scalar(
                    sa.select(t.journey.c.state).where(
                        t.journey.c.id == row["journey_id"]
                    )
                )
                if state not in ("ROLE_FIT", "JOB_MATCHING") or held(
                    db, row["journey_id"]
                ):
                    raise Rejected("readiness_held")
            pref = (
                db.execute(
                    sa.select(preference).where(
                        preference.c.candidate_id == row["candidate_id"]
                    )
                )
                .mappings()
                .first()
            )
            if not pref or not pref[row["channel"]]:
                raise Rejected("opted_out")
            candidate = (
                db.execute(
                    sa.select(t.candidate).where(
                        t.candidate.c.id == row["candidate_id"]
                    )
                )
                .mappings()
                .one()
            )
            candidate = reveal(db, candidate)
            return (
                candidate["email"] if row["channel"] == "email" else candidate["phone"]
            )
        user = (
            db.execute(
                sa.select(account_private)
                .join(account)
                .where(
                    account.c.id == row["account_id"],
                    account.c.active.is_(True),
                    account_private.c.weekly_reports.is_(True),
                )
            )
            .mappings()
            .first()
        )
        if not user:
            raise Rejected("unsubscribed")
        return open_text(user["email_cipher"])


def send(row, to, client=None, attachment=None):
    if not to:
        raise Rejected("missing_contact")
    if row["channel"] == "email":
        host = os.getenv("SMTP_HOST")
        sender = os.getenv("SMTP_FROM")
        if not host or not sender:
            raise NotConfigured
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = to
        msg["Subject"] = row["payload"]["subject"]
        msg["Message-ID"] = f"<{row['id']}@job-readiness>"
        msg.set_content(row["payload"]["text"])
        if attachment:
            msg.add_attachment(
                attachment,
                maintype="application",
                subtype="pdf",
                filename="weekly-readiness.pdf",
            )
        try:
            with smtplib.SMTP(
                host, int(os.getenv("SMTP_PORT", "587")), timeout=20
            ) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                if os.getenv("SMTP_USER"):
                    smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
                refused = smtp.send_message(msg)
                if refused:
                    raise Rejected("recipient_rejected")
            return str(row["id"])
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
            raise Rejected("smtp_rejected") from None
        except (ConnectionRefusedError, smtplib.SMTPConnectError):
            raise Retryable("smtp_connect") from None
    endpoint = os.getenv("WHATSAPP_GATEWAY_URL", "")
    token = os.getenv("WHATSAPP_GATEWAY_TOKEN", "")
    if not endpoint or not token:
        raise NotConfigured
    url = urlsplit(endpoint)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise Rejected("gateway_configuration")
    if not to.startswith("+") or not to[1:].isdigit():
        raise Rejected("phone_format")

    def execute(transport):
        response = transport.post(
            endpoint,
            headers={
                "Authorization": "Bearer " + token,
                "Idempotency-Key": str(row["id"]),
            },
            json={
                "to": to,
                "text": row["payload"]["text"],
                "template": "job_readiness_update",
                "delivery_id": str(row["id"]),
            },
            follow_redirects=False,
        )
        if response.status_code == 429:
            raise Retryable("rate_limited")
        if 400 <= response.status_code < 500:
            raise Rejected("gateway_rejected")
        response.raise_for_status()
        value = response.json()
        if (
            not isinstance(value.get("message_id"), str)
            or not 0 < len(value["message_id"]) <= 250
        ):
            raise ValueError("Uncertain gateway receipt")
        return value["message_id"]

    if client:
        return execute(client)
    with httpx.Client(timeout=20, trust_env=False) as transport:
        return execute(transport)


def run_once(factory=None, sender=None):
    if sender is None and os.getenv("DELIVERY_ENABLED", "false").lower() != "true":
        return False
    factory = factory or get_session_factory()
    row = claim(factory)
    if not row:
        return False
    status = "sent"
    reference = None
    error = None
    available = t.now()
    try:
        to = recipient(factory, row)
        attachment = None
        if row["kind"] == "weekly_report":
            from backend.governance.analytics import cohort, export_pdf
            from uuid import UUID

            with factory() as db:
                attachment = export_pdf(
                    cohort(db, UUID(row["payload"]["institution_id"]))
                )
        reference = (sender or send)(row, to, attachment=attachment)
    except NotConfigured:
        status, error, available = (
            "pending",
            "provider_unconfigured",
            t.now() + timedelta(minutes=5),
        )
    except Retryable:
        status, error = (
            "pending" if row["attempts"] < 5 else "failed"
        ), "retryable_rejection"
        available = t.now() + timedelta(seconds=min(3600, 30 * 2 ** row["attempts"]))
    except Rejected as exc:
        status, error = "cancelled", str(exc)
    except Exception:
        # Timeout/transport uncertainty may mean accepted; never auto-re-send it.
        status, error = "reconciliation", "provider_outcome_uncertain"
    with factory.begin() as db:
        changed = db.execute(
            outbox.update()
            .where(outbox.c.id == row["id"], outbox.c.status == "processing")
            .values(
                status=status,
                provider_reference=reference,
                error_code=error,
                available_at=available,
                sent_at=t.now() if status == "sent" else None,
                attempts=row["attempts"]
                - (1 if error == "provider_unconfigured" else 0),
            )
        )
        if changed.rowcount != 1:
            return True
        db.execute(
            t.event_log.insert().values(
                journey_id=row["journey_id"],
                actor="delivery-worker",
                event_type="delivery." + status,
                payload={
                    "outbox_id": str(row["id"]),
                    "channel": row["channel"],
                    "error_code": error,
                },
            )
        )
        if status == "sent":
            materialize(db, row)
    return True


def materialize(db, row):
    from uuid import UUID

    payload = open_json(row["payload"])
    for match in payload.get("match_ids", []):
        db.execute(
            t.job_delivery.insert().values(
                match_id=UUID(match), channel=row["channel"], sent_at=t.now()
            )
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    scheduled = 0
    while True:
        try:
            if time.monotonic() - scheduled > 60:
                schedule_reports(get_session_factory())
                scheduled = time.monotonic()
            worked = run_once()
        except Exception:
            logger.error("Delivery worker needs operator attention")
            worked = False
        if args.once:
            return
        if not worked:
            time.sleep(5)


if __name__ == "__main__":
    main()
