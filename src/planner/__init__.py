from contracts import Plan, Task

__all__ = ["planner_agent", "Plan", "Task"]


def __getattr__(name: str):
    if name == "planner_agent":
        from .agents import planner

        globals()["planner_agent"] = planner
        return planner
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")