# Stigmergy

An educational project exploring a **hybrid architecture for multi-agent systems** built with
[LangChain](https://python.langchain.com/), [LangGraph](https://langchain-ai.github.io/langgraph/)
and [deepagents](https://github.com/langchain-ai/deepagents).

## Core idea

The system uses a **fixed, predefined graph** as its backbone. Inside this graph, the model
itself builds a step-by-step plan (a template) from a given task, and then autonomously runs
that loop — executing the steps it created without further orchestration.

- **Fixed graph** — the overall control flow is static and predictable.
- **Self-generated step template** — the model decomposes the task into concrete steps at runtime.
- **Autonomous loop** — once the template exists, the agent drives its own execution cycle.

## Stack

- Python 3.14, managed with [uv](https://docs.astral.sh/uv/)
- LangChain, LangGraph, deepagents, Pydantic / pydantic-settings

## Project layout

```
src/
  main.py      # entry point
  agents.py    # agent definitions (planner built on deepagents)
  prompts.py   # system prompts
  settings.py  # configuration via pydantic-settings
  tui.py       # terminal UI
```

## Getting started

```bash
uv sync
# fill in your API keys in .env
uv run python -m src.main
```
