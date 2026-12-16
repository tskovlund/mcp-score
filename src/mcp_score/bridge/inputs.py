"""Structured inputs for writing a passage into a live MuseScore score."""

from __future__ import annotations

from pydantic import BaseModel, Field

from mcp_score.bridge.results import Duration  # noqa: TC001 - Pydantic resolves this at runtime

__all__ = ["PassageEvent", "PassageNote", "Tuplet"]


class PassageNote(BaseModel):
    """A note in a chord; string and fret are optional tablature positions."""

    pitch: int = Field(ge=0, le=127)
    string: int | None = None
    fret: int | None = None


class Tuplet(BaseModel):
    """A tuplet: ``actual`` notes in the time of ``normal`` (a triplet is 3 in 2)."""

    actual: int = Field(ge=2)
    normal: int = Field(ge=1)
    duration: Duration
    """How long the whole tuplet lasts (1/4 for an eighth-note triplet)."""


class PassageEvent(BaseModel):
    """One sequential chord, note or rest at the passage writer's cursor."""

    duration: Duration
    rest: bool = False
    notes: list[PassageNote] | None = None
    text: str | None = None
    tuplet: Tuplet | None = None
    """Starts a tuplet here; this event and the next ones fill it."""
