#!/usr/bin/env python3
"""Call graph over the stigmergy sources: entry point → what it calls → who owns it.

Answers the question a class diagram cannot: *for this function, what actually runs?*
A node is a function or method; edges are calls. Every node is labelled with its owning
class, so a chain reads

    StigmergyApp._run_stream → StigmergyApp.agent → build_default_graph → build_static_graph

and not "here are 15 boxes with fields".

Resolution is static — ast only, nothing is imported or executed — and scope-aware:

  * ``foo()``              a function or class in this module, or an import of one
  * ``self.foo()``         an own method, or one inherited from an internal base class
  * ``self.deps.store.read()``  through attribute annotations (``deps: StaticDeps``)
  * ``session.check()``    through inferred local types (``session = BuildSession(...)``)
  * ``Cls.foo()`` / ``mod.foo()`` / ``pkg.mod.foo()``
  * anything else          ``?`` — recorded only with ``--externals``

The inference above is why the graph is worth having: without it more than half the
calls in this codebase are unresolvable by name alone.

What it still cannot see: a call on an object whose type is nowhere written down
(``planner.invoke``), ``getattr`` dispatch, and every call into a library. Those stay
``?``, and that is honest — the type is genuinely not in the source.

Usage:
    python docs/diagrams/callgraph.py --root main
    python docs/diagrams/callgraph.py --root StigmergyApp.handle_message --depth 4 --externals
    python docs/diagrams/callgraph.py --root BuildNode.__call__ --mermaid
    python docs/diagrams/callgraph.py --list
"""

from __future__ import annotations

import argparse
import ast
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SRC = REPO / "src"

BUILTINS = {
    "print", "len", "str", "int", "float", "bool", "dict", "list", "set", "tuple",
    "frozenset", "isinstance", "issubclass", "super", "getattr", "setattr", "hasattr",
    "repr", "range", "enumerate", "zip", "sorted", "min", "max", "sum", "any", "all",
    "open", "format", "type", "id", "iter", "next", "vars", "dir", "hash", "abs",
    "round", "callable", "property", "staticmethod", "classmethod", "ValueError",
    "TypeError", "KeyError", "RuntimeError", "Exception", "NotImplementedError",
    "StopIteration", "AssertionError", "ZeroDivisionError", "FileNotFoundError",
}

# Decorators / helpers that take a callable and keep it for later: the argument is
# a real edge, so it is recorded even though it is not called at this point.
CALLBACK_TAKERS = {"call_from_thread", "call_later", "run_worker", "work", "partial"}


@dataclass
class Function:
    qualname: str                      # 'builder.session.BuildSession.check'
    module: str                        # 'builder.session'
    owner: str | None                  # 'BuildSession' — None at module level
    name: str                          # 'check'
    calls: list[str] = field(default_factory=list)
    callbacks: list[str] = field(default_factory=list)   # passed on, called later
    externals: list[str] = field(default_factory=list)
    locals: dict[str, str] = field(default_factory=dict)  # var -> class qualname


def module_name(path: Path) -> str:
    rel = path.relative_to(SRC).with_suffix("").as_posix().replace("/", ".")
    return rel[: -len(".__init__")] if rel.endswith(".__init__") else rel


def iter_py_files() -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(SRC):
        dirnames[:] = [
            d for d in dirnames if not d.startswith((".", "_")) and d != "__pycache__"
        ]
        out += [Path(dirpath) / f for f in filenames if f.endswith(".py")]
    return sorted(out)


def _annotations(node: ast.AST) -> dict[str, ast.expr]:
    """{param name: annotation} for a def, skipping self/cls."""
    args = node.args
    names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    anns = [a.annotation for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    out = {n: a for n, a in zip(names, anns) if a is not None and n not in ("self", "cls")}
    if args.vararg and args.vararg.annotation:
        out[args.vararg.arg] = args.vararg.annotation
    if args.kwarg and args.kwarg.annotation:
        out[args.kwarg.arg] = args.kwarg.annotation
    return out


class Index:
    def __init__(self) -> None:
        self.trees: dict[str, ast.Module] = {}
        self.functions: dict[str, Function] = {}
        self.classes: dict[str, dict[str, dict[str, str]]] = {}   # mod -> cls -> method -> qual
        self.bases: dict[str, dict[str, list[str]]] = {}          # mod -> cls -> [qual]
        self.attrs: dict[str, dict[str, dict[str, str]]] = {}     # mod -> cls -> attr -> qual
        self.module_funcs: dict[str, dict[str, str]] = {}
        self.imports: dict[str, dict[str, tuple[str, str]]] = {}
        self.packages: set[str] = set()
        self._build()
        self._infer_attrs()

    # -- pass 1: definitions and imports -------------------------------------

    def _build(self) -> None:
        paths = iter_py_files()
        for path in paths:
            if path.name == "__init__.py":
                self.packages.add(module_name(path))

        for path in paths:
            mod = module_name(path)
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            self.trees[mod] = tree
            self.module_funcs[mod] = {}
            self.classes[mod] = {}
            self.bases[mod] = {}
            self.attrs[mod] = {}
            self.imports[mod] = {}

            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{mod}.{node.name}"
                    self.module_funcs[mod][node.name] = qual
                    self.functions[qual] = Function(qual, mod, None, node.name)
                elif isinstance(node, ast.ClassDef):
                    self.classes[mod][node.name] = {}
                    self.bases[mod][node.name] = [
                        b for b in (self._expr_to_qual(mod, base) for base in node.bases) if b
                    ]
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            qual = f"{mod}.{node.name}.{sub.name}"
                            self.classes[mod][node.name][sub.name] = qual
                            self.functions[qual] = Function(
                                qual, mod, node.name, sub.name
                            )
                elif isinstance(node, ast.ImportFrom):
                    target = self._import_target(mod, node)
                    if target is None:
                        continue
                    for alias in node.names:
                        self.imports[mod][alias.asname or alias.name] = (target, alias.name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        local = alias.asname or alias.name.split(".")[0]
                        self.imports[mod][local] = (alias.name, "")

    def _import_target(self, mod: str, node: ast.ImportFrom) -> str | None:
        """Resolve ``from ... import x`` to the module the name lives in.

        Relative imports are the norm inside a package (``from .checks import
        run_ladder``) and skipping them loses most intra-package edges.
        """
        if not node.level:
            return node.module
        parts = mod.split(".")
        anchor = parts if mod in self.packages else parts[:-1]
        keep = len(anchor) - (node.level - 1)
        if keep < 0:
            return None
        base = ".".join(anchor[:keep])
        if not node.module:
            return base
        return f"{base}.{node.module}" if base else node.module

    # -- pass 2: attribute types ---------------------------------------------

    def _infer_attrs(self) -> None:
        """Class attribute types, from annotations and from ``self.x = Cls(...)``.

        Two sources, both written by hand in this codebase: a class-level
        annotation (``deps: StaticDeps``) and an assignment in ``__init__``
        (``self.session = BuildSession(...)``, or ``self.deps = deps`` where the
        parameter is annotated).
        """
        for mod, tree in self.trees.items():
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                attrs = self.attrs[mod].setdefault(node.name, {})
                for sub in node.body:
                    if isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                        qual = self._expr_to_qual(mod, sub.annotation)
                        if qual:
                            attrs[sub.target.id] = qual
                    elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if sub.name != "__init__":
                            continue
                        params = _annotations(sub)
                        for stmt in ast.walk(sub):
                            if isinstance(stmt, ast.AnnAssign) and _is_self_attr(stmt.target):
                                qual = self._expr_to_qual(mod, stmt.annotation)
                                if qual:
                                    attrs[stmt.target.attr] = qual
                            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                                target = stmt.targets[0]
                                if not _is_self_attr(target):
                                    continue
                                qual = self._expr_to_qual(mod, stmt.value)
                                if qual is None and isinstance(stmt.value, ast.Name):
                                    ann = params.get(stmt.value.id)
                                    if ann is not None:
                                        qual = self._expr_to_qual(mod, ann)
                                if qual:
                                    attrs[target.attr] = qual

    # -- name → qualified name ----------------------------------------------

    def _expr_to_qual(self, mod: str, expr: ast.expr | None) -> str | None:
        """Turn a type expression into ``module.Class``, if it names an internal class.

        Walks the annotation structurally rather than by string surgery, so
        ``Optional[X]``, ``X | None``, ``list[X]`` and a forward reference
        ``"X"`` all reduce to ``X``.
        """
        if expr is None:
            return None
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            try:
                return self._expr_to_qual(mod, ast.parse(expr.value, mode="eval").body)
            except SyntaxError:
                return None
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            return self._expr_to_qual(mod, expr.left) or self._expr_to_qual(mod, expr.right)
        if isinstance(expr, ast.Subscript):
            return self._expr_to_qual(mod, expr.slice)
        if isinstance(expr, ast.Tuple):
            for element in expr.elts:
                found = self._expr_to_qual(mod, element)
                if found:
                    return found
            return None
        if isinstance(expr, ast.Name):
            return self._class_qual(mod, expr.id)
        if isinstance(expr, ast.Attribute):
            return self._class_qual(mod, expr.attr)
        return None

    def _class_qual(
        self, mod: str, name: str, imports: dict[str, tuple[str, str]] | None = None
    ) -> str | None:
        """A class name visible from ``mod`` → ``defining_module.ClassName``."""
        if not name[:1].isupper():
            return None
        if name in self.classes.get(mod, {}):
            return f"{mod}.{name}"
        visible = imports if imports is not None else self.imports.get(mod, {})
        imported = visible.get(name)
        if imported:
            found = self._find_class(imported[0], imported[1] or name)
            if found:
                return found
        return None

    def _find_class(self, module: str, name: str) -> str | None:
        if name in self.classes.get(module, {}):
            return f"{module}.{name}"
        for candidate in sorted(self.classes):
            if candidate.startswith(module + ".") and name in self.classes[candidate]:
                return f"{candidate}.{name}"
        return None

    def split_class(self, qual: str) -> tuple[str, str]:
        mod, _, cls = qual.rpartition(".")
        return mod, cls

    def method(self, cls_qual: str, name: str, _seen: set[str] | None = None) -> str | None:
        """A method of ``cls_qual``, following internal base classes."""
        mod, cls = self.split_class(cls_qual)
        seen = _seen or set()
        if cls_qual in seen:
            return None
        seen.add(cls_qual)
        found = self.classes.get(mod, {}).get(cls, {}).get(name)
        if found:
            return found
        for base in self.bases.get(mod, {}).get(cls, []):
            found = self.method(base, name, seen)
            if found:
                return found
        return None

    def attr_type(self, cls_qual: str, name: str) -> str | None:
        mod, cls = self.split_class(cls_qual)
        found = self.attrs.get(mod, {}).get(cls, {}).get(name)
        if found:
            return found
        for base in self.bases.get(mod, {}).get(cls, []):
            found = self.attr_type(base, name)
            if found:
                return found
        return None

    def lookup(self, module: str, name: str) -> str | None:
        """A module-level function or class, following package re-exports."""
        direct = self.module_funcs.get(module, {}).get(name)
        if direct:
            return direct
        if name in self.classes.get(module, {}):
            return self.constructor(module, name)
        for candidate in sorted(self.module_funcs):
            if not candidate.startswith(module + "."):
                continue
            found = self.module_funcs[candidate].get(name)
            if found:
                return found
            if name in self.classes.get(candidate, {}):
                return self.constructor(candidate, name)
        return None

    def constructor(self, mod: str, cls: str) -> str | None:
        """What building this class means in the graph.

        ``__init__`` when there is one; ``__call__`` when there is not — a node
        class like ``RetryNode`` has no state and only one behaviour, and pointing
        at that behaviour is more useful than a box that says nothing.
        """
        methods = self.classes.get(mod, {}).get(cls, {})
        if "__init__" in methods:
            return methods["__init__"]
        if "__call__" in methods:
            return methods["__call__"]
        qual = f"{mod}.{cls}"
        if qual not in self.functions:
            self.functions[qual] = Function(qual, mod, cls, cls)
        return qual

    # -- pass 3: resolve calls ----------------------------------------------

    def resolve_all(self) -> None:
        for mod, tree in self.trees.items():
            for owner, node in _functions(tree):
                qual = f"{mod}.{owner}.{node.name}" if owner else f"{mod}.{node.name}"
                fn = self.functions.get(qual)
                if fn is None:
                    continue
                fn.locals.update(self._local_types(mod, node))
                imports = {**self.imports.get(mod, {}), **self._local_imports(mod, node)}
                own = f"{mod}.{owner}" if owner else None
                for call in _calls_in(node):
                    target, external = self._resolve(mod, own, fn.locals, imports, call)
                    if target and target != qual and target not in fn.calls:
                        fn.calls.append(target)
                    elif external and external not in fn.externals:
                        fn.externals.append(external)
                    for cb in self._callback_args(mod, own, fn.locals, imports, call):
                        if cb != qual and cb not in fn.callbacks:
                            fn.callbacks.append(cb)
        for fn in self.functions.values():
            # an edge that is already a direct call does not need a second, dotted copy
            fn.callbacks = [c for c in fn.callbacks if c not in fn.calls]

    def _local_types(self, mod: str, fn: ast.AST) -> dict[str, str]:
        """Locals whose type is written down: ``x = Cls(...)`` and ``x: Cls``."""
        out: dict[str, str] = {}
        for param, ann in _annotations(fn).items():
            qual = self._expr_to_qual(mod, ann)
            if qual:
                out[param] = qual
        for node in ast.walk(fn):
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                qual = self._expr_to_qual(mod, node.annotation)
                if qual:
                    out[node.target.id] = qual
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name):
                    qual = self._expr_to_qual(mod, node.value)
                    if qual:
                        out[target.id] = qual
        return out

    def _local_imports(self, mod: str, fn: ast.AST) -> dict[str, tuple[str, str]]:
        """Imports made inside a function body — the lazy imports this code leans on.

        ``self.agent`` does ``from graph import build_default_graph`` inside the
        property, so without this pass the whole graph stays unreachable from the
        TUI entry point.
        """
        out: dict[str, tuple[str, str]] = {}
        for node in ast.walk(fn):
            if isinstance(node, ast.ImportFrom):
                target = self._import_target(mod, node)
                if target is None:
                    continue
                for alias in node.names:
                    out[alias.asname or alias.name] = (target, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    out[alias.asname or alias.name.split(".")[0]] = (alias.name, "")
        return out

    def _resolve(
        self,
        mod: str,
        own: str | None,
        locals_: dict[str, str],
        imports: dict[str, tuple[str, str]],
        call: ast.Call,
    ) -> tuple[str | None, str | None]:
        """(target, unresolved text). At most one is set; both None means noise."""
        func = call.func

        if isinstance(func, ast.Name):
            if func.id in BUILTINS:
                return None, None
            local = self.module_funcs.get(mod, {}).get(func.id)
            if local:
                return local, None
            if func.id in self.classes.get(mod, {}):
                return self.constructor(mod, func.id), None
            imported = imports.get(func.id)
            if imported:
                found = self.lookup(imported[0], imported[1] or func.id)
                if found:
                    return found, None
            if func.id in locals_:
                return self.constructor(*self.split_class(locals_[func.id])), None
            return None, _text(func)

        if isinstance(func, ast.Attribute):
            target = self._resolve_chain(mod, own, locals_, imports, func, ast.Call)
            if target:
                return target, None
            return None, _text(func)

        return None, _text(func)

    def _callback_args(
        self,
        mod: str,
        own: str | None,
        locals_: dict[str, str],
        imports: dict[str, tuple[str, str]],
        call: ast.Call,
    ) -> list[str]:
        """Callables handed to something else, e.g. ``call_from_thread(self._render)``.

        The call happens later and somewhere else, so it cannot be found by walking
        calls; the reference is still a real edge in the program.
        """
        out: list[str] = []
        for arg in call.args:
            if isinstance(arg, ast.Name):
                if arg.id in BUILTINS:
                    continue
                found = self.module_funcs.get(mod, {}).get(arg.id)
                if not found and arg.id in imports:
                    found = self.lookup(*imports[arg.id])
                if not found and arg.id in self.classes.get(mod, {}):
                    found = self.constructor(mod, arg.id)
                # a local variable is data, not a callable reference
                if found:
                    out.append(found)
            elif isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name):
                if arg.value.id in ("self", "cls") and own:
                    found = self.method(own, arg.attr)
                    if found:
                        out.append(found)
                elif arg.value.id in locals_:
                    found = self.method(locals_[arg.value.id], arg.attr)
                    if found:
                        out.append(found)
        return out

    def _resolve_chain(
        self,
        mod: str,
        own: str | None,
        locals_: dict[str, str],
        imports: dict[str, tuple[str, str]],
        func: ast.Attribute,
        _depth: int = 0,
    ) -> str | None:
        # Cls(...).method() — an object built inline
        if isinstance(func.value, ast.Call):
            built, _ = self._resolve(mod, own, locals_, imports, func.value)
            if built and built.endswith(".__init__"):
                return self.method(built[: -len(".__init__")], func.attr)
            return None

        chain = _attr_chain(func)
        if not chain:
            return None
        head, rest = chain[0], chain[1:]

        # self.x / cls.x — own method, own attribute, or an inherited one
        if head in ("self", "cls") and own:
            if not rest:
                return None
            # self.agent.stream(...) — `agent` is a property, so the edge is to it
            own_method = self.method(own, rest[0])
            if own_method:
                return own_method
            cls_qual = self.attr_type(own, rest[0])
            for attr in rest[1:-1]:
                if not cls_qual:
                    return None
                cls_qual = self.attr_type(cls_qual, attr)
            if cls_qual:
                return self.method(cls_qual, rest[-1])
            return None

        # a local variable with a known class
        if head in locals_:
            return self._chain_into(locals_[head], rest)

        # ClassName.method()
        cls_qual = self._class_qual(mod, head, imports)
        if cls_qual:
            return self._chain_into(cls_qual, rest)

        # mod.func() / pkg.mod.func()
        imported = imports.get(head)
        if imported:
            if len(rest) == 1:
                found = self.lookup(imported[0], rest[0])
                if found:
                    return found
                if imported[1]:
                    return self.lookup(imported[0], imported[1])
            else:
                found = self.module_funcs.get(".".join([imported[0], *rest[:-1]]), {}).get(rest[-1])
                if found:
                    return found
                cls_qual = self._class_qual(mod, rest[0], imports)
                if cls_qual:
                    return self.method(cls_qual, rest[-1])
        return None

    def _chain_into(self, cls_qual: str, rest: list[str]) -> str | None:
        """Walk attribute types from a class, then take the final method."""
        for attr in rest[:-1]:
            cls_qual = self.attr_type(cls_qual, attr) or ""
            if not cls_qual:
                return None
        if not rest:
            return None
        return self.method(cls_qual, rest[-1])


def _is_self_attr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in ("self", "cls")
    )


def _functions(tree: ast.Module):
    """Yield (owner class or None, function node) for every def in a module."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield None, node
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield node.name, sub


def _calls_in(fn: ast.AST) -> list[ast.Call]:
    """Calls in a function body; nested defs are their own functions."""
    out: list[ast.Call] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Call):
                out.append(child)
            walk(child)

    walk(fn)
    return out


def _attr_chain(node: ast.AST) -> list[str] | None:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return list(reversed(parts))
    return None


def _text(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover
        return "?"


# -- rendering --------------------------------------------------------------


def is_class_leaf(index: Index, qual: str) -> bool:
    fn = index.functions[qual]
    return fn.owner == fn.name


def tree(index: Index, root: str, depth: int, externals: bool) -> str:
    lines: list[str] = []

    def label(qual: str) -> str:
        fn = index.functions[qual]
        if is_class_leaf(index, qual):
            return f"{fn.name}  (class)  [{fn.module}]"
        if fn.owner:
            return f"{fn.owner}.{fn.name}()  [{fn.module}]"
        return f"{fn.name}()  [{fn.module}]"

    def walk(qual: str, level: int, path: tuple[str, ...]) -> None:
        fn = index.functions[qual]
        pad = "    " * level
        lines.append(f"{pad}{label(qual)}")
        if qual in path:
            lines.append(f"{pad}    ↻ (already on this path)")
            return
        if level >= depth:
            if fn.calls or fn.callbacks:
                lines.append(f"{pad}    ⋯ {len(fn.calls) + len(fn.callbacks)} below")
            return
        for callee in fn.calls:
            walk(callee, level + 1, (*path, qual))
        for callee in fn.callbacks:
            lines.append(f"{pad}    ⇢ {label(callee)}  (passed on, called later)")
            if level + 1 < depth:
                for sub in index.functions[callee].calls:
                    walk(sub, level + 2, (*path, qual, callee))
        if externals:
            for ext in fn.externals:
                lines.append(f"{pad}    · {ext}()  — not resolvable")

    if root not in index.functions:
        return f"unknown root: {root}"
    walk(root, 0, ())
    return "\n".join(lines)


def mermaid(
    index: Index,
    roots: list[str],
    depth: int,
    externals: bool,
    links: list[str] | None = None,
) -> str:
    """Flowchart: one subgraph per owning class, dotted edges for what is not code."""
    nodes: dict[str, int] = {}
    edges: list[tuple[str, str, str]] = []   # (src, dst, kind)
    groups: dict[str, list[str]] = {}
    seen: set[str] = set()

    def nid(key: str) -> str:
        if key not in nodes:
            nodes[key] = len(nodes)
        return f"n{nodes[key]}"

    def visit(qual: str, level: int) -> None:
        fn = index.functions[qual]
        group = (
            fn.qualname if is_class_leaf(index, qual) else fn.qualname.rsplit(".", 1)[0]
        )
        groups.setdefault(group, [])
        if qual not in groups[group]:
            groups[group].append(qual)
        if qual in seen or bool(level >= depth):
            return
        seen.add(qual)
        for callee in fn.calls:
            edges.append((qual, callee, "call"))
            visit(callee, level + 1)
        for callee in fn.callbacks:
            edges.append((qual, callee, "callback"))
            visit(callee, level + 1)
        if externals:
            for ext in fn.externals:
                nid(ext)          # register before the subgraph is written
                edges.append((qual, ext, "external"))

    for root in roots:
        visit(root, 0)

    out = ["flowchart LR"]
    for group, members in groups.items():
        out.append(f'  subgraph g_{_safe(group)}["{group}"]')
        for qual in members:
            fn = index.functions[qual]
            text = f"{fn.name} (class)" if is_class_leaf(index, qual) else f"{fn.name}()"
            style = ":::entry" if qual in roots else ""
            out.append(f'    {nid(qual)}["{text}"]{style}')
        out.append("  end")
    external = [key for key in nodes if key not in index.functions]
    if external:
        out.append('  subgraph g_external["library / no type in source"]')
        for key in external:
            out.append(f'    {nid(key)}["{_esc(key)}"]')
        out.append("  end")
    for src, dst, kind in edges:
        arrow = {"call": "-->", "callback": "-.->|later|", "external": "-.->"}[kind]
        out.append(f"  {nid(src)} {arrow} {nid(dst)}")
    for raw in links or ():
        src, _, rest = raw.partition(">")
        dst, _, label = rest.partition(":")
        src_qual = resolve_root(index, src.strip())
        dst_qual = resolve_root(index, dst.strip())
        out.append(f'  {nid(src_qual)} -.->|"{label.strip()}"| {nid(dst_qual)}')
    out.append("  classDef entry fill:#ffe08a,stroke:#b7791f,stroke-width:2px")
    return "\n".join(out) + "\n"


def _safe(name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in name)


def _esc(text: str) -> str:
    return text.replace('"', "'").replace("[", "(").replace("]", ")")


def resolve_root(index: Index, raw: str) -> str:
    if raw in index.functions:
        return raw
    hits = [q for q in index.functions if q == raw or q.endswith("." + raw)]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise SystemExit(f"ambiguous root {raw!r}, choose one of:\n  " + "\n  ".join(sorted(hits)))
    raise SystemExit(f"unknown root {raw!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Static call graph over src/.")
    parser.add_argument("--root", action="append", required=True, help="entry point; repeatable")
    parser.add_argument("--depth", type=int, default=3)
    parser.add_argument("--externals", action="store_true", help="show unresolvable calls")
    parser.add_argument("--mermaid", action="store_true")
    parser.add_argument(
        "--link",
        action="append",
        default=[],
        metavar="A>B:LABEL",
        help="extra dotted edge, for a jump the source does not show (e.g. the TUI loop)",
    )
    parser.add_argument("--list", action="store_true", help="list every callable and exit")
    args = parser.parse_args()

    index = Index()
    index.resolve_all()

    if args.list:
        for qual in sorted(index.functions):
            print(qual)
        return 0

    roots = [resolve_root(index, raw) for raw in args.root]
    if args.mermaid:
        print(mermaid(index, roots, args.depth, args.externals, args.link), end="")
    else:
        for i, root in enumerate(roots):
            if i:
                print()
            print(tree(index, root, args.depth, args.externals))
    return 0


if __name__ == "__main__":
    sys.exit(main())
