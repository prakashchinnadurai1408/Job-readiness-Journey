"""Execute one prompt, retry invalid output once, persist a safe per-attempt audit."""

import hashlib
import json
from time import perf_counter
from uuid import uuid4

from sqlalchemy.orm import Session

from backend.ai.client import Client, ProviderError
from backend.ai.configuration import ClientChain
from backend.ai.inputs import validate_input
from backend.ai.registry import get_prompt
from backend.ai.validation import validate_output
from db.schema_v1 import ai_run
from backend.governance.crypto import seal_json


class AIExecutionError(Exception):
    def __init__(self, run_ids):
        super().__init__("AI execution failed; route to WF-14 for human review")
        self.run_ids = run_ids


class AIService:
    def __init__(self, db: Session, client: Client | ClientChain):
        self.db, self.client = db, client

    def execute(
        self, prompt_id: str, data: dict, workflow: str | None = None, journey_id=None
    ) -> dict:
        prompt = get_prompt(prompt_id)
        data = validate_input(prompt_id, data)
        canonical = json.dumps(
            data, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        input_hash = hashlib.sha256(canonical.encode()).hexdigest()
        run_ids = []
        clients = (
            (self.client.primary, self.client.fallback)
            if isinstance(self.client, ClientChain)
            else (self.client,)
        )
        for provider_index, client in enumerate(clients):
            for attempt in range(2):
                started = perf_counter()
                result, output, error = None, None, None
                try:
                    result = client.complete(prompt, data, retry=bool(attempt))
                except ProviderError:
                    error = "provider_error"
                if result is not None:
                    try:
                        output = prompt.output.model_validate_json(
                            result.text
                        ).model_dump()
                        validate_output(prompt_id, output, data)
                    except ValueError:
                        output, error = None, "invalid_output"
                terminal = bool(attempt) or error == "provider_error"
                route = (
                    ("fallback" if provider_index + 1 < len(clients) else "WF-14")
                    if terminal
                    else "retry"
                )
                run_id = uuid4()
                # Never persist failed raw text, credentials or input payloads.
                audit = (
                    output
                    if error is None
                    else {"error": error, "attempt": attempt + 1, "route": route}
                )
                self.db.execute(
                    ai_run.insert().values(
                        id=run_id,
                        workflow=workflow,
                        prompt_id=prompt.id,
                        prompt_version=prompt.version,
                        model=result.model if error is None else client.model,
                        input_hash=input_hash,
                        output=seal_json(audit),
                        latency_ms=max(0, round((perf_counter() - started) * 1000)),
                        input_tokens=result.input_tokens if result else 0,
                        output_tokens=result.output_tokens if result else 0,
                    )
                )
                # Dedicated AI session: preserve evidence even when execution fails.
                if journey_id is not None:
                    from db.schema_v9 import private_run_scope

                    self.db.execute(
                        private_run_scope.insert().values(
                            run_id=run_id, journey_id=journey_id
                        )
                    )
                self.db.commit()
                run_ids.append(str(run_id))
                if error is None:
                    return {
                        "run_id": str(run_id),
                        "run_ids": run_ids,
                        "prompt_id": prompt.id,
                        "prompt_version": prompt.version,
                        "output": output,
                    }
                if error == "provider_error":
                    break  # Never retry an ambiguous transport failure on the same provider.
        raise AIExecutionError(run_ids)
