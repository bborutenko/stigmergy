"""The Planner system prompt keeps the database guide out; only the Judger gets it."""

from __future__ import annotations

from planner.prompts import SYSTEM_PROMPT
from storage.description import DATABASE_GUIDE


def test_planner_prompt_does_not_include_the_database_guide() -> None:
    assert SYSTEM_PROMPT.count(DATABASE_GUIDE) == 0


def test_planner_prompt_keeps_the_plan_policy_intact() -> None:
    assert SYSTEM_PROMPT.startswith("You are the Planner agent")
    assert "WHAT THE PLAN MUST CONTAIN" in SYSTEM_PROMPT
    assert "RULES" in SYSTEM_PROMPT
    assert SYSTEM_PROMPT.index("You are the Planner agent") < SYSTEM_PROMPT.index(
        "WHAT THE PLAN MUST CONTAIN"
    )
    assert SYSTEM_PROMPT.index("WHAT THE PLAN MUST CONTAIN") < SYSTEM_PROMPT.index(
        "RULES"
    )
    assert not SYSTEM_PROMPT.endswith(DATABASE_GUIDE)


def test_planner_prompt_mentions_execute_as_read_only_inspection() -> None:
    assert "`execute`" in SYSTEM_PROMPT
    assert "read-only inspection" in SYSTEM_PROMPT
