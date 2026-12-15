"""Deterministic catalogue matching and canonical in-app dispatch.

Only curated/licensed postings already ingested into job_posting are considered.
No network scraping or claims of email/WhatsApp delivery are made here.
"""

from datetime import timedelta, timezone
from decimal import Decimal
import re
from urllib.parse import urlsplit

import sqlalchemy as sa

from db import schema_v1 as t
from db.schema_v5 import candidate_preference, job_detail
from db.schema_v8 import job_rank_selection


def normalized(value):
    return " ".join(re.findall(r"\w+", (value or "").casefold()))


def normalized_skill(value):
    """Keep technical punctuation; only fold case, whitespace and known aliases."""
    name = " ".join(value.casefold().split())
    return {"c sharp": "c#", "c plus plus": "c++"}.get(name, name)


def identity(job):
    """Conservative cross-portal identity, independent of portal tracking URLs."""
    return (
        normalized(job["company"]),
        " ".join(job["title"].casefold().split()),
        normalized(job["location"]),
    )


def ranked(service, limit=10):
    db, journey = service.db, service.j
    role = service.one(t.role, t.role.c.id == journey["target_role_id"])
    candidate = service.one(t.candidate, t.candidate.c.id == journey["candidate_id"])
    from backend.governance.privacy import reveal

    candidate = reveal(db, candidate)
    skills = db.execute(
        sa.select(t.skill.c.name, t.role_skill.c.weight)
        .join(t.role_skill, t.role_skill.c.skill_id == t.skill.c.id)
        .where(t.role_skill.c.role_id == role["id"])
    ).all()
    weights = {}
    for name, weight in skills:
        key = normalized_skill(name)
        weights[key] = weights.get(key, Decimal(0)) + Decimal(weight)
    total = sum(weights.values(), Decimal(0))
    preference = (
        db.execute(
            sa.select(candidate_preference).where(
                candidate_preference.c.candidate_id == candidate["id"]
            )
        )
        .mappings()
        .first()
    )
    details = {r["job_id"]: r for r in db.execute(sa.select(job_detail)).mappings()}
    ranked_jobs = []
    from db.schema_v9 import job_feedback

    feedback = {
        str(r.job_id): r.relevant
        for r in db.execute(
            sa.select(job_feedback).where(
                job_feedback.c.candidate_id == candidate["id"]
            )
        )
    }
    for job in db.execute(sa.select(t.job_posting)).mappings():
        if feedback.get(str(job["id"])) is False:
            continue
        detail = details.get(job["id"])
        now = t.now()
        if job["posted_at"] and job["posted_at"] < now.date() - timedelta(days=30):
            continue
        if detail:
            expiry = detail["expires_at"]
            if expiry and expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if not detail["active"] or (expiry and expiry <= now):
                continue
        if preference:
            if preference["preferred_locations"] and normalized(
                job["location"]
            ) not in {normalized(v) for v in preference["preferred_locations"]}:
                continue
            # Unknown required eligibility is excluded instead of inventing a match.
            if detail and preference["experience_months"] is not None:
                exp = preference["experience_months"]
                if (
                    detail["min_experience_months"] is not None
                    and exp < detail["min_experience_months"]
                ) or (
                    detail["max_experience_months"] is not None
                    and exp > detail["max_experience_months"]
                ):
                    continue
            elif detail and detail["min_experience_months"]:
                continue
            if preference["employment_types"] and (
                not detail
                or detail["employment_type"] not in preference["employment_types"]
            ):
                continue
            if preference["minimum_salary"] is not None and (
                not detail
                or detail["currency"] != preference["currency"]
                or detail["salary_max"] is None
                or detail["salary_max"] < preference["minimum_salary"]
            ):
                continue
        # Exclude unusable links rather than dispatching unsafe catalogue content.
        try:
            url = urlsplit(job["url"])
            if url.scheme not in ("http", "https") or not url.hostname or url.username:
                continue
            url.port  # Validate malformed ports without following catalogue URLs.
        except ValueError:
            continue
        supplied = job["skills"] or []
        if not isinstance(supplied, list) or not all(
            isinstance(s, str) for s in supplied
        ):
            continue
        matched = set(weights) & {normalized_skill(s) for s in supplied}
        role_match = normalized(role["name"]) in normalized(job["title"])
        if not role_match and not matched:
            continue
        skill_pct = (
            sum((weights[s] for s in matched), Decimal(0)) / total
            if total
            else Decimal(0)
        )
        local = bool(normalized(candidate["location"])) and normalized(
            candidate["location"]
        ) == normalized(job["location"])
        score = (50 * skill_pct + 40 * int(role_match) + 10 * int(local)).quantize(
            Decimal("0.001")
        )
        reasons = [f"{len(matched)} of {len(weights)} role skills"]
        if role_match:
            reasons.append("target role title")
        if local:
            reasons.append("candidate location")
        if preference:
            reasons.append("saved preferences checked")
        if feedback.get(str(job["id"])) is True:
            score = min(Decimal(100), score + 5)
            reasons.append("candidate marked relevant")
        ranked_jobs.append(
            (job, score, "; ".join(reasons), sorted(set(weights) - matched))
        )
    ranked_jobs.sort(key=lambda item: (-item[1], str(item[0]["id"])))
    unique, seen = [], set()
    for item in ranked_jobs:
        key = identity(item[0])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique[:limit]


def match(service, external=None):
    from backend.governance.semantic import configured, rank

    config = configured(service.db)
    jobs = ranked(service, 50 if external is not None or config.get("enabled") else 10)
    if external is None and config.get("enabled") and jobs:
        jobs = rank(service, jobs, config)
    if external is not None:
        from backend.automation.service import (
            require,
            identifier,
            score as checked_score,
        )

        require(
            isinstance(external, list) and len(external) <= 10,
            "Expected at most ten ranked jobs",
            422,
        )
        eligible = {str(row[0]["id"]): row for row in jobs}
        selected = []
        seen = set()
        for value in external:
            require(
                isinstance(value, dict) and set(value) == {"job_id", "score", "reason"},
                "Invalid ranked job",
                422,
            )
            key = str(identifier(value["job_id"]))
            require(
                key in eligible and key not in seen,
                "Ranked job is ineligible or duplicated",
                422,
            )
            seen.add(key)
            require(
                isinstance(value["reason"], str) and 0 < len(value["reason"]) <= 4000,
                "Expected match reason",
                422,
            )
            job, _, _, gaps = eligible[key]
            selected.append((job, checked_score(value["score"]), value["reason"], gaps))
        require(
            [r[1] for r in selected] == sorted((r[1] for r in selected), reverse=True),
            "Ranks must be descending",
            422,
        )
        jobs = selected
    results = []
    for job, score, reason, gaps in jobs:
        existing = service.db.execute(
            sa.select(t.job_match.c.id).where(
                t.job_match.c.candidate_id == service.j["candidate_id"],
                t.job_match.c.job_id == job["id"],
            )
        ).scalar_one_or_none()
        values = dict(score=score, reason=reason, gaps=gaps)
        if existing:
            service.db.execute(
                t.job_match.update()
                .where(t.job_match.c.id == existing)
                .values(**values)
            )
            match_id = existing
        else:
            match_id = service.add(
                t.job_match,
                candidate_id=service.j["candidate_id"],
                job_id=job["id"],
                **values,
            )
        results.append(
            {
                "match_id": str(match_id),
                "job_id": str(job["id"]),
                "score": float(score),
                "reason": reason,
                "gaps": gaps,
            }
        )
    existing = service.db.scalar(
        sa.select(job_rank_selection.c.candidate_id).where(
            job_rank_selection.c.candidate_id == service.j["candidate_id"]
        )
    )
    values = dict(job_ids=[r["job_id"] for r in results], selected_at=t.now())
    service.db.execute(
        job_rank_selection.update()
        .where(job_rank_selection.c.candidate_id == existing)
        .values(**values)
        if existing
        else job_rank_selection.insert().values(
            candidate_id=service.j["candidate_id"], **values
        )
    )
    return {"status": "completed", "matches": results}


def dispatch(service):
    now = t.now()
    week = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    delivered = (
        service.db.execute(
            sa.select(t.job_posting)
            .join(t.job_match, t.job_match.c.job_id == t.job_posting.c.id)
            .join(t.job_delivery, t.job_delivery.c.match_id == t.job_match.c.id)
            .where(
                t.job_match.c.candidate_id == service.j["candidate_id"],
                t.job_delivery.c.channel == "in_app",
                t.job_delivery.c.sent_at >= week,
            )
        )
        .mappings()
        .all()
    )
    seen = {identity(job) for job in delivered}
    remaining = max(0, 10 - len(delivered))
    deliveries = []
    # Recheck live eligibility while preserving the approved persisted ranking.
    eligible = {row[0]["id"]: row[0] for row in ranked(service, 50)}
    selection = service.db.scalar(
        sa.select(job_rank_selection.c.job_ids).where(
            job_rank_selection.c.candidate_id == service.j["candidate_id"]
        )
    )
    ordered = (
        service.db.execute(
            sa.select(t.job_match.c.job_id)
            .where(t.job_match.c.candidate_id == service.j["candidate_id"])
            .order_by(t.job_match.c.score.desc(), t.job_match.c.job_id)
        )
        .scalars()
        .all()
    )
    if selection is not None:
        from uuid import UUID

        ordered = [UUID(key) for key in selection]
    for job_id in ordered:
        if job_id not in eligible:
            continue
        job = eligible[job_id]
        if remaining == 0:
            break
        if identity(job) in seen:
            continue
        match_id = service.db.execute(
            sa.select(t.job_match.c.id).where(
                t.job_match.c.candidate_id == service.j["candidate_id"],
                t.job_match.c.job_id == job["id"],
            )
        ).scalar_one_or_none()
        if match_id is None:
            continue
        delivery_id = service.add(
            t.job_delivery, match_id=match_id, channel="in_app", sent_at=now
        )
        deliveries.append(str(delivery_id))
        seen.add(identity(job))
        remaining -= 1
    if deliveries:
        from backend.governance.delivery import queue_candidate
        from uuid import UUID

        rows = service.db.execute(
            sa.select(
                t.job_match.c.id,
                t.job_posting.c.title,
                t.job_posting.c.company,
                t.job_posting.c.url,
                t.job_match.c.reason,
            )
            .select_from(t.job_delivery.join(t.job_match).join(t.job_posting))
            .where(t.job_delivery.c.id.in_([UUID(key) for key in deliveries]))
        ).all()
        text = "Your matched jobs:\n\n" + "\n\n".join(
            f"{r.title} — {r.company}\n{r.reason}\n{r.url}" for r in rows
        )
        queue_candidate(
            service.db,
            service.j["candidate_id"],
            service.j["id"],
            text,
            "jobs:" + ":".join(deliveries),
            "jobs",
            {"match_ids": [str(r.id) for r in rows]},
        )
    return {"status": "completed", "channel": "in_app", "delivery_ids": deliveries}
