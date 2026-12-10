#!/usr/bin/env python3
"""Regenerate the call graphs in docs/diagrams/.

One source feeds this directory: :mod:`callgraph` next to this file, a static
AST walk that resolves calls across modules and classes. No code is imported,
so the diagrams can be built without the project's dependencies installed.

Usage:
    python docs/diagrams/generate.py            # write .mmd only
    python docs/diagrams/generate.py --render   # also write .svg (needs node/npx)

Run it from the repository root. Diagrams land next to this file.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: What runs, not what exists. One file per question a reader has.
#: (name, roots, depth, extra dotted links)
CALL_DIAGRAMS: list[tuple[str, list[str], int, list[str]]] = [
    (
        "01-entry-point",
        ["main.main", "StigmergyApp.handle_message"],
        3,
        ["main.main>StigmergyApp.handle_message:Textual event loop"],
    ),
    ("02-graph-build", ["graph.static.build_static_graph"], 2, []),
    ("03-phase-plan", ["graph.static.PlanNode.__call__"], 3, []),
    ("04-phase-build", ["graph.static.BuildNode.__call__"], 3, []),
    ("05-phase-execute", ["graph.static.ExecuteNode.__call__"], 3, []),
    ("06-phase-judge", ["graph.static.JudgeNode.__call__"], 3, []),
    ("07-builder-session", ["builder.session.BuildSession.check"], 3, []),
    ("08-dynamic-run", ["builder.run.run_graph"], 3, []),
]

#: Deeper text trees for the same roots — the whole call chain in a screenful.
CALL_TREE_DEPTH = 4


def render(svg_target: Path) -> bool:
    """Render one .mmd to .svg with mermaid-cli. False when the tool is absent."""
    if shutil.which("npx") is None:
        return False
    result = subprocess.run(
        [
            "npx",
            "-y",
            "@mermaid-js/mermaid-cli",
            "-i",
            str(svg_target.with_suffix(".mmd")),
            "-o",
            str(svg_target),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"  ! render failed for {svg_target.name}: {result.stderr.strip()[:200]}")
        return False
    return True


def write_call_graphs() -> list[Path]:
    """Call graphs and their text trees, from ``callgraph.py`` in this folder."""
    sys.path.insert(0, str(HERE))
    import callgraph as cg  # noqa: PLC0415 — same directory, imported on demand

    index = cg.Index()
    index.resolve_all()

    written: list[Path] = []
    for name, roots, depth, links in CALL_DIAGRAMS:
        resolved = [cg.resolve_root(index, root) for root in roots]
        target = HERE / f"{name}.mmd"
        target.write_text(
            cg.mermaid(index, resolved, depth, False, links), encoding="utf-8"
        )
        written.append(target)
        print(f"  {target.name}: {len(resolved)} root(s)")

    tree_text = []
    for _, roots, _, _ in CALL_DIAGRAMS:
        for root in roots:
            resolved = cg.resolve_root(index, root)
            tree_text.append(
                f"{'=' * 78}\n{resolved}\n{'=' * 78}\n"
                + cg.tree(index, resolved, CALL_TREE_DEPTH, externals=False)
            )
    tree_target = HERE / "call-tree.txt"
    tree_target.write_text("\n\n".join(tree_text) + "\n", encoding="utf-8")
    written.append(tree_target)
    print(f"  {tree_target.name}: {len(CALL_DIAGRAMS)} trees")
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render", action="store_true", help="also write .svg files")
    args = parser.parse_args()

    written = write_call_graphs()

    if args.render:
        for path in written:
            if path.suffix != ".mmd":
                continue
            if render(path.with_suffix(".svg")):
                print(f"  rendered {path.stem}.svg")
            else:
                print(f"  ! render failed for {path.stem}.mmd — leaving it as source")

    print(f"\n{len(written)} diagram(s) in {HERE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
