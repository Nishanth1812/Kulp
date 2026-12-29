"""The workflows run with secrets on text that strangers wrote, so what they may do is pinned down here.

Read as text: a YAML library would be one more dependency for a few lines.
"""

import re
from pathlib import Path

import pytest

from kulp.config import PROVIDERS

FOLDER = Path(__file__).parents[1] / "deploy" / "workflows"
RUN = (FOLDER / "kulp-run.yml").read_text(encoding="utf-8")
RESUME = (FOLDER / "kulp-resume.yml").read_text(encoding="utf-8")
BOTH = pytest.mark.parametrize("text", [RUN, RESUME], ids=["run", "resume"])


def run_lines(text: str) -> list[str]:
    """Every line of shell, from `run:` on one line or from a `run: |` block."""
    lines, inside = [], None
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        if inside is not None and (not line.strip() or indent > inside):
            lines.append(line)
            continue
        inside = None
        if found := re.match(r"(\s*(?:- )?)run:\s*(.*)", line):
            if found[2].startswith(("|", ">")):
                inside = len(found[1])
            else:
                lines.append(found[2])
    return lines


@BOTH
def test_nothing_from_outside_is_written_into_a_script(text):
    shell = run_lines(text)
    assert any("kulp " in line for line in shell)  # the check below is looking at something
    assert not any("${{" in line for line in shell)


def test_only_adding_the_kulp_label_starts_a_run():
    assert re.search(r"on:\n  issues:\n    types: \[labeled\]\n\n", RUN)
    assert "if: github.event.label.name == 'kulp'" in RUN


def test_only_a_resume_signal_posts():
    assert re.search(r"on:\n  repository_dispatch:\n    types: \[kulp-resume\]\n\n", RESUME)


@pytest.mark.parametrize(
    "text,group,minutes",
    [(RUN, "kulp-issue-${{ github.event.issue.number }}", 90),
     (RESUME, "kulp-run-${{ github.event.client_payload.run_id }}", 15)],
    ids=["run", "resume"],
)  # fmt: skip
def test_one_job_at_a_time_and_not_for_ever(text, group, minutes):
    # On the job, not the workflow: there, adding another label would push a waiting run out of the queue.
    assert f"    concurrency:\n      group: {group}\n" in text and "\nconcurrency:" not in text
    assert f"    timeout-minutes: {minutes}\n" in text


@BOTH
def test_actions_are_pinned_and_the_checkout_leaves_no_token(text):
    used = re.findall(r"uses: (\S+)", text)
    assert used and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action) for action in used)
    assert "persist-credentials: false" in text and "ref: v0.4.0\n" in text
    assert "write" not in text.partition("permissions:")[2].partition("jobs:")[0]


def test_the_job_that_reads_strangers_text_holds_no_token_that_can_write():
    assert "KULP_GITHUB_TOKEN" not in RUN and "GITHUB_TOKEN: ${{ github.token }}" in RUN
    assert "permissions:\n  contents: read\n  issues: read\n" in RUN


def test_each_job_gets_only_the_secrets_it_needs():
    keys = {key for _, key in PROVIDERS.values()}
    assert set(re.findall(r"secrets\.(\w+)", RUN)) == keys | {
        "DATABASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"
    }  # fmt: skip
    assert set(re.findall(r"secrets\.(\w+)", RESUME)) == {"DATABASE_URL", "KULP_GITHUB_TOKEN"}


def test_a_run_that_cannot_be_reviewed_is_not_started():
    assert '"${DATABASE_URL:?' in RUN and '"${KULP_WEB_URL:?' in RUN
