"""Structured output schema for the planner agent.

The planner does not answer in prose: ``create_deep_agent`` is given
``response_format=ToolStrategy(Plan)``, so its final message is this object.

Shape (JSON):

    {
      "description": "what the project is, what it solves, why, open questions, order of work",
      "tasks": [
        {
          "id": "1",
          "description": "what to do, how to do it, how to verify it",
          "relevant_files": ["src/planner/agents.py"],
          "tools": ["read_file", "edit_file"]
        }
      ],
      "sequence": ["1", "2"]
    }

``sequence`` is a plain ordered list of task ids, so it can never loop: the
validator requires every task id to appear exactly once, with no duplicates and
no unknown ids.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class Task(BaseModel):
    """One unit of work in the plan."""

    id: str = Field(
        description=(
            "Short unique identifier of the task, stable across the plan "
            "(e.g. '1', '2' or 'add-tests'). Referenced by `sequence`."
        )
    )
    description: str = Field(
        description=(
            "Self-contained description of the task: what must be done, how to do "
            "it, and how to verify that it succeeded. Do not rely on the reader "
            "having seen the rest of the plan."
        )
    )
    relevant_files: list[str] = Field(
        default_factory=list,
        description=(
            "Files and documents the executor must read or change for this task, "
            "as paths relative to the project root. Empty only if the task truly "
            "touches no file."
        ),
    )
    tools: list[str] = Field(
        default_factory=list,
        description=(
            "Names of the tools the executor should use for this task, chosen "
            "from the project's tool set (e.g. 'read_file', 'grep', 'edit_file', "
            "'fetch_url', 'run_query')."
        ),
    )


class Plan(BaseModel):
    """The structured plan the planner emits and the rest of the system executes."""

    description: str = Field(
        description=(
            "General description of the whole work: what the project is, which "
            "problems it solves and why, which questions must still be answered, "
            "and the overall order of the work at a high level."
        )
    )
    tasks: list[Task] = Field(
        description="The tasks that together complete the goal. At least one task."
    )
    sequence: list[str] = Field(
        description=(
            "Task ids in execution order: the first element is done first, the "
            "last one last. Every task id appears exactly once; no duplicates and "
            "no loops. Repetition, if needed, must be expressed as separate tasks."
        )
    )

    @model_validator(mode="after")
    def _validate_sequence(self) -> "Plan":
        ids = [task.id for task in self.tasks]
        duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate task ids: {duplicates}")

        seen = sorted({task_id for task_id in self.sequence if self.sequence.count(task_id) > 1})
        if seen:
            raise ValueError(f"sequence repeats task ids: {seen}")

        missing = sorted(set(ids) - set(self.sequence))
        unknown = sorted(set(self.sequence) - set(ids))
        if missing:
            raise ValueError(f"sequence is missing task ids: {missing}")
        if unknown:
            raise ValueError(f"sequence references unknown task ids: {unknown}")
        return self
