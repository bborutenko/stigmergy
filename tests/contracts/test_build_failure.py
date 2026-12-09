"""The BuildFailure contract: every field is a real observation, never a default."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from contracts import BuildFailure, FailureReason, Rung


def _failure(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "reason": "repairs_exhausted",
        "attempt": 2,
        "repairs": 5,
        "source_sha256": "0" * 64,
        "rung": Rung.DRY_RUN,
        "codes": ["E_ROUTING"],
        "detail": "the dry run routed to an unknown node",
    }
    payload.update(overrides)
    return payload


def test_build_failure_is_importable_from_contracts() -> None:
    # The module and the package must expose the same objects, not copies.
    from contracts.build import BuildFailure as FromModule
    from contracts.build import FailureReason as ReasonFromModule

    assert BuildFailure is FromModule
    assert FailureReason is ReasonFromModule


@pytest.mark.parametrize(
    "field",
    ["reason", "attempt", "repairs", "source_sha256", "rung", "codes", "detail"],
)
def test_every_field_is_required(field: str) -> None:
    payload = _failure()
    del payload[field]
    with pytest.raises(ValidationError) as excinfo:
        BuildFailure(**payload)
    assert field in str(excinfo.value)


def test_failure_reason_has_exactly_three_literals() -> None:
    from typing import get_args

    assert set(get_args(FailureReason)) == {
        "repairs_exhausted",
        "no_progress",
        "not_accepted",
    }


@pytest.mark.parametrize("reason", ["repairs_exhausted", "no_progress", "not_accepted"])
def test_each_legal_reason_is_accepted(reason: str) -> None:
    failure = BuildFailure(**_failure(reason=reason))
    assert failure.reason == reason


@pytest.mark.parametrize("reason", ["exhausted", "", "NO_PROGRESS", "accepted"])
def test_reason_outside_the_literals_is_rejected(reason: str) -> None:
    with pytest.raises(ValidationError):
        BuildFailure(**_failure(reason=reason))


def test_attempt_must_be_at_least_one() -> None:
    with pytest.raises(ValidationError):
        BuildFailure(**_failure(attempt=0))


def test_repairs_may_be_zero() -> None:
    assert BuildFailure(**_failure(repairs=0)).repairs == 0


def test_repairs_may_not_be_negative() -> None:
    with pytest.raises(ValidationError):
        BuildFailure(**_failure(repairs=-1))
