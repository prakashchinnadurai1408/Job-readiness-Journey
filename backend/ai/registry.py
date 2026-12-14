"""Only packaged, explicitly registered prompt versions may be executed."""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from backend.ai.contracts import OUTPUTS, Contract


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    instruction: str
    output: type[Contract]


@lru_cache(maxsize=6)
def get_prompt(prompt_id: str) -> Prompt:
    if prompt_id not in OUTPUTS:
        raise ValueError("Unknown prompt ID")
    version = "2" if prompt_id == "P1" else "1"
    data = json.loads(
        (Path(__file__).parent / "prompts" / f"{prompt_id}.v{version}.json").read_text()
    )
    if data["id"] != prompt_id or data["version"] != version:
        raise RuntimeError("Prompt registry metadata mismatch")
    return Prompt(prompt_id, data["version"], data["instruction"], OUTPUTS[prompt_id])
