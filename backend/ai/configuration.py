"""Validated DB-backed provider configuration and server-side credential resolution."""
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import sqlalchemy as sa
from pydantic import Field, model_validator

from backend.ai.client import ClaudeClient, Client, GatewayClient, GeminiClient
from backend.ai.contracts import Contract
from db.schema_v6 import llm_config


class ProviderConfig(Contract):
    provider: Literal["gemini", "claude"]
    model: str = Field(min_length=1, max_length=128)
    credential_ref: Literal["GEMINI_API_KEY", "ANTHROPIC_API_KEY"]

    @model_validator(mode="after")
    def valid_provider(self):
        prefix, reference = ("gemini", "GEMINI_API_KEY") if self.provider == "gemini" else (
            "claude", "ANTHROPIC_API_KEY")
        if self.credential_ref != reference or re.fullmatch(
                prefix + r"-[a-z0-9]+(?:[.-][a-z0-9]+)*", self.model) is None:
            raise ValueError("Invalid provider model or credential reference")
        return self


class LLMConfig(Contract):
    enabled: bool
    primary: ProviderConfig
    fallback: ProviderConfig | None = None

    @model_validator(mode="after")
    def gemini_primary(self):
        if self.primary.provider != "gemini":
            raise ValueError("Primary provider must be Gemini")
        return self


@dataclass(frozen=True)
class ClientChain:
    """Exactly two configured providers, not a recursively traversable chain."""
    primary: Client
    fallback: Client


def load_config(db) -> LLMConfig:
    row = db.execute(sa.select(llm_config).where(llm_config.c.id == 1)).mappings().first()
    if row is None:
        return LLMConfig(enabled=False, primary=ProviderConfig(
            provider="gemini", model="gemini-2.5-flash", credential_ref="GEMINI_API_KEY"))
    def provider(prefix):
        return ProviderConfig(**{field: row[f"{prefix}_{field}"]
                                 for field in ("provider", "model", "credential_ref")})
    return LLMConfig(enabled=row["enabled"], primary=provider("primary"),
                     fallback=provider("fallback") if row["fallback_provider"] else None)


def save_config(db, config: LLMConfig) -> None:
    values = {"enabled": config.enabled, "updated_at": datetime.now(timezone.utc)}
    for prefix in ("primary", "fallback"):
        provider = getattr(config, prefix)
        values.update({f"{prefix}_{field}": getattr(provider, field) if provider else None
                       for field in ("provider", "model", "credential_ref")})
    # Dialect-native upsert also serializes concurrent first saves of the singleton.
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise ValueError("Unsupported configuration database")
    statement = insert(llm_config).values(id=1, **values)
    db.execute(statement.on_conflict_do_update(index_elements=[llm_config.c.id], set_=values))
    db.commit()


def configured_client(db) -> Client | ClientChain:
    config = load_config(db)
    if not config.enabled:
        raise ValueError("Journey AI is disabled")
    # A configured LLM gateway is the only path: it owns models and fallbacks,
    # so the database provider/model choice is ignored and no direct key is used.
    gateway = os.environ.get("LLM_GATEWAY_URL", "")
    if gateway.strip():
        return GatewayClient(gateway, os.environ.get("LLM_GATEWAY_KEY", ""))

    def resolve(provider):
        # The validated reference can only name the matching provider's allowlisted key.
        key = os.environ.get(provider.credential_ref, "")
        if not key.strip():
            raise ValueError("Provider credential is not configured")
        cls = GeminiClient if provider.provider == "gemini" else ClaudeClient
        return cls(key, provider.model)

    primary = resolve(config.primary)
    return ClientChain(primary, resolve(config.fallback)) if config.fallback else primary
