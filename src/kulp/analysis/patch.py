"""The two ways of making a fix: one rewritten function, or the culprit undone. No model is asked here."""

import ast
import textwrap
from pathlib import PurePosixPath

from kulp.models import Fix
from kulp.services.gitrepo import changed_paths, commit_files, diff_between, read_file

UNREADABLE = (SyntaxError, ValueError, RecursionError)  # the source is a stranger's, or a model's


def editable(path: str) -> bool:
    """Source a fix may change: Python that is neither a test nor part of building, documenting or CI."""
    parts = PurePosixPath(path).parts
    if not parts or path.startswith("/") or ".." in parts or not path.endswith(".py"):
        return False
    if {"tests", "test", ".github"} & set(parts[:-1]) or parts[0] in ("ci", "docs"):
        return False
    name = parts[-1]
    return not (name.startswith("test_") or name.endswith("_test.py") or name in ("conftest.py", "setup.py", "noxfile.py"))


def _definitions(source: str | None) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every function and method by qualified name. A name defined twice, such as a property and
    its setter, is left out: it cannot be told which one is meant.
    """
    try:
        tree = ast.parse((source or "").removeprefix("\ufeff"))
    except UNREADABLE:
        return {}
    found, twice = {}, set()

    def walk(body: list, prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                marks = (getattr(mark, "id", getattr(mark, "attr", "")) for mark in node.decorator_list)
                if "overload" in marks:  # a type hint, not the code
                    continue
                name = prefix + node.name
                if name in found:
                    twice.add(name)
                found[name] = node

    walk(tree.body, "")
    return {name: node for name, node in found.items() if name not in twice}


def _start(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """The first line of a definition, decorators included."""
    return min([node.lineno, *(mark.lineno for mark in node.decorator_list)])


def changed_definitions(repo_dir: str, head: str, culprit: str) -> list[tuple[str, str, int]]:
    """(path, qualified name, line on `head`) of each function the culprit changed or added."""
    found = []
    for status, path in changed_paths(repo_dir, f"{culprit}^", culprit):
        if status == "D" or not editable(path):
            continue
        before = _definitions(read_file(repo_dir, f"{culprit}^", path))
        after = _definitions(read_file(repo_dir, culprit, path))
        now = _definitions(read_file(repo_dir, head, path))
        for name, node in after.items():
            # Compared as parsed, so a change of layout or comments does not count.
            if name in now and (name not in before or ast.dump(before[name]) != ast.dump(node)):
                found.append((path, name, now[name].lineno))
    return sorted(found, key=lambda place: (place[0], place[2]))


def definition_source(repo_dir: str, path: str, name: str) -> str | None:
    """One function as it is on HEAD, with its decorators."""
    source = read_file(repo_dir, "HEAD", path)
    node = _definitions(source).get(name)
    if node is None:
        return None
    return "\n".join(source.replace("\r\n", "\n").split("\n")[_start(node) - 1 : node.end_lineno])


def _made(repo_dir: str, head: str, files: dict[str, str], source: str) -> Fix:
    diff = diff_between(repo_dir, head, commit_files(repo_dir, head, files))
    return Fix(files=files, diff=diff, source=source)


def replace_definition(repo_dir: str, path: str, name: str, new_source: str) -> Fix:
    """HEAD with one function swapped for `new_source`, which is a model's and is not trusted.

    Raises ValueError, saying why, if it cannot be used.
    """
    if not editable(path):
        raise ValueError(f"{path} is not a file a fix may change")
    source = read_file(repo_dir, "HEAD", path)
    node = _definitions(source).get(name)
    if node is None:
        raise ValueError(f"{path} has no single definition of {name}")
    code = textwrap.dedent(new_source.replace("\r\n", "\n")).strip("\n")
    try:
        body = ast.parse(code).body
    except UNREADABLE as error:
        raise ValueError(f"the new code is not valid Python: {error}") from error
    # Imports are dropped: if one was needed, the test will say so.
    body = [statement for statement in body if not isinstance(statement, ast.Import | ast.ImportFrom)]
    wanted = node.name
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef | ast.AsyncFunctionDef) or body[0].name != wanted:
        raise ValueError(f"reply with the function {wanted} and nothing else")
    new = body[0]

    lines = source.split("\n")
    first = lines[node.lineno - 1]
    indent = first[: len(first) - len(first.lstrip())]
    end = "\r" if "\r\n" in source else ""
    written = code.split("\n")[_start(new) - 1 : new.end_lineno]
    segment = [(indent + line if line.strip() else "") + end for line in written]
    if not new.decorator_list:  # a model often leaves them off; losing @property would break callers
        segment = lines[_start(node) - 1 : node.lineno - 1] + segment
    result = "\n".join(lines[: _start(node) - 1] + segment + lines[node.end_lineno :])

    try:
        same = ast.dump(ast.parse(result.removeprefix("\ufeff"))) == ast.dump(ast.parse(source.removeprefix("\ufeff")))
    except UNREADABLE as error:
        raise ValueError(f"the file would not be valid Python: {error}") from error
    if same:
        raise ValueError("the new code does the same as what is there")
    return _made(repo_dir, "HEAD", {path: result}, "model")


def left_out(repo_dir: str, head: str, revert_sha: str, fix: Fix) -> list[str]:
    """What undoing the culprit changes that `fix` does not carry, tests and prose aside."""
    missed = []
    for _, path in changed_paths(repo_dir, head, revert_sha):
        parts = PurePosixPath(path).parts
        aside = {"tests", "test", "docs", ".github"} & set(parts[:-1]) or parts[-1].startswith("test_")
        if path not in fix.files and not aside and not path.endswith((".md", ".rst")):
            missed.append(path)
    return missed


def revert_fix(repo_dir: str, head: str, revert_sha: str) -> Fix | None:
    """The source changes of the culprit's revert. Its tests and other files stay as they are.

    Nothing is deleted: a module the culprit added is left, and running the tests decides.
    """
    files = {}
    for status, path in changed_paths(repo_dir, head, revert_sha):
        if status != "D" and editable(path) and (text := read_file(repo_dir, revert_sha, path)) is not None:
            files[path] = text
    return _made(repo_dir, head, files, "revert") if files else None
