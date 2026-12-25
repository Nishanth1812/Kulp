"""Choose the few pieces of the repository worth showing a small model.

The repository is a stranger's and this code reads it on your machine, so it only
opens files that really are inside the checkout, and it never runs them.
"""

import ast
import re
import textwrap
import warnings
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from kulp.analysis.extract import code_blocks
from kulp.models import BugReport

NOT_THE_PROJECT = {"setup", "conftest", "noxfile", "tests", "test", "docs", "examples", "scripts", "benchmarks"}
MAX_FILE_BYTES = 1_000_000
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
FRAME = re.compile(r'File "([^"]+)", line (\d+), in (\w+)')
# Ways an issue writes a name that is meant as code rather than as an English word.
CODE_LIKE = (
    r"`([A-Za-z_][\w.]*)(?:\([^`\n]*\))?`",  # `name`, `a.b()`
    r"\b([A-Za-z_][\w.]*)\(",  # name(
    r"\b([A-Za-z]\w*_\w+)\b",  # snake_case
    r"\b([A-Z][a-z0-9]+[A-Z]\w*)\b",  # CamelCase
    r"(?:has no attribute|cannot import name|\bname) '([A-Za-z_]\w*)'",  # Python's error messages
)


@dataclass
class Definition:
    path: str  # inside the repository
    name: str  # "parse", or "Parser.parse" for a method
    node: ast.AST
    lines: list[str]

    @property
    def is_stub(self) -> bool:
        """An `@overload` line declares a signature; the real body comes later."""
        return any(ast.unparse(d).rsplit(".", 1)[-1] == "overload" for d in self.node.decorator_list)

    @property
    def start(self) -> int:
        return min([self.node.lineno, *(d.lineno for d in self.node.decorator_list)])

    def code(self, cap: int) -> str:
        """The definition with its decorators, shortened to about `cap` characters."""
        text = textwrap.dedent("\n".join(self.lines[self.start - 1 : self.node.end_lineno]))
        if len(text) <= cap:
            return text
        if isinstance(self.node, ast.ClassDef):  # show what it offers instead of how
            text = "\n".join(
                [f"class {self.node.name}:"]
                + [
                    f"    def {m.name}({ast.unparse(m.args)}): ..."
                    for m in self.node.body
                    if isinstance(m, DEFINITIONS[:2])
                ]
            )
        return text if len(text) <= cap else text[:cap].rsplit("\n", 1)[0] + "\n    # ... cut"


def _read(path: Path, root: Path) -> str | None:
    try:
        # A link may point anywhere on this machine; only follow it inside the checkout.
        if not path.resolve().is_relative_to(root) or path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _parse(text: str) -> tuple[ast.Module, list[str]] | None:
    try:
        with warnings.catch_warnings():  # old code warns about its own string escapes
            warnings.simplefilter("ignore")
            return ast.parse(text), text.split("\n")
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return None


def _any_of(names: Iterable[str]) -> str:
    return "|".join(sorted(map(re.escape, names)))


def _package_dirs(root: Path) -> dict[str, Path]:
    """Name to folder or file, for everything the project can be imported as."""
    found = {}
    for base, needs_init in ((root, True), (root / "src", False)):
        if not base.is_dir():
            continue
        for path in sorted(base.iterdir()):
            name = path.stem if path.suffix == ".py" else path.name
            if not name.isidentifier() or name in NOT_THE_PROJECT or name.startswith(("_", "test_")):
                continue
            if path.suffix == ".py" and path.is_file():
                found[name] = path
            elif path.is_dir() and (path / "__init__.py").is_file():
                found[name] = path
            elif path.is_dir() and not needs_init and any(path.glob("*.py")):
                found[name] = path  # a namespace package
    return found


class _Index:
    """The functions, classes and methods behind a set of names."""

    def __init__(self, repo_dir: str, wanted: Iterable[str]):
        self.root = Path(repo_dir).resolve()
        self.packages = _package_dirs(self.root)
        self.wanted = set(wanted)

    @cached_property
    def files(self) -> list[tuple[str, str, ast.Module, list[str]]]:
        """(path, module name, tree, lines) for the files that concern a wanted name.

        Parsing is slow on a large project (over a minute for 1,500 files), so a
        file is parsed only if its text defines, or an `__init__` mentions, one.
        """
        if not self.wanted:
            return []
        defines = re.compile(rf"\b(?:def|class)[ \t]+(?:{_any_of(self.wanted)})\b")
        mentions = re.compile(rf"\b(?:{_any_of(self.wanted)})\b")
        found = []
        for package in self.packages.values():
            paths = [package] if package.is_file() else sorted(package.rglob("*.py"))
            for path in paths:
                source = _read(path, self.root)
                pattern = mentions if path.name == "__init__.py" else defines
                if source is None or not pattern.search(source) or not (parsed := _parse(source)):
                    continue
                relative = path.relative_to(self.root)
                parts = relative.with_suffix("").parts
                parts = parts[1:] if parts[0] == "src" else parts
                module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
                found.append((relative.as_posix(), module, *parsed))
        return found

    @cached_property
    def definitions(self) -> list[Definition]:
        found = []
        for path, _, tree, lines in self.files:
            for node in tree.body:
                if not isinstance(node, DEFINITIONS):
                    continue
                found.append(Definition(path, node.name, node, lines))
                if isinstance(node, ast.ClassDef):
                    found += [
                        Definition(path, f"{node.name}.{child.name}", child, lines)
                        for child in node.body
                        if isinstance(child, DEFINITIONS)
                    ]
        return [d for d in found if not d.is_stub]

    def public_module(self, name: str) -> str | None:
        """The shortest module `name` can be imported from, preferring what a package re-exports."""
        modules = [module for path, module, tree, _ in self.files if _offers(path, tree, name)]
        return min(modules, key=lambda module: (module.count("."), module), default=None)

    def named(self, name: str) -> list[Definition]:
        """What a name in an issue most likely means."""
        parts = name.split(".")
        if len(parts) > 1 and (method := [d for d in self.definitions if d.name == ".".join(parts[-2:])]):
            return method[:2]
        if top := [d for d in self.definitions if d.name == parts[-1]]:
            return top[:2]
        methods = [d for d in self.definitions if d.name.endswith(f".{parts[-1]}")]
        return methods if len(methods) == 1 else []  # "get" on many classes says nothing

    def framed(self, reported: str, line: int, function: str) -> Definition | None:
        """The definition a traceback line points at, wherever the reporter had it installed."""
        reported = "/" + reported.replace("\\", "/")
        matches = [
            d
            for d in self.definitions
            if d.name.rsplit(".", 1)[-1] == function and reported.endswith("/" + d.path.removeprefix("src/"))
        ]
        # Line numbers move between versions, so they only break ties.
        return next((d for d in matches if d.start <= line <= d.node.end_lineno), matches[0] if matches else None)


def _offers(path: str, tree: ast.Module, name: str) -> bool:
    for node in tree.body:
        if isinstance(node, DEFINITIONS) and node.name == name:
            return True
        if path.endswith("__init__.py") and isinstance(node, ast.ImportFrom):
            if any((alias.asname or alias.name) == name for alias in node.names):
                return True
    return False


def top_packages(repo_dir: str) -> set[str]:
    return set(_package_dirs(Path(repo_dir).resolve()))


def import_lines(repo_dir: str, names: list[str]) -> list[str]:
    """A working `from x import name` line for each name the project offers."""
    return _import_lines(_Index(repo_dir, names), names)


def _import_lines(index: _Index, names: list[str]) -> list[str]:
    lines = []
    for name in names:
        if (module := index.public_module(name)) and (line := f"from {module} import {name}") not in lines:
            lines.append(line)
    return lines


def _names_in(report: BugReport) -> list[str]:
    """Names the issue mentions as code, in order; plain title words if there are none."""
    text = "\n".join([report.title, report.body])
    found = [name for pattern in CODE_LIKE for name in re.findall(pattern, text)]
    for block in code_blocks(report.body) + report.snippets:
        for node in ast.walk(ast.parse(block)):
            if isinstance(node, ast.ImportFrom):
                found += [alias.name for alias in node.names]
            elif isinstance(node, ast.Call):
                found.append(ast.unparse(node.func))
    found = found or re.findall(r"[A-Za-z_]\w{3,}", report.title)
    return list(dict.fromkeys(n.strip(".") for n in found if not n.startswith(("__", "test_"))))


def _style_example(index: _Index, names: list[str]) -> str | None:
    """One short existing test, preferably of something the issue names."""
    mentions = re.compile(rf"\b(?:{_any_of(names)})\b") if names else None
    fallback = None
    for folder in ("tests", "test"):
        for path in sorted((index.root / folder).rglob("test_*.py")):
            source = _read(path, index.root)
            # Once there is a fallback, only a file that mentions a name is worth parsing.
            if source is None or (fallback and not (mentions and mentions.search(source))):
                continue
            tree, lines = _parse(source) or (ast.Module([], []), [])
            for node in tree.body:
                if not (isinstance(node, DEFINITIONS[:2]) and node.name.startswith("test_")):
                    continue
                code = Definition("", node.name, node, lines).code(cap=10_000)
                if len(code) > 600:
                    continue
                found = f"# An existing test, for style ({path.relative_to(index.root).as_posix()})\n{code}"
                if mentions and mentions.search(code):
                    return found
                fallback = fallback or found
    return fallback


def gather_context(repo_dir: str, report: BugReport, limit: int) -> str:
    """Up to `limit` characters: imports, the traceback's code, the named code, one test."""
    names = _names_in(report)
    last_parts = [name.rsplit(".", 1)[-1] for name in names]
    traceback = FRAME.findall(report.body)
    index = _Index(repo_dir, [*last_parts, *(function for _, _, function in traceback)])
    frames = [index.framed(path, int(line), function) for path, line, function in traceback]
    chosen = [d for d in reversed(frames) if d]  # the deepest frame is closest to the bug
    chosen += [d for name in names for d in index.named(name)]

    pieces, used = [], 0

    def add(piece: str) -> bool:
        nonlocal used
        size = len(piece) + (2 if pieces else 0)  # pieces are joined with a blank line
        if used + size > limit:
            return False
        pieces.append(piece)
        used += size
        return True

    imports = _import_lines(index, last_parts)
    if imports:
        add("# Imports that work\n" + "\n".join(imports[:10]))
    shown: list[Definition] = []
    for definition in chosen:
        inside = any(
            s.path == definition.path and s.start <= definition.start and definition.node.end_lineno <= s.node.end_lineno
            for s in shown
        )
        # One third each at most, so a single long definition cannot crowd out the rest.
        if not inside and add(f"# {definition.path}\n{definition.code(max(limit // 3, 200))}"):
            shown.append(definition)
    if pieces and (example := _style_example(index, names)):
        add(example)
    return "\n\n".join(pieces)
