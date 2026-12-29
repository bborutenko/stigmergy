"""The shared provider harness profile: no tool exclusions, no subagent.

Every agent module asks ``harness.ensure_harness_profile()`` to register the
same provider-wide ``HarnessProfile``. Tool restrictions are per-agent (via a
custom ``FilesystemMiddleware`` allowlist), so the shared profile must never
exclude tools: registrations merge by union, and a single exclusion would strip
the tool from every other agent using the same provider.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

_DUMMY_ENV = {
    "PLANNER_MODEL": "test/model",
    "GENERAL_MODEL": "test/model",
    "BUILDER_MODEL": "test/model",
    "JUDGER_MODEL": "test/model",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}

# A provider key no real settings value can collide with, so the profile
# registered by the test never touches an actual provider entry.
_TEST_PROVIDER = "harness-profile-test-provider"


@pytest.fixture
def dummy_env(monkeypatch: pytest.MonkeyPatch):
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def isolated_provider(dummy_env, monkeypatch: pytest.MonkeyPatch):
    """Point ``harness.st`` at a scratch provider and isolate its registry entry.

    The registry is process-global, so the scratch key is cleared before the
    test and restored in ``finally`` to keep other tests independent.
    """
    import harness
    from deepagents.profiles.harness import harness_profiles as hp

    monkeypatch.setattr(
        harness,
        "st",
        SimpleNamespace(API_PROVIDER=_TEST_PROVIDER),
    )
    hp._ensure_harness_profiles_loaded()
    previous = hp._HARNESS_PROFILES.get(_TEST_PROVIDER)
    hp._HARNESS_PROFILES.pop(_TEST_PROVIDER, None)
    try:
        yield harness, hp, _TEST_PROVIDER
    finally:
        if previous is None:
            hp._HARNESS_PROFILES.pop(_TEST_PROVIDER, None)
        else:
            hp._HARNESS_PROFILES[_TEST_PROVIDER] = previous


def test_ensure_harness_profile_registers_empty_exclusions_and_disabled_subagent(
    isolated_provider,
) -> None:
    harness, hp, key = isolated_provider

    harness.ensure_harness_profile()

    profile = hp._get_harness_profile(key)

    assert profile is not None, f"ensure_harness_profile() registered no profile for {key!r}"
    assert profile.excluded_tools == frozenset()
    assert profile.general_purpose_subagent is not None
    assert profile.general_purpose_subagent.enabled is False


def test_calling_ensure_harness_profile_twice_is_idempotent(
    isolated_provider,
) -> None:
    harness, hp, key = isolated_provider

    harness.ensure_harness_profile()
    first = hp._get_harness_profile(key)
    harness.ensure_harness_profile()
    second = hp._get_harness_profile(key)

    assert first is not None
    assert second is not None
    assert second.excluded_tools == frozenset()
    assert second.general_purpose_subagent is not None
    assert second.general_purpose_subagent.enabled is False
