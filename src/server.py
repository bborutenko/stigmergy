"""The stigmergy MCP server: two tools over stdio.

Run as ``python src/main.py`` from any workspace. The server works on the
current working directory as its workspace and reads its own configuration from
the repository-root ``.env``.
"""

from __future__ import annotations

from mcp.server import MCPServer

import runner
from contracts import Plan, RunResult

mcp = MCPServer(
    "stigmergy",
    instructions=(
        "Stigmergy is a hybrid multi-agent system that plans, builds, executes and "
        "judges work in the current workspace. Use `run` to give a free-form goal "
        "and let the Planner decompose it before building and running it. Use "
        "`run_from_plan` when you already have a complete Plan and want to skip "
        "planning. Both return a RunResult built from the last attempt's records "
        "stored in SQLite: check `status` and `summary`, and use `artifacts` for "
        "the names of the artifacts recorded for that attempt."
    ),
)


@mcp.tool()
def run(goal: str, context: str | None = None) -> RunResult:
    """Run the full plan → build → execute → judge cycle for a goal.

    The Planner decomposes `goal` into a structured Plan, the Builder compiles it
    into a dynamic graph, the graph executes, and the Judger returns a verdict;
    failing attempts retry against the same budget with the previous problems as
    feedback. Pass `context` to give the Planner extra material it would not find
    in the workspace itself (constraints, background, prior decisions).
    """
    return runner.run_goal(goal, context)


@mcp.tool()
def run_from_plan(plan: Plan) -> RunResult:
    """Skip planning: build, execute and judge the supplied Plan.

    The Planner is not called. Retries return to the Builder with the same plan
    and the previous attempt's feedback. The Plan must validate: `description`
    is a non-empty general description, `tasks` is a non-empty list of tasks with
    unique `id`s, and `sequence` lists every task id exactly once in execution
    order (no duplicates, no loops, no unknown ids).
    """
    return runner.run_from_plan(plan)
