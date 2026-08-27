"""Pydantic schema model for semantic T-Box Rules."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RuleDef(BaseModel):
    """A retrievable business definition that guides Agent query planning.

    Rules deliberately contain no executable condition language or binding to
    A-Box queries. The Agent uses a recalled definition as context and gathers
    evidence through the ordinary A-Box query tools.
    """

    model_config = ConfigDict(extra="forbid")

    code: str | None = None
    name: str
    purpose: str | None = None
    definition: str
    aliases: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)

    @field_validator("name", "definition")
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


__all__ = ["RuleDef"]
