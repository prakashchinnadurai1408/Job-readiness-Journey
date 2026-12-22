"""Stages run by an external assessment engine (e.g. PluginLive) instead of this app.

EXTERNAL_STAGES is a comma-separated subset of {"psychometric", "jd", "interview"}. For those stages the
engine assigns and scores the assessments and reports results through the signed
/integrations callbacks; this app neither serves its own papers nor generates interviews. With "psychometric", the
engine's Behaviour assessment replaces the in-app psychometric sitting (psychometric.submitted).
"""
import os

ALLOWED = {"psychometric", "jd", "interview"}


def external_stages() -> set[str]:
    raw = os.getenv("EXTERNAL_STAGES", "")
    stages = {s.strip().lower() for s in raw.split(",") if s.strip()}
    unknown = stages - ALLOWED
    if unknown:
        raise ValueError(f"Unknown EXTERNAL_STAGES value(s): {sorted(unknown)}")
    return stages


def is_external(stage: str) -> bool:
    return stage in external_stages()
