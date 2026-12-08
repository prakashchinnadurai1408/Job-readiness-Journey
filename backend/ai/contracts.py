"""Strict output contracts. Scores are percentages, not hiring decisions."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Score = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Text = Annotated[str, Field(min_length=1, max_length=4000)]
Three = Annotated[list[Text], Field(min_length=3, max_length=3)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Role(Contract):
    role_id: Text
    fit_pct: Score
    why: Text
    strengths: list[Text]
    watchouts: list[Text]


class Roles(Contract):
    roles: Annotated[list[Role], Field(min_length=3, max_length=3)]


class PlanItem(Contract):
    module_id: Text
    hours: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    week: Annotated[int, Field(ge=1, le=52)]
    reason: Text


class Plan(Contract):
    plan: Annotated[list[PlanItem], Field(min_length=1, max_length=100)]
    total_hours: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    expected_gain_points: Score


class Question(Contract):
    category: Literal["knowledge", "scenario", "STAR", "motivation"]
    question: Text
    ideal_points: Annotated[list[Text], Field(min_length=1)]
    max_time_sec: Annotated[int, Field(ge=1, le=1800)]


class Questions(Contract):
    questions: Annotated[list[Question], Field(min_length=8, max_length=8)]

    @model_validator(mode="after")
    def category_counts(self):
        counts = {key: sum(q.category == key for q in self.questions)
                  for key in ("knowledge", "scenario", "STAR", "motivation")}
        if list(counts.values()) != [3, 2, 2, 1]:
            raise ValueError("Question mix must be 3 knowledge, 2 scenario, 2 STAR, 1 motivation")
        return self


class Dimension(Contract):
    score: Score
    evidence: Annotated[list[Text], Field(min_length=1)]


class Feedback(Contract):
    knowledge: Dimension
    problem_solving: Dimension
    communication: Dimension
    STAR: Dimension
    presence: Dimension
    overall: Score
    strengths: Three
    improvements: Three


class Approach(Contract):
    summary: Text
    actions: Three
    eta_days: Annotated[int, Field(ge=0, le=3650)]

    @model_validator(mode="after")
    def concise_summary(self):
        if len(self.summary.split()) >= 150:
            raise ValueError("Summary must contain fewer than 150 words")
        return self


class Job(Contract):
    job_id: Text
    score: Score
    reason: Text
    gaps: list[Text]


class Jobs(Contract):
    jobs: Annotated[list[Job], Field(max_length=10)]


OUTPUTS = {"P1": Roles, "P2": Plan, "P3": Questions,
           "P4": Feedback, "P5": Approach, "P6": Jobs}
