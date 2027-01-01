"""Turn a results file into the tables. Every number comes from the file.

    uv run python -m bench.report bench/results/kulpbench.jsonl --weak <provider:model> --strong <provider:model>
"""

import argparse
from collections import Counter
from pathlib import Path
from statistics import mean

from bench.dataset import Entry, load
from bench.run import Result, read_results

SYSTEMS = ("kulp", "llm_rank", "plain_bisect", "bare")
WRITES_TEST = ("kulp", "bare")
NAMES_COMMIT = ("kulp", "llm_rank", "plain_bisect")
TARGET = 0.10  # how far behind the strong model the weak one may be
COLUMNS = {
    "reproduction": "Reproduced",
    "false_reproduction": "Wrong reproduction",
    "culprit_accuracy": "Right commit",
    "wrong_culprit": "Wrong commit",
    "build_recovery": "Builds recovered",
    "cost": "Cost per issue",
}


def _share(count: int, of: int) -> float | None:
    return count / of if of else None


def _score(
    system: str, rows: list[Result], entries: dict[str, Entry], cases: int
) -> dict[str, float | None]:
    """`cases` is what was asked: one with no answer counts as unsolved."""
    named = [row for row in rows if row.culprit_sha]
    right = sum(row.culprit_sha == entries[row.id].culprit_sha for row in named)
    writes, names = system in WRITES_TEST, system in NAMES_COMMIT
    failed_plain = [dated for row in rows for _, plain, dated in row.commits if not plain]
    costs = [row.cost_usd for row in rows if row.cost_usd is not None]
    return {
        "cases": cases,
        "reproduction": _share(sum(row.fail_to_pass for row in rows), cases) if writes else None,
        "false_reproduction": _share(sum(row.reproduced and not row.fail_to_pass for row in rows), cases)
        if writes
        else None,
        "culprit_accuracy": _share(right, cases) if names else None,
        "wrong_culprit": _share(len(named) - right, cases) if names else None,
        "build_recovery": _share(sum(failed_plain), len(failed_plain)),
        "cost": mean(costs) if costs else None,
    }


def _answers(results: list[Result], entries: list[Entry]) -> dict[tuple[str, str], list[Result]]:
    """The rows that are answers, by system and model."""
    known = {entry.id for entry in entries}
    found: dict[tuple[str, str], list[Result]] = {}
    for row in results:
        if not row.infra_error and row.id in known:
            found.setdefault((row.system, row.model), []).append(row)
    return found


def metrics(results: list[Result], entries: list[Entry]) -> dict[tuple[str, str], dict[str, float | None]]:
    by_id = {entry.id: entry for entry in entries}
    return {key: _score(key[0], rows, by_id, len(entries)) for key, rows in _answers(results, entries).items()}


def gap(
    results: list[Result], entries: list[Entry], weak: str, strong: str, system: str = "kulp"
) -> dict[str, float | None]:
    """Weak minus strong, on the cases both finished."""
    by_id = {entry.id: entry for entry in entries}
    answers = _answers(results, entries)
    rows = {model: {row.id: row for row in answers.get((system, model), [])} for model in (weak, strong)}
    shared = rows[weak].keys() & rows[strong].keys()
    low, high = (_score(system, [rows[model][one] for one in shared], by_id, len(shared)) for model in (weak, strong))
    found = {name: None if None in (low[name], high[name]) else low[name] - high[name] for name in COLUMNS}
    return {"cases": len(shared), **found}


def failure_cause(result: Result, entry: Entry) -> str:
    """Why a case was not fully solved, or "" if it was."""
    writes, names = result.system in WRITES_TEST, result.system in NAMES_COMMIT
    if writes and not result.fail_to_pass:
        reason = result.reason.lower()
        if "could not install" in reason:
            return "install_failed"
        if "found no release" in reason or "found no good" in reason:
            return "no_good_point"
        return "not_reproduced"
    if not names or result.culprit_sha == entry.culprit_sha:
        return ""
    if result.culprit_sha:
        return "wrong_culprit"
    for words, cause in (
        ("revert conflicts", "revert_conflict"),
        ("flaky", "flaky"),
        ("no good point", "no_good_point"),
        ("found no release", "no_good_point"),
        ("could not be installed", "install_failed"),
        ("could not install", "install_failed"),
    ):
        if words in result.reason:
            return cause
    return "other"


def _by_confirmation(results: list[Result], entries: list[Entry]) -> list[str]:
    """Commits named, apart for the cases whose answer undoing it could not show: Kulp names none it cannot undo."""
    if all(entry.confirmed for entry in entries):
        return []
    by_id = {entry.id: entry for entry in entries}
    heads = ["System", "Model", "Confirmed: right", "Confirmed: wrong", "Not confirmed: right", "Not confirmed: wrong"]
    lines = ["", "**Commits named, by how the case was confirmed**", ""]
    lines += [f"| {' | '.join(heads)} |", f"|{'---|' * len(heads)}"]
    answers = _answers(results, entries)
    for system, model in sorted(answers, key=lambda key: (SYSTEMS.index(key[0]), key[1])):
        if system not in NAMES_COMMIT:
            continue
        cells = [system, model]
        for confirmed in (True, False):
            rows = [row for row in answers[(system, model)] if by_id[row.id].confirmed == confirmed]
            right = sum(row.culprit_sha == by_id[row.id].culprit_sha for row in rows)
            wrong = sum(bool(row.culprit_sha) for row in rows) - right
            cells += [f"{right} of {len(rows)}", f"{wrong} of {len(rows)}"]
        lines.append(f"| {' | '.join(cells)} |")
    return lines


def _shown(name: str, value: float | None) -> str:
    if value is None:
        return "-"
    return f"${value:.2f}" if name == "cost" else f"{value:.0%}"


def render(results: list[Result], entries: list[Entry], weak: str, strong: str) -> str:
    """The report, in Markdown."""
    lines = []
    if unchecked := sum(not entry.verified_by_hand for entry in entries):
        lines += [f"**Provisional:** {unchecked} of the {len(entries)} cases have not been checked by hand.", ""]
    heads = ["System", "Model", "Cases", *COLUMNS.values()]
    lines += [f"| {' | '.join(heads)} |", f"|{'---|' * len(heads)}"]
    scored = metrics(results, entries)
    for (system, model), rows in sorted(_answers(results, entries).items()):
        if missing := len(entries) - len({row.id for row in rows}):
            lines[:0] = [f"**Incomplete:** {system} with {model} has no answer for {missing} cases: counted as unsolved.", ""]
    for system, model in sorted(scored, key=lambda key: (SYSTEMS.index(key[0]), key[1])):
        found = scored[(system, model)]
        cells = [system, model, str(found["cases"]), *(_shown(name, found[name]) for name in COLUMNS)]
        lines.append(f"| {' | '.join(cells)} |")

    lines += _by_confirmation(results, entries)
    apart = gap(results, entries, weak, strong)
    lines += ["", f"**Weak model against strong**, Kulp, {apart['cases']} shared cases (weak minus strong):", ""]
    for name, sign in (("reproduction", 1), ("culprit_accuracy", 1), ("wrong_culprit", -1)):
        if (value := apart[name]) is None:
            lines.append(f"- {COLUMNS[name]}: no shared cases")
            continue
        met = sign * value >= (-TARGET if sign == 1 else 0) - 1e-9
        target = "within 10 points" if sign == 1 else "no higher"
        lines.append(f"- {COLUMNS[name]}: {value * 100:+.0f} points (target {target}: {'met' if met else 'missed'})")

    by_id = {entry.id: entry for entry in entries}
    causes = Counter(
        (row.system, row.model, cause)
        for rows in _answers(results, entries).values()
        for row in rows
        if (cause := failure_cause(row, by_id[row.id]))
    )
    lines += ["", "**Why cases were not solved**", "", "| System | Model | Cause | Cases |", "|---|---|---|---|"]
    lines += [f"| {system} | {model} | {cause} | {count} |" for (system, model, cause), count in sorted(causes.items())]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bench.report")
    parser.add_argument("results", type=Path)
    parser.add_argument("--weak", required=True)
    parser.add_argument("--strong", required=True)
    parser.add_argument("--entries", type=Path, default=Path(__file__).with_name("kulpbench.jsonl"))
    parser.add_argument("--unverified", action="store_true", help="include cases nobody has checked: a trial")
    args = parser.parse_args(argv)
    entries = load(args.entries, args.unverified)
    print(render(read_results(args.results), entries, args.weak, args.strong))


if __name__ == "__main__":
    main()
