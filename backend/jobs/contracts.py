"""Bounded licensed feed contracts; no provider payload is persisted verbatim."""
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator, model_validator

Text = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
Months = Annotated[int, Field(strict=True, ge=0, le=1200)]
Money = Annotated[Decimal, Field(ge=0, le=999999999999, max_digits=14, decimal_places=2)]
Currency = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z]{3}$")]


class Posting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_id: Text
    title: Text
    company: Text
    location: Text | None = None
    skills: list[Text] = Field(default_factory=list, max_length=100)
    url: Annotated[str, StringConstraints(strict=True, max_length=2048)]
    posted_at: date | None = None
    min_experience_months: Months | None = None
    max_experience_months: Months | None = None
    employment_type: Text | None = None
    salary_min: Money | None = None
    salary_max: Money | None = None
    currency: Currency | None = None
    active: StrictBool = True
    expires_at: datetime | None = None

    @field_validator("url")
    @classmethod
    def https_url(cls, value):
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.password is not None or any(c.isspace() or ord(c) < 32 for c in value)
                or "\\" in value):
            raise ValueError("Expected HTTPS URL without credentials")
        _ = parts.port
        return value

    @field_validator("posted_at", mode="before")
    @classmethod
    def iso_date(cls, value):
        if value is not None and (not isinstance(value, str) or len(value) != 10):
            raise ValueError("Expected ISO date")
        return value

    @field_validator("expires_at", mode="before")
    @classmethod
    def iso_datetime(cls, value):
        if value is not None and not isinstance(value, str):
            raise ValueError("Expected timezone-aware ISO datetime")
        return value

    @field_validator("expires_at")
    @classmethod
    def aware_expiry(cls, value):
        if value is not None:
            if value.utcoffset() is None:
                raise ValueError("Expiry requires timezone")
            return value.astimezone(timezone.utc)
        return value

    @field_validator("salary_min", "salary_max", mode="before")
    @classmethod
    def salary_number(cls, value):
        if isinstance(value, bool):
            raise ValueError("Expected monetary amount")
        return value

    @model_validator(mode="after")
    def ranges(self):
        if (self.min_experience_months is not None and self.max_experience_months is not None
                and self.max_experience_months < self.min_experience_months):
            raise ValueError("Experience range reversed")
        if self.salary_min is not None and self.salary_max is not None and self.salary_max < self.salary_min:
            raise ValueError("Salary range reversed")
        if (self.salary_min is not None or self.salary_max is not None) and self.currency is None:
            raise ValueError("Salary requires currency")
        if self.posted_at is not None:
            if self.posted_at > datetime.now(timezone.utc).date():
                raise ValueError("Posted date is in future")
            if self.expires_at is not None and self.expires_at.date() < self.posted_at:
                raise ValueError("Expiry precedes posting")
        return self


class Feed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Text
    postings: list[Posting] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({p.external_id for p in self.postings}) != len(self.postings):
            raise ValueError("Duplicate external IDs")
        return self
