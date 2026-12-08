"""Execute one prompt, retry invalid output once, persist a safe per-attempt audit."""
import hashlib
import json
from time import perf_counter
from uuid import uuid4

from sqlalchemy.orm import Session

from backend.ai.client import Client, ProviderError
from backend.ai.inputs import validate_input
from backend.ai.registry import get_prompt
from backend.ai.validation import validate_output
from db.schema_v1 import ai_run


class AIExecutionError(Exception):
    def __init__(self, run_ids):
        super().__init__("AI execution failed; route to WF-14 for human review")
        self.run_ids = run_ids


class AIService:
    def __init__(self, db: Session, client: Client):
        self.db, self.client = db, client

    def execute(self, prompt_id: str, data: dict, workflow: str | None = None) -> dict:
        prompt = get_prompt(prompt_id)
        data = validate_input(prompt_id, data)
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
        input_hash = hashlib.sha256(canonical.encode()).hexdigest()
        run_ids = []
        for attempt in range(2):
            started = perf_counter()
            result, output, error = None, None, None
            try:
                result = self.client.complete(prompt, data, retry=bool(attempt))
            except ProviderError:
                error = "provider_error"
            if result is not None:
                try:
                    output = prompt.output.model_validate_json(result.text).model_dump()
                    validate_output(prompt_id, output, data)
                except ValueError:
                    output, error = None, "invalid_output"
            run_id = uuid4()
            # Failed raw text and input payloads are intentionally never persisted.
            audit = output if error is None else {"error": error, "attempt": attempt + 1,
                                                     "route": "WF-14" if attempt or error == "provider_error" else "retry"}
            self.db.execute(ai_run.insert().values(
                id=run_id, workflow=workflow, prompt_id=prompt.id,
                prompt_version=prompt.version, model=result.model if result else self.client.model,
                input_hash=input_hash, output=audit,
                latency_ms=max(0, round((perf_counter() - started) * 1000)),
                input_tokens=result.input_tokens if result else 0,
                output_tokens=result.output_tokens if result else 0,
            ))
            # Dedicated AI session: preserve failure evidence even when the HTTP call fails.
            self.db.commit()
            run_ids.append(str(run_id))
            if error is None:
                return {"run_id": str(run_id), "prompt_id": prompt.id,
                        "prompt_version": prompt.version, "output": output}
            if error == "provider_error":
                break  # Do not duplicate billable requests on an ambiguous transport failure.
        raise AIExecutionError(run_ids)
