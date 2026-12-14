"""Allowlisted AI input shapes; never send candidate identity to providers."""

from typing import Annotated
from pydantic import Field, model_validator
from backend.ai.contracts import Contract, Score, Text

Items = Annotated[list[Text], Field(max_length=100)]


class RoleInput(Contract):
    role_id: Text
    title: Text
    skills: Items
    computed_fit: Score | None = None


class RolesInput(Contract):
    traits: dict[str, Score]
    aptitude: dict[str, Score]
    interests: Items
    roles: Annotated[list[RoleInput], Field(min_length=3, max_length=100)]


class ModuleInput(Contract):
    module_id: Text
    title: Text
    skill_id: Text
    hours: Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)]


class PlanInput(Contract):
    modules: Annotated[list[ModuleInput], Field(min_length=1, max_length=100)]
    skill_scores: dict[str, Score]
    target_hours: Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)]

    @model_validator(mode="after")
    def known_skills(self):
        if any(m.skill_id not in self.skill_scores for m in self.modules):
            raise ValueError("Each module requires a skill score")
        return self


class QuestionsInput(Contract):
    role: Text
    skills: Items
    previous_questions: Annotated[list[Text], Field(max_length=1000)] = []


class FeedbackInput(Contract):
    transcript: Annotated[str, Field(min_length=1, max_length=50000)]
    rubric_context: Text


class ApproachInput(Contract):
    readiness: Score
    skill_gaps: dict[str, Score]
    context: Text


class JobInput(Contract):
    job_id: Text
    title: Text
    skills: Items
    description: Text


class JobsInput(Contract):
    role: Text
    skills: Items
    jobs: Annotated[list[JobInput], Field(max_length=50)]


INPUTS = {
    "P1": RolesInput,
    "P2": PlanInput,
    "P3": QuestionsInput,
    "P4": FeedbackInput,
    "P5": ApproachInput,
    "P6": JobsInput,
}


def validate_input(prompt_id: str, data: dict) -> dict:
    value = INPUTS[prompt_id].model_validate(data).model_dump()
    collection, key = {
        "P1": ("roles", "role_id"),
        "P2": ("modules", "module_id"),
        "P6": ("jobs", "job_id"),
    }.get(prompt_id, (None, None))
    if collection:
        ids = [item[key] for item in value[collection]]
        if len(ids) != len(set(ids)):
            raise ValueError("Catalogue IDs must be unique")
    return value
