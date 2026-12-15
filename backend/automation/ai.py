"""Audited generation outside canonical transactions, with durable replay protection."""

import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException

from backend.ai.idempotency import claim, finish
from backend.ai.service import AIExecutionError, AIService
from backend.automation.service import execute_atomic


class GenerationNeeded(Exception):
    def __init__(self, key, prompt, data):
        self.key, self.prompt, self.data = key, prompt, data


def execute_integrated(
    factory, client_factory, request_id, request_hash, workflow, payload
):
    # Separate from input-derived generation keys and direct /ai request claims.
    # This binding survives canonical rollback and spans every generation step.
    key = str(uuid5(NAMESPACE_URL, f"automation-request:{request_id}"))
    with factory() as receipt:
        cached = claim(receipt, key, request_hash, payload.journey_id)
        if cached is not None:
            return cached
        try:
            result = _execute_owned(
                factory, client_factory, request_id, request_hash, workflow, payload
            )
        except HTTPException as exc:
            finish(receipt, key, exc.status_code, {"detail": exc.detail})
            raise
        # Unexpected failures deliberately leave an unresolved, fail-closed claim.
        finish(receipt, key, *result)
        return result


def _execute_owned(
    factory, client_factory, request_id, request_hash, workflow, payload
):
    prepared = {}

    def generate(prompt, data):
        canonical = json.dumps(
            data, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        key = str(
            uuid5(
                NAMESPACE_URL,
                f"journey-ai:{payload.journey_id}:{workflow}:{prompt}:{digest}",
            )
        )
        if key not in prepared:
            raise GenerationNeeded(key, prompt, data)
        return prepared[key]

    while True:
        try:
            with factory() as db:
                return execute_atomic(
                    db, request_id, request_hash, workflow, payload, generate
                )
        except GenerationNeeded as needed:
            # execute_atomic has rolled back its claim and all provisional effects.
            # Re-entering it revalidates state under lock, or returns the receipt.
            with factory() as audit:
                cached = claim(audit, needed.key, needed.key, payload.journey_id)
                if cached is None:
                    try:
                        if needed.prompt == "EMBED":
                            from backend.governance.semantic import (
                                generate as generate_embeddings,
                            )

                            result = generate_embeddings(audit, needed.data)
                        else:
                            result = AIService(audit, client_factory()).execute(
                                needed.prompt,
                                needed.data,
                                workflow,
                                journey_id=payload.journey_id,
                            )
                        cached = (200, result)
                    except AIExecutionError as exc:
                        cached = (502, {"route": "WF-14", "run_ids": exc.run_ids})
                    except HTTPException as exc:
                        cached = (exc.status_code, {"message": exc.detail})
                    except ValueError:
                        cached = (422, {"message": "Invalid AI input"})
                    finish(audit, needed.key, *cached)
                status, result = cached
                if status != 200:
                    raise HTTPException(status, result)
                prepared[needed.key] = result
