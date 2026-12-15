"""Governed embedding gateway and cached cosine/rules ranking."""

import hashlib
import json
import math
import os
from urllib.parse import urlsplit
from uuid import uuid4
import httpx
import sqlalchemy as sa
from fastapi import HTTPException
from db import schema_v1 as t
from db.schema_v9 import embedding, embedding_run, policy


def configured(db):
    return db.scalar(sa.select(policy.c.value).where(policy.c.key == "embedding")) or {
        "enabled": False
    }


def vectors(value, count):
    if not isinstance(value, list) or len(value) != count:
        raise ValueError("Invalid embedding count")
    dimension = None
    for vector in value:
        if (
            not isinstance(vector, list)
            or not 2 <= len(vector) <= 4096
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)
        ):
            raise ValueError("Invalid embedding vector")
        dimension = dimension or len(vector)
        if len(vector) != dimension or sum(v * v for v in vector) <= 0:
            raise ValueError("Invalid embedding dimension or norm")
    return value


def generate(db, data, client=None):
    config = configured(db)
    url = urlsplit(config.get("endpoint", ""))
    model = config.get("model")
    if (
        not config.get("enabled")
        or data.get("model") != model
        or url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
    ):
        raise HTTPException(503, "Embedding policy is disabled or invalid")
    token = os.getenv("EMBEDDING_GATEWAY_TOKEN", "")
    if not token:
        raise HTTPException(503, "Embedding credential is not configured")
    texts = data.get("texts")
    if (
        not isinstance(texts, list)
        or not 1 <= len(texts) <= 51
        or any(not isinstance(v, str) or not 0 < len(v) <= 12000 for v in texts)
    ):
        raise HTTPException(422, "Embedding batch must contain 1 to 51 bounded texts")
    digest = hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    status = "uncertain"

    def execute(transport):
        with transport.stream(
            "POST",
            config["endpoint"],
            json={"model": model, "texts": texts},
            headers={"Authorization": "Bearer " + token, "Idempotency-Key": digest},
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > 4 * 1024 * 1024:
                    raise ValueError("Embedding response too large")
                body.extend(chunk)
        result = json.loads(body)
        if result.get("model") != model:
            raise ValueError("Unexpected embedding model")
        return vectors(result.get("vectors"), len(texts))

    try:
        if client:
            result = execute(client)
        else:
            with httpx.Client(timeout=30, trust_env=False) as transport:
                result = execute(transport)
        status = "success"
    except Exception:
        raise HTTPException(
            502, "Embedding execution failed; inspect receipt before retrying"
        ) from None
    finally:
        db.execute(
            embedding_run.insert().values(
                id=uuid4(),
                model=model,
                input_hash=digest,
                batch_size=len(texts),
                status=status,
            )
        )
        db.commit()
    return {"output": {"vectors": result}, "model": model}


def cosine(a, b):
    if len(a) != len(b):
        raise ValueError("Embedding dimensions differ")
    return max(
        -1,
        min(
            1,
            sum(x * y for x, y in zip(a, b))
            / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b)),
        ),
    )


def rank(service, items, config):
    from db.schema_v8 import role_profile

    profile = (
        service.db.execute(
            sa.select(role_profile).where(
                role_profile.c.role_id == service.j["target_role_id"]
            )
        )
        .mappings()
        .first()
    )
    role = service.one(t.role, t.role.c.id == service.j["target_role_id"])
    candidate_text = (
        role["name"]
        + "\n"
        + (profile["jd_text"] if profile else "")
        + "\nSkills: "
        + ", ".join(service.role_skills(role["id"]))
    )
    inputs = [(f"candidate:{service.j['id']}", candidate_text[:12000])] + [
        (
            "job:" + str(job["id"]),
            f"{job['title']}\n{job['company']}\nSkills: {', '.join(job['skills'] or [])}",
        )
        for job, _, _, _ in items
    ]
    cached = {}
    missing = []
    for key, text in inputs:
        digest = hashlib.sha256(text.encode()).hexdigest()
        row = (
            service.db.execute(
                sa.select(embedding).where(
                    embedding.c.key == key,
                    embedding.c.content_hash == digest,
                    embedding.c.model == config["model"],
                )
            )
            .mappings()
            .first()
        )
        if row:
            cached[key] = row["vector"]
        else:
            missing.append((key, text, digest))
    if missing:
        if service.generate is None:
            raise HTTPException(
                503, "Semantic ranking requires the integrated event worker"
            )
        result = service.generate(
            "EMBED", {"model": config["model"], "texts": [r[1] for r in missing]}
        )
        values = vectors(result["output"]["vectors"], len(missing))
        for (key, _, digest), vector in zip(missing, values):
            existing = service.db.scalar(
                sa.select(embedding.c.key).where(embedding.c.key == key)
            )
            data = dict(model=config["model"], content_hash=digest, vector=vector)
            service.db.execute(
                embedding.update().where(embedding.c.key == key).values(**data)
                if existing
                else embedding.insert().values(key=key, **data)
            )
            cached[key] = vector
    reference = cached[inputs[0][0]]
    weight = float(config.get("semantic_weight", 0.3))
    ranked = []
    from decimal import Decimal

    for job, score, reason, gaps in items:
        similarity = max(0, cosine(reference, cached["job:" + str(job["id"])]))
        combined = Decimal(
            str((1 - weight) * float(score) + weight * 100 * similarity)
        ).quantize(Decimal(".001"))
        ranked.append(
            (job, combined, reason + f"; semantic relevance {similarity:.2f}", gaps)
        )
    return sorted(ranked, key=lambda r: (-r[1], str(r[0]["id"])))[:10]
