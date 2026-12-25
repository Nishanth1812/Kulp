import pytest

from kulp.analysis.context import gather_context, import_lines, top_packages
from tests.fixtures.fakes import bug_report, write_files

FILLER = "def other():\n    pass\n" * 500
TRACEBACK = 'File "pkg/a.py", line 2, in parse'


def test_context_holds_the_named_function_not_the_whole_file(make_repo):
    repo, _ = make_repo([{"pkg/__init__.py": "", "pkg/a.py": "def parse():\n    return 1\n" + FILLER}])
    ctx = gather_context(str(repo), bug_report(body=TRACEBACK), limit=5_000)
    assert "def parse" in ctx and ctx.count("def other") < 5 and len(ctx) <= 5_000


def test_import_lines(make_repo):
    repo, _ = make_repo([{"pkg/__init__.py": "", "pkg/a.py": "def parse(): ..."}])
    assert import_lines(str(repo), ["parse", "nope"]) == ["from pkg.a import parse"]


def test_import_lines_prefer_the_public_name(tmp_path):
    write_files(
        tmp_path,
        {
            "src/pkg/__init__.py": "from .core.dates import parse\n",
            "src/pkg/core/__init__.py": "",
            "src/pkg/core/dates.py": "def parse(): ...\nclass Date: ...\n",
        },
    )
    assert import_lines(str(tmp_path), ["parse", "Date"]) == [
        "from pkg import parse",
        "from pkg.core.dates import Date",
    ]


def test_top_packages(tmp_path):
    write_files(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "src/inner/__init__.py": "",
            "src/namespace/mod.py": "",
            "single.py": "",
            "setup.py": "",
            "conftest.py": "",
            "test_things.py": "",
            "tests/__init__.py": "",
            "docs/conf.py": "",
            ".venv/lib/__init__.py": "",
        },
    )
    assert top_packages(str(tmp_path)) == {"pkg", "inner", "namespace", "single"}


def test_empty_repository(tmp_path):
    assert top_packages(str(tmp_path)) == set()
    assert import_lines(str(tmp_path), ["parse"]) == []
    assert gather_context(str(tmp_path), bug_report(body=TRACEBACK), limit=5_000) == ""


def project(tmp_path):
    return str(
        write_files(
            tmp_path,
            {
                "src/pkg/__init__.py": "",
                "src/pkg/dates.py": (
                    "import functools\n\n\n"
                    "class Parser:\n"
                    '    """Reads dates."""\n\n'
                    "    @functools.cache\n"
                    "    def parse_date(self, text):\n"
                    "        return text.split('-')\n\n"
                    "    def unrelated(self):\n"
                    "        return 'no'\n\n\n"
                    "def format_date(value):\n"
                    "    return str(value)\n"
                ),
                "src/pkg/broken.py": "def (:\n",
                "tests/test_dates.py": "def test_format():\n    assert format_date(1) == '1'\n",
            },
        )
    )


@pytest.mark.parametrize(
    "body",
    [
        "calling `format_date` gives the wrong result",
        "format_date(x) is wrong",
        "```python\nfrom pkg.dates import format_date\n```",
    ],
)
def test_names_in_the_issue_are_looked_up(tmp_path, body):
    ctx = gather_context(project(tmp_path), bug_report(body=body), limit=5_000)
    assert ctx.startswith("# Imports that work\nfrom pkg.dates import format_date")
    assert "# src/pkg/dates.py\ndef format_date(value):" in ctx and "def unrelated" not in ctx


def test_a_method_comes_with_its_decorator(tmp_path):
    body = 'File "/usr/lib/python3.12/site-packages/pkg/dates.py", line 99, in parse_date'
    ctx = gather_context(project(tmp_path), bug_report(body=body), limit=5_000)
    assert "@functools.cache\ndef parse_date(self, text):" in ctx and "def unrelated" not in ctx


def test_an_existing_test_is_shown_for_style(tmp_path):
    ctx = gather_context(project(tmp_path), bug_report(body="`format_date`"), limit=5_000)
    assert ctx.rstrip().endswith("def test_format():\n    assert format_date(1) == '1'")


def test_plain_title_words_are_used_when_nothing_looks_like_code(tmp_path):
    write_files(tmp_path, {"pkg/__init__.py": "def parse():\n    return 1\n"})
    ctx = gather_context(str(tmp_path), bug_report(title="parse is wrong"), limit=5_000)
    assert "def parse" in ctx


def test_a_large_class_is_shown_as_an_outline(tmp_path):
    methods = "".join(f"    def m{i}(self):\n        return {i}\n" for i in range(100))
    write_files(tmp_path, {"pkg/__init__.py": "class Big:\n" + methods})
    ctx = gather_context(str(tmp_path), bug_report(body="`Big` is wrong"), limit=3_000)
    assert "class Big:" in ctx and "def m1(self): ..." in ctx and "return 1\n" not in ctx
    assert len(ctx) <= 3_000


def test_a_large_function_is_cut(tmp_path):
    write_files(tmp_path, {"pkg/__init__.py": "def parse():\n" + "    x = 1\n" * 900})
    ctx = gather_context(str(tmp_path), bug_report(body="`parse`"), limit=3_000)
    assert "def parse" in ctx and "# ... cut" in ctx and len(ctx) <= 3_000


@pytest.mark.parametrize("limit", [1, 60, 200, 1_000])
def test_the_limit_is_never_passed(tmp_path, limit):
    body = "`format_date` `Parser` parse_date(x)"
    assert len(gather_context(project(tmp_path), bug_report(body=body), limit=limit)) <= limit


def test_files_outside_the_repository_are_never_read(tmp_path):
    secret = write_files(tmp_path / "home", {"secret.py": "def parse():\n    return 'TOKEN'\n"})
    repo = write_files(tmp_path / "repo", {"pkg/__init__.py": ""})
    try:
        (repo / "pkg" / "leak.py").symlink_to(secret / "secret.py")
    except OSError:
        pytest.skip("this machine does not allow symbolic links")
    ctx = gather_context(str(repo), bug_report(body="`parse`"), limit=5_000)
    assert "TOKEN" not in ctx and import_lines(str(repo), ["parse"]) == []


# "command" is an ordinary word, so only the error message marks it as a name.
@pytest.mark.parametrize(
    "body",
    [
        "AttributeError: module 'pkg' has no attribute 'command'",
        "ImportError: cannot import name 'command' from 'pkg'",
        "NameError: name 'command' is not defined",
    ],
)
def test_names_inside_error_messages_are_looked_up(tmp_path, body):
    write_files(tmp_path, {"pkg/__init__.py": "def command():\n    return 1\n"})
    assert "def command" in gather_context(str(tmp_path), bug_report(body=body), limit=5_000)


def test_type_stubs_are_skipped_for_the_real_function(tmp_path):
    source = "from typing import overload\nimport typing as t\n\n\n"
    source += "@overload\ndef command(a: int): ...\n\n\n@t.overload\ndef command(a: str): ...\n\n\n"
    source += "def command(a):\n    return 'real'\n"
    write_files(tmp_path, {"pkg/__init__.py": source})
    ctx = gather_context(str(tmp_path), bug_report(body="`command`"), limit=5_000)
    assert "return 'real'" in ctx and "overload" not in ctx
