"""Deterministic catalogue matching and canonical in-app dispatch.

Only curated/licensed postings already ingested into job_posting are considered.
No network scraping or claims of email/WhatsApp delivery are made here.
"""
from datetime import timedelta
from decimal import Decimal
import re
from urllib.parse import urlsplit

import sqlalchemy as sa

from db import schema_v1 as t


def normalized(value):
    return " ".join(re.findall(r"\w+", (value or "").casefold()))


def normalized_skill(value):
    """Keep technical punctuation; only fold case, whitespace and known aliases."""
    name = " ".join(value.casefold().split())
    return {"c sharp": "c#", "c plus plus": "c++"}.get(name, name)


def identity(job):
    """Conservative cross-portal identity, independent of portal tracking URLs."""
    return (normalized(job["company"]), " ".join(job["title"].casefold().split()),
            normalized(job["location"]))


def ranked(service):
    db, journey = service.db, service.j
    role = service.one(t.role, t.role.c.id == journey["target_role_id"])
    candidate = service.one(t.candidate, t.candidate.c.id == journey["candidate_id"])
    skills = db.execute(sa.select(t.skill.c.name, t.role_skill.c.weight).join(
        t.role_skill, t.role_skill.c.skill_id == t.skill.c.id).where(
            t.role_skill.c.role_id == role["id"])).all()
    weights = {}
    for name, weight in skills:
        key = normalized_skill(name)
        weights[key] = weights.get(key, Decimal(0)) + Decimal(weight)
    total = sum(weights.values(), Decimal(0))
    ranked_jobs = []
    for job in db.execute(sa.select(t.job_posting)).mappings():
        # Exclude unusable links rather than dispatching unsafe catalogue content.
        try:
            url = urlsplit(job["url"])
            if url.scheme not in ("http", "https") or not url.hostname or url.username:
                continue
            url.port  # Validate malformed ports without following catalogue URLs.
        except ValueError:
            continue
        supplied = job["skills"] or []
        if not isinstance(supplied, list) or not all(isinstance(s, str) for s in supplied):
            continue
        matched = set(weights) & {normalized_skill(s) for s in supplied}
        role_match = normalized(role["name"]) in normalized(job["title"])
        if not role_match and not matched:
            continue
        skill_pct = sum((weights[s] for s in matched), Decimal(0)) / total if total else Decimal(0)
        local = bool(normalized(candidate["location"])) and normalized(
            candidate["location"]) == normalized(job["location"])
        score = (50 * skill_pct + 40 * int(role_match) + 10 * int(local)).quantize(Decimal("0.001"))
        reasons = [f"{len(matched)} of {len(weights)} role skills"]
        if role_match:
            reasons.append("target role title")
        if local:
            reasons.append("candidate location")
        ranked_jobs.append((job, score, "; ".join(reasons), sorted(set(weights) - matched)))
    ranked_jobs.sort(key=lambda item: (-item[1], str(item[0]["id"])))
    unique, seen = [], set()
    for item in ranked_jobs:
        key = identity(item[0])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique[:10]


def match(service):
    results = []
    for job, score, reason, gaps in ranked(service):
        existing = service.db.execute(sa.select(t.job_match.c.id).where(
            t.job_match.c.candidate_id == service.j["candidate_id"],
            t.job_match.c.job_id == job["id"])).scalar_one_or_none()
        values = dict(score=score, reason=reason, gaps=gaps)
        if existing:
            service.db.execute(t.job_match.update().where(t.job_match.c.id == existing).values(**values))
            match_id = existing
        else:
            match_id = service.add(t.job_match, candidate_id=service.j["candidate_id"],
                                   job_id=job["id"], **values)
        results.append({"match_id": str(match_id), "job_id": str(job["id"]),
                        "score": float(score), "reason": reason, "gaps": gaps})
    return {"status": "completed", "matches": results}


def dispatch(service):
    now = t.now()
    week = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    delivered = service.db.execute(sa.select(t.job_posting).join(
        t.job_match, t.job_match.c.job_id == t.job_posting.c.id).join(
            t.job_delivery, t.job_delivery.c.match_id == t.job_match.c.id).where(
                t.job_match.c.candidate_id == service.j["candidate_id"],
                t.job_delivery.c.channel == "in_app", t.job_delivery.c.sent_at >= week)).mappings().all()
    seen = {identity(job) for job in delivered}
    remaining = max(0, 10 - len(delivered))
    deliveries = []
    # Re-rank at dispatch so stale matches cannot bypass current eligibility.
    for job, _, _, _ in ranked(service):
        if remaining == 0:
            break
        if identity(job) in seen:
            continue
        match_id = service.db.execute(sa.select(t.job_match.c.id).where(
            t.job_match.c.candidate_id == service.j["candidate_id"],
            t.job_match.c.job_id == job["id"])).scalar_one_or_none()
        if match_id is None:
            continue
        delivery_id = service.add(t.job_delivery, match_id=match_id, channel="in_app", sent_at=now)
        deliveries.append(str(delivery_id))
        seen.add(identity(job))
        remaining -= 1
    return {"status": "completed", "channel": "in_app", "delivery_ids": deliveries}
