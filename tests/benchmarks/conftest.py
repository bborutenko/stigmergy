"""Fixtures that load the out-of-tree FeatureBench adapter scripts by path.

The scripts under ``benchmarks/featurebench/`` are not part of the ``src``
package, so they are imported with ``importlib.util.spec_from_file_location``.
Their top-level imports are stdlib only; FeatureBench, datasets, docker and
mcp are imported lazily inside functions, so no optional dependency is needed
to exercise the pure helpers.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_BENCH_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "featurebench"


def _load_script(module_name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, _BENCH_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Register before exec so dataclass/annotations resolution sees the module.
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def run_task_module() -> ModuleType:
    return _load_script("_featurebench_run_task", "run_task.py")


@pytest.fixture(scope="module")
def invoke_module() -> ModuleType:
    return _load_script("_featurebench_mcp_invoke", "stigmergy_mcp_invoke.py")
