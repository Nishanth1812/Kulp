import ast

import pytest

from kulp.analysis.extract import code_blocks, fenced_blocks, traceback_error, worked_version, wrap_snippet


def test_traceback_error_takes_the_last_one():
    assert traceback_error("KeyError: 'a'\n...\nValueError: bad date") == ("ValueError", "bad date")


TRACEBACK = """It crashes:
```
Traceback (most recent call last):
  File "a.py", line 1, in <module>
    parse("x")
    ^^^^^^^^^^
dates.errors.BadDate: cannot read 'x'
```
"""


@pytest.mark.parametrize(
    "text, want",
    [
        (TRACEBACK, ("BadDate", "cannot read 'x'")),
        (TRACEBACK.replace("\n", "\r\n"), ("BadDate", "cannot read 'x'")),
        ("> Traceback (most recent call last):\n>   File 'a'\n> StopIteration", ("StopIteration", None)),
        ("E   TypeError: nope", ("TypeError", "nope")),
        ("`ValueError: bad`", ("ValueError", "bad")),
        ("Exception: boom", ("Exception", "boom")),
        ("AssertionError", ("AssertionError", None)),
    ],
)
def test_traceback_error_reads_what_people_paste(text, want):
    assert traceback_error(text) == want


@pytest.mark.parametrize(
    "text",
    [
        "it just looks wrong",
        "",
        "Error: Invalid value for '--count'",  # a program's own output, not a Python exception
        "I expected a ValueError: but nothing happens",
    ],
)
def test_no_traceback(text):
    assert traceback_error(text) == (None, None)


@pytest.mark.parametrize(
    "text",
    [
        "worked in 1.2.3",
        "This worked fine with v1.2.3",
        "regression since 1.2.3",
        "It used to work in version 1.2.3.",
        "this works with click 1.2.3 but not with the latest",
        "After upgrading from 1.2.3 to 2.0 it fails",
        "Last working version: `1.2.3`",
        "Worked in 1.2.3 but doesn't work in 1.3.0",
    ],
)
def test_worked_version(text):
    assert worked_version(text).lstrip("v") == "1.2.3"


@pytest.mark.parametrize(
    "text",
    [
        "python 3.12 on windows",
        "It works on Python 3.12",
        "This doesn't work in 1.2.3",
        "Stopped working in 2.0.0",
        "It no longer works with 2.0.0",
        "never worked with 1.2.3",
        "it worked before",
        "",
    ],
)
def test_worked_version_ignores_unrelated_numbers(text):
    assert worked_version(text) is None


def test_code_blocks_strip_prompts_and_skip_shell():
    assert code_blocks("```\n>>> parse('x')\n```\n```bash\npip install a\n```") == ["parse('x')\n"]


@pytest.mark.parametrize(
    "text, want",
    [
        ("```python\r\nimport a\r\n```", ["import a\n"]),
        (">>> nothing fenced", []),
        ("```pycon\n>>> for i in x:\n...     f(i)\n1\n2\n```", ["for i in x:\n    f(i)\n"]),
        ("1. run\n\n   ```py\n   a()\n   ```", ["a()\n"]),
        ("~~~python\na()\n~~~", ["a()\n"]),
        ("````python\ns = '''\n```\n'''\n````", ["s = '''\n```\n'''\n"]),
        (TRACEBACK, []),
        ("```\n# only a comment\n```", []),
        ("```\nls\n```\n```sh\nls\n```", ["ls\n"]),
        ("```python\nunclosed()", []),
    ],
)
def test_code_blocks(text, want):
    assert code_blocks(text) == want


def test_fenced_blocks_keep_the_language():
    assert fenced_blocks("```Python\na\n```\n```\nb\n```") == [("python", "a\n"), ("", "b\n")]


def test_wrap_snippet_is_a_valid_test():
    test = wrap_snippet("import a\na.parse('x')\n", "tests/test_kulp_1.py")
    assert test.path == "tests/test_kulp_1.py"
    assert ast.parse(test.code) and test.code.startswith("def test_kulp_issue")
    assert "    import a\n" in test.code and test.code.endswith("\n")


def run(snippet):
    namespace = {"__name__": "test_kulp_1"}
    exec(compile(wrap_snippet(snippet, "p").code, "p", "exec"), namespace)
    return namespace["test_kulp_issue"]


def test_a_failing_import_fails_the_test_not_the_file():
    test = run("import no_such_module_at_all\n")  # loading the file must work
    with pytest.raises(ModuleNotFoundError):
        test()


def test_main_guard_still_runs():
    with pytest.raises(KeyError):
        run("if __name__ == '__main__':\n    raise KeyError('ran')\n")()


def test_multiline_strings_are_not_changed():
    run('s = """a\nb"""\nassert s == "a\\nb"\n')()


def test_imports_that_must_stay_at_the_top_stay_there():
    code = wrap_snippet("from __future__ import annotations\nfrom math import *\nprint(pi)\n", "p").code
    assert code.startswith("from __future__ import annotations\nfrom math import *\n")
    run("from math import *\nassert pi > 3\n")()


def test_snippet_of_only_star_imports_is_still_valid():
    run("from math import *\n")()


HEADER = "Traceback (most recent call last):\n"


def test_traceback_quoted_several_levels_deep():
    text = '> > > Traceback (most recent call last):\n> > >   File "n.py", line 5\n> > > AssertionError\n'
    assert traceback_error(text) == ("AssertionError", None)


@pytest.mark.parametrize(
    "text",
    [
        HEADER + "```\n\nI already checked the path.\n\nNote: it used to import\n",  # the traceback was cut off
        "  | " + HEADER + '  |   File "a.py", line 1\n  | KeyError: \'c\'\n  +----\n',  # an exception group
    ],
)
def test_nothing_is_reported_when_the_last_line_is_not_there(text):
    assert traceback_error(text) == (None, None)


def test_bold_marks_are_not_part_of_the_message():
    assert traceback_error("**\nAttributeError: no attribute 'encode'**") == ("AttributeError", "no attribute 'encode'")


@pytest.mark.parametrize(
    "text, want",
    [
        # A traceback inside a list item: every line of it is indented.
        (
            "1. Run it:\n\n   ```\n   Traceback (most recent call last):\n     File \"a.py\", line 1\n"
            "       parse('x')\n   ValueError: bad date\n   ```\n\nExpected: a date\n",
            ("ValueError", "bad date"),
        ),
        # A cut-off traceback: the prose after the gap is not the exception.
        ('Traceback (most recent call last):\n  File "a.py", line 1\n\nExpected: a date\n', (None, None)),
        (
            'Traceback (most recent call last):\n  File "a.py", line 1\n\nExpected: a date\nTypeError: no\n',
            ("TypeError", "no"),
        ),
    ],
)
def test_prose_near_a_traceback_is_not_read_as_the_error(text, want):
    assert traceback_error(text) == want


def test_a_pytest_test_written_by_the_reporter_is_actually_run():
    test = wrap_snippet("import pkg\n\ndef test_bug():\n    pkg.parse('x')\n", "test_kulp_1.py")
    ran = []
    namespace = {}
    exec(test.code.replace("import pkg", "pkg = fake"), {"fake": type("P", (), {"parse": ran.append})}, namespace)
    namespace["test_kulp_issue"]()
    assert ran == ["x"]


def test_a_reporters_test_that_needs_fixtures_is_not_called():
    test = wrap_snippet("def test_bug(tmp_path):\n    raise AssertionError\n", "test_kulp_1.py")
    namespace = {}
    exec(test.code, {}, namespace)
    namespace["test_kulp_issue"]()
