"""The fixed outer graph: plan, build, execute, judge, loop while it fails.

Every run walks the same four phases in the same order. A phase that records an
error skips the rest of the chain and goes straight to the retry decision: the
next attempt starts at the entry phase with the previous verdict or error as
feedback, until the verdict passes or the attempt budget is spent.

``build_static_graph`` can start at either of two phases:

- ``start_phase="plan"``: entry point ``plan``, retries return to ``plan``.
- ``start_phase="build"``: entry point ``build`` (the planner never runs), and
  retries return to ``build`` with the same plan and the previous attempt's
  feedback included in the builder prompt.

The graph is assembled from injected collaborators (``StaticDeps``) rather than
imported agents, so the whole control flow can be exercised with scripted ones.
Progress is reported as ``events`` phase events; dynamic-node events are
forwarded by the execute phase through the writer it captures for the nested run.

``run_id``: a configured thread id when the caller passes one, otherwise the id
minted once by :func:`initial_state` (or :func:`initial_state_from_plan`). Both
are stable across the retries of one run, which is what the run's stored
records require.

Every terminal branch routes through the ``finalize`` node, which finishes the
attempt and the run in the store before the graph ends.

The graph is compiled without a checkpointer: there are no interrupts to resume,
so one compiled graph can be reused for independent invocations.
"""

from __future__ import annotations

from .graph import build_default_graph, build_static_graph
from .log import logger
from .nodes import (
    BuildNode,
    ExecuteNode,
    FinalizeNode,
    JudgeNode,
    PlanNode,
    RetryNode,
    _failure,
)
from .prompts import _build_prompt, _feedback, _judge_prompt, _plan_prompt
from .routing import (
    _context,
    _retry_or_finalize,
    _route_after_judge,
    _route_after_node,
)
from .state import (
    StaticState,
    initial_state,
    initial_state_from_plan,
    run_id_of,
)
from .util import _short, _structured
