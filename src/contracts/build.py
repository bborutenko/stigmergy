"""The record of one failed build attempt.

A ``BuildFailure`` is written only after a source exists and at least one rung
of the check ladder has run: every field is therefore a real observation, never
a placeholder for "not known yet". The four fields the caller needs in order to
decide what to do next — which attempt, how many repairs it spent, which source,
and which rung rejected it — are always present.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .diagnostics import Rung

FailureReason = Literal["repairs_exhausted", "no_progress", "not_accepted"]


class BuildFailure(BaseModel):
    """Why one build attempt stopped without an accepted graph."""

    reason: FailureReason = Field(
        description=(
            "How the attempt ended: 'repairs_exhausted' when the repair budget "
            "ran out, 'no_progress' when the same failure kept repeating, and "
            "'not_accepted' when the builder gave up without an accepted graph."
        )
    )
    attempt: int = Field(
        ge=1,
        description="1-based attempt number within the build.",
    )
    repairs: int = Field(
        ge=0,
        description="How many repairs the attempt had spent when it stopped.",
    )
    source_sha256: str = Field(
        description="SHA-256 of the graph source the failure is about.",
    )
    rung: Rung = Field(
        description="The last rung that ran and produced this failure's codes.",
    )
    codes: list[str] = Field(
        description="Diagnostic codes from that rung, in reported order; empty if it passed.",
    )
    detail: str = Field(
        description="Human-readable explanation assembled from the rung's diagnostics.",
    )
