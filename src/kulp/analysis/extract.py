"""Read facts out of issue text with code, so the model is not needed for them."""

import ast
import re
import textwrap

from kulp.models import ReproTest

PYTHON = ("", "python", "py", "python3", "pycon")
FENCE = re.compile(
    r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w+-]*)[^\n]*\n(.*?)^[ \t]*\1", re.DOTALL | re.MULTILINE
)
# A bare "Error:" is left out: programs print it, Python does not raise it.
ERROR_LINE = re.compile(
    r"^[ \t`]*(?:E[ \t]+)?((?:\w+\.)*(?:\w+(?:Error|Exception)|Exception))(?::[ \t]*([^\n]*?))?[`]*$", re.MULTILINE
)
# The line that ends a traceback: not indented, a class name, then perhaps a message.
TRACEBACK_END = re.compile(r"((?:\w+\.)*[A-Z]\w*)(?::[ \t]*(.*))?")

VERSION = r"`?(v?\d+(?:\.\d+)+(?:(?:a|b|rc|\.post|\.dev)\d+)?)"
NOT_A_VERSION_OF_THE_PROJECT = r"(?!(?:python|py|windows|macos|ubuntu|linux|node)\b)"
WORKED = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"\bwork(?:s|ed|ing)?(?:[ \t]+{NOT_A_VERSION_OF_THE_PROJECT}[a-z]+){{0,3}}?"
        rf"[ \t]+(?:in|with|on|before|until|up to)[ \t]+(?:version[ \t]+)?"
        rf"(?:{NOT_A_VERSION_OF_THE_PROJECT}[\w-]+[ \t]+)?{VERSION}",
        rf"\bregress\w*[ \t]+(?:since|from|after)[ \t]+(?:version[ \t]+)?{VERSION}",
        rf"\b(?:upgrad|updat)\w*[ \t]+from[ \t]+(?:version[ \t]+)?{VERSION}",
        rf"\blast[ \t]+(?:working|good)(?:[ \t]+version)?[ \t]*(?:was|is|:)?[ \t]*{VERSION}",
    )
]
NEGATED = re.compile(r"(?:\bnot|n['’]t|\bnever|\bstopped|\bno longer)[ \t]+(?:\w+[ \t]+)?$", re.IGNORECASE)


def fenced_blocks(text: str) -> list[tuple[str, str]]:
    """Every complete ``` block, as (language, content)."""
    blocks = FENCE.findall(text.replace("\r\n", "\n"))
    return [(language.lower(), textwrap.dedent(content)) for _, language, content in blocks]


def _without_prompts(block: str) -> str:
    """Turn a pasted `>>>` session back into code, dropping what it printed."""
    lines = block.split("\n")
    if not any(line.startswith(">>>") for line in lines):
        return block
    return "".join(line[4:] + "\n" for line in lines if line.startswith((">>>", "...")))


def code_blocks(text: str) -> list[str]:
    """The fenced blocks that are runnable Python."""
    found = []
    for language, content in fenced_blocks(text):
        if language not in PYTHON:
            continue
        code = _without_prompts(content)
        try:
            body = ast.parse(code).body
        except (SyntaxError, ValueError, RecursionError, MemoryError):  # issue text can be anything
            continue
        if body:
            found.append(code)
    return found


def _last_line_of(traceback: str, indent: str) -> re.Match | None:
    """The exception line: the first one after the header that is not an indented frame.

    `indent` is the header's own, for a traceback pasted inside a list item.
    """
    for line in traceback.split("\n")[1:]:
        line = line.removeprefix(indent)
        if not line.strip():  # the frames ran out before an exception line: the paste was cut
            return None
        if not line[0].isspace():
            return TRACEBACK_END.fullmatch(line)
    return None


def traceback_error(text: str) -> tuple[str | None, str | None]:
    """The exception type (without its module) and message that the issue reports."""
    text = re.sub(r"(?m)^(?:>[ \t]?)+", "", text.replace("\r\n", "\n"))  # quoted text
    *before, after = text.split("Traceback (most recent call last):")
    # The last traceback wins; without one, the last line that names an error.
    end = None
    if before:
        header_line = before[-1].rpartition("\n")[2]
        end = _last_line_of(after, header_line[: len(header_line) - len(header_line.lstrip())])
    if end is None:
        lines = list(ERROR_LINE.finditer(text))
        end = lines[-1] if lines else None
    if end is None:
        return None, None
    return end[1].rpartition(".")[2], (end[2] or "").strip().removesuffix("**") or None


def worked_version(text: str) -> str | None:
    """A version the reporter says did not have the bug."""
    for pattern in WORKED:
        for match in pattern.finditer(text):
            if not NEGATED.search(text[: match.start()][-30:]):
                return match[1]
    return None


def _is_main_guard(node: ast.stmt) -> bool:
    return isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"


def wrap_snippet(snippet: str, path: str) -> ReproTest:
    """Make the issue's own snippet into a test, without changing what it does.

    Everything goes inside the test function, so a failing import fails the test
    and does not stop the file from loading.
    """
    top, body = [], []
    for node in ast.parse(snippet).body:
        if isinstance(node, ast.ImportFrom) and (
            node.module == "__future__" or any(alias.name == "*" for alias in node.names)
        ):  # Python allows these only at the top of a file
            top.append(node)
        elif _is_main_guard(node):  # inside a test the guard would be false and the code would not run
            body.extend(node.body)
        else:
            body.append(node)
    top.sort(key=lambda node: node.module != "__future__")
    test = ast.parse("def test_kulp_issue():\n    pass")
    # A reporter may paste a whole pytest test; defining it here would not run it.
    calls = [
        ast.parse(f"{node.name}()").body[0]
        for node in body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_") and not node.args.args
    ]
    test.body[0].body = [*body, *calls] or test.body[0].body
    test.body[0:0] = top
    return ReproTest(path=path, code=ast.unparse(test) + "\n")
