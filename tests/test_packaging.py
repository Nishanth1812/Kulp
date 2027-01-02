"""What the hosted page is built from."""

import ast
import json
import re
import runpy
import sys
import tomllib
from pathlib import Path

import pytest
from flask import Flask

from kulp.web.app import HOSTED

ROOT = Path(__file__).parents[1]
SETTINGS = {
    "DATABASE_URL": "postgres://db",  # nothing connects until a page is asked for
    "KULP_WEB_PASSWORD": "correct horse battery",
    "KULP_SECRET_KEY": "k" * 64,
    "KULP_DISPATCH_REPO": "o/demo",
    "KULP_DISPATCH_TOKEN": "tok",
}


@pytest.fixture
def entry(monkeypatch):
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "path", list(sys.path))
    return lambda: runpy.run_path(str(ROOT / "app.py"))


def test_the_entry_point_holds_the_page_and_finds_the_code_itself(entry):
    app = entry()["app"]
    assert isinstance(app, Flask) and app.config["SESSION_COOKIE_SECURE"] is True
    assert sys.path[0] == str(ROOT / "src")  # the host may install the dependencies and not Kulp


def test_the_host_can_find_the_app_without_running_the_file():
    # Vercel reads app.py before building it and only sees a name assigned at the top level, not inside `try`.
    body = ast.parse((ROOT / "app.py").read_text(encoding="utf-8")).body
    assert "app" in [getattr(name, "id", None) for node in body if isinstance(node, ast.Assign) for name in node.targets]


def test_the_entry_point_says_what_is_missing(entry, monkeypatch):
    monkeypatch.delenv("KULP_SECRET_KEY")
    app = entry()["app"]
    client = app.test_client()
    assert client.get("/health").get_json()["ok"] is False
    assert "KULP_SECRET_KEY" in client.get("/").get_data(as_text=True)


def test_the_host_installs_only_what_the_page_needs():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    names = {line.split("[")[0].split(">")[0] for line in project["project"]["dependencies"]}
    assert names == {"flask", "psycopg", "pydantic"}


def test_the_host_leaves_out_only_what_the_page_does_not_read():
    config = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
    left_out = config["functions"]["app.py"]["excludeFiles"].strip("{}").split(",")
    assert {"tests/**", "docs/**", "evals/**", "bench/**"} <= set(left_out)
    assert not any(pattern.startswith(("app", "**")) or pattern == "src/**" for pattern in left_out)
    assert "src/kulp/graph.py" in left_out
    assert len(config["functions"]["app.py"]["excludeFiles"]) <= 256  # Vercel refuses the whole deployment over this


def test_the_setup_guide_names_every_setting_the_deployment_reads():
    workflows = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "deploy" / "workflows").glob("*.yml"))
    names = set(re.findall(r"(?:secrets|vars)\.(\w+)", workflows)) | set(HOSTED)
    guide = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
    assert names and not sorted(name for name in names if f"`{name}`" not in guide)


def test_the_host_is_told_what_this_is_and_where_to_run_it():
    config = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
    assert config["framework"] == "flask"  # a stray package.json must not make it a Node project
    assert config["regions"] == ["sin1"]  # beside the database
    # No previews: every branch is off, and a branch that any rule turns on is deployed.
    assert config["git"]["deploymentEnabled"] == {"**": False, "main": True}


def test_a_deploy_from_this_folder_uploads_no_secrets():
    # Vercel's own list leaves `.env` in.
    skipped = (ROOT / ".vercelignore").read_text(encoding="utf-8").splitlines()
    assert ".env*" in skipped
    needed = ("app.py", "src", "pyproject.toml", "uv.lock", "vercel.json", "README.md", ".python-version")
    assert not [line for line in skipped if line.strip("/") in needed or line in ("*", "/*")]
