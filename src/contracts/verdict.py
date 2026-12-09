"""The Judger's evidence-based verdict on how well one run executed a plan.

A verdict is the Judger's own re-derivation of success, never a copy of what the
run reported. Every task marked ``done`` carries the concrete observations that
support it. The validators below make the two dishonest verdicts unrepresentable:

* a ``done`` task with no evidence — a verdict without evidence is not
  evidence-based;
* ``passed = true`` while a task is not done or a discrepancy is recorded —
  ``passed`` is a statement about the content, not a separate opinion.

Both raise at construction time, so ``ToolStrategy`` feeds the message back to
the model and it corrects itself.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

TaskStatus = Literal["done", "incomplete", "failed"]
DiscrepancyKind = Literal["incomplete", "acceptance_failed", "evidence_missing"]


class TaskVerdict(BaseModel):
    """How one plan task was executed, with the evidence it was judged on."""

    task_id: str = Field(
        description=(
            "Id of the plan task this verdict is about, copied exactly from the "
            "plan. Every plan task appears in exactly one TaskVerdict."
        )
    )
    status: TaskStatus = Field(
        description=(
            "Outcome for this task: 'done' when the task was fully executed and "
            "verified against the real files; 'incomplete' when some of it is "
            "missing or cannot be verified; 'failed' when the attempt was made "
            "and did not work."
        )
    )
    evidence: list[str] = Field(
        description=(
            "Concrete observations that justify the status: file paths, symbol "
            "names, commands and their output, or facts read from the real "
            "files and artifacts. Required and non-empty when status is 'done'. "
            "A claim found in an artifact or report is not evidence until it has "
            "been verified against the real file system."
        )
    )
    detail: str = Field(
        description=(
            "One short paragraph explaining the status in plain language: what "
            "was checked and what was found. State the gap for 'incomplete' or "
            "'failed' instead of restating the evidence list."
        )
    )

    @model_validator(mode="after")
    def _require_evidence_for_done(self) -> "TaskVerdict":
        if self.status == "done" and not self.evidence:
            raise ValueError(
                f"task {self.task_id!r} is marked 'done' but lists no evidence; a "
                "done task must name the concrete paths, symbols or observed facts "
                "that prove it — mark it 'incomplete' with kind 'evidence_missing' "
                "if nothing could be verified"
            )
        return self


class Discrepancy(BaseModel):
    """One concrete gap between the plan and what the run actually did."""

    task_id: str = Field(
        description=(
            "Id of the plan task the gap belongs to, copied exactly from the plan."
        )
    )
    kind: DiscrepancyKind = Field(
        description=(
            "Category of the gap: 'incomplete' when required work is missing, "
            "'acceptance_failed' when the task's stated acceptance condition does "
            "not hold, and 'evidence_missing' when the work may exist but cannot "
            "be verified from the real files and artifacts."
        )
    )
    detail: str = Field(
        description=(
            "What is missing or wrong, stated so the Planner can act on it: the "
            "task, the expected condition, and what was actually observed."
        )
    )


class Verdict(BaseModel):
    """The Judger's final judgement of one run: per-task results and a pass flag."""

    passed: bool = Field(
        description=(
            "True only when every task in `per_task` has status 'done' and "
            "`discrepancies` is empty. False otherwise; a passed verdict with any "
            "non-done task or any discrepancy is rejected as inconsistent."
        )
    )
    summary: str = Field(
        description=(
            "One or two sentences for the caller: what the run achieved and, when "
            "it did not pass, the main reason. Do not repeat every per-task detail."
        )
    )
    per_task: list[TaskVerdict] = Field(
        description=(
            "One verdict per plan task, covering the whole plan with no task "
            "judged twice and no task invented. Use `check_coverage` before "
            "returning to confirm every plan task id appears exactly once."
        )
    )
    discrepancies: list[Discrepancy] = Field(
        description=(
            "Every gap that keeps the run from passing, one entry per problem. "
            "Empty only when the run fully satisfies the plan."
        )
    )

    @model_validator(mode="after")
    def _unique_task_ids(self) -> "Verdict":
        ids = [task.task_id for task in self.per_task]
        duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
        if duplicates:
            raise ValueError(
                f"per_task judges task ids more than once: {duplicates}; each plan "
                "task must appear exactly once"
            )
        return self

    @model_validator(mode="after")
    def _passed_matches_content(self) -> "Verdict":
        if not self.passed:
            return self

        not_done = [
            task.task_id for task in self.per_task if task.status != "done"
        ]
        if not_done:
            raise ValueError(
                f"passed is True but tasks {not_done} are not 'done'; set passed "
                "to False or mark every task done with evidence"
            )
        if self.discrepancies:
            task_ids = sorted({item.task_id for item in self.discrepancies})
            raise ValueError(
                f"passed is True but discrepancies are recorded for tasks "
                f"{task_ids}; set passed to False while any discrepancy remains"
            )
        return self
