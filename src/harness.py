"""The one provider-level deepagents harness profile for every agent.

``register_harness_profile`` is keyed by the API provider and merged globally:
registrations for the same key union their ``excluded_tools`` and share the
subagent settings. Keeping the single registration here means no agent can
silently narrow another agent's tool set.

The profile disables the general-purpose subagent everywhere and excludes no
tools. Per-agent restrictions live closer to the agent: the Planner, Builder
and Judger pass a custom :class:`FilesystemMiddleware` with an explicit tool
allowlist (see :func:`middlewares.restricted_filesystem_middleware`), while the
General agent keeps the default full filesystem tool set, including ``execute``
and ``delete``. The Planner's allowlist adds ``execute`` but not ``delete``.
"""

from __future__ import annotations

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)

from config.settings import st


def ensure_harness_profile() -> None:
    """Register the shared provider profile (idempotent).

    Re-registering the same provider key merges rather than replaces, so
    calling this from every agent module is safe.
    """
    register_harness_profile(
        st.API_PROVIDER,
        HarnessProfile(
            general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
        ),
    )
