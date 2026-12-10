"""The shared structured-result normaliser: pydantic model, mapping, or TypeError."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import MappingProxyType

import pytest
from pydantic import BaseModel

from contracts import as_dict

SRC = Path(__file__).resolve().parents[2] / "src"


class _Colour(Enum):
    red = "red"


class _Sample(BaseModel):
    colour: _Colour
    at: datetime


def test_pydantic_model_is_dumped_in_json_mode() -> None:
    at = datetime(2026, 12, 10, 9, 30, tzinfo=timezone.utc)
    model = _Sample(colour=_Colour.red, at=at)

    result = as_dict(model)

    # `mode="json"` is what makes the enum and the datetime plain JSON values
    # rather than the Python objects pydantic holds internally.
    assert result == {"colour": "red", "at": "2026-12-10T09:30:00Z"}
    assert type(result) is dict


def test_mapping_becomes_a_plain_dict_copy() -> None:
    source = MappingProxyType({"summary": "s", "next_node": "END"})

    result = as_dict(source)

    assert result == {"summary": "s", "next_node": "END"}
    assert type(result) is dict
    # A copy, not the same mapping object.
    assert result is not source


def test_plain_dict_is_returned_as_an_independent_dict() -> None:
    source = {"summary": "s", "next_node": "END"}

    result = as_dict(source)

    assert result == source
    assert result is not source


@pytest.mark.parametrize(
    ("value", "name"),
    [(5, "int"), (None, "NoneType")],
)
def test_non_model_non_mapping_raises_type_error_naming_the_type(
    value: object, name: str
) -> None:
    with pytest.raises(TypeError) as excinfo:
        as_dict(value)

    assert name in str(excinfo.value)


def test_serde_and_contracts_import_without_a_framework() -> None:
    # Mirrors tests/contracts/test_contracts.py's isolation test: a bare
    # interpreter with no API key must be able to load the wire-format module.
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import contracts.serde\n"
        "import contracts\n"
        "banned = ('langchain', 'langgraph', 'deepagents', 'settings')\n"
        "loaded = [name for name in sys.modules if name.split('.')[0] in banned]\n"
        "assert not loaded, loaded\n"
        "assert 'config.settings' not in sys.modules, 'settings was imported'\n"
        "import os\n"
        "assert not any(k.endswith('_API_KEY') for k in os.environ), 'API key leaked'\n"
        "print('ok')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"
