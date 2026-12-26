"""Run Kulp on known regressions and score each answer. Calls a real model and needs Docker.

    uv run --env-file .env python evals/run_phase2.py <model> [<out directory>]

Results are added to <out>/results.jsonl as they arrive, so running it again only does what is left
(and retries the runs that ended in an error).
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

CASES = Path(__file__).with_name("phase2.json")
ANSWER = re.compile(r"^Culprit: ([0-9a-f]{12}) ", re.MULTILINE)
KULP = "from kulp.cli import main; raise SystemExit(main())"


def score(code: int, output: str, culprit: str) -> str:
    """right | wrong | not sure | error, from what `kulp run` printed and how it exited."""
    found = ANSWER.search(output)
    if code == 0 and found:
        return "right" if culprit.startswith(found[1]) else "wrong"
    return "not sure" if code == 2 else "error"


def latest(results: Path) -> dict[str, dict]:
    """The last recorded row for each issue."""
    if not results.exists():
        return {}
    return {row["issue"]: row for row in map(json.loads, results.read_text("utf-8").splitlines())}


def run_case(case: dict, model: str, out: Path) -> dict:
    name = "-".join(case["issue"].rsplit("/", 3)[-3::2])  # pyparsing-695
    log = out / f"{name}.log"
    env = {**os.environ, "KULP_MODEL": model, "KULP_WORKDIR": str(out / "work")}
    command = [sys.executable, "-c", KULP, "run", case["issue"], "--ref", case["ref"]]
    start = time.monotonic()
    with log.open("w", encoding="utf-8") as errors:
        try:
            ran = subprocess.run(
                command, env=env, stdout=subprocess.PIPE, stderr=errors, encoding="utf-8", timeout=3600
            )
            code, output = ran.returncode, ran.stdout
        except subprocess.TimeoutExpired:
            code, output = 1, "Error: ran out of time"
    seconds = round(time.monotonic() - start)
    (out / f"{name}.out").write_text(output, "utf-8")
    lines = output.splitlines() or log.read_text("utf-8", errors="replace").splitlines() or [""]
    answer = lines[0] if output else lines[-1]  # an error is the last line of the log
    verdict = score(code, output, case["culprit"])
    return {"issue": case["issue"], "model": model, "verdict": verdict, "answer": answer, "seconds": seconds}


def main(model: str, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    results = out / "results.jsonl"
    cases = json.loads(CASES.read_text("utf-8"))
    for case in cases:
        if latest(results).get(case["issue"], {}).get("verdict", "error") != "error":
            continue
        row = run_case(case, model, out)
        with results.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row) + "\n")
        print(f"{row['verdict']:8} {row['seconds']:5}s {row['issue']}  {row['answer'][:100]}", flush=True)
    verdicts = [row["verdict"] for row in latest(results).values()]
    counts = ", ".join(f"{verdicts.count(v)} {v}" for v in ("right", "wrong", "not sure", "error"))
    print(f"{model}: {counts} (of {len(cases)})")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    slug = re.sub(r"\W+", "-", sys.argv[1])
    default = Path.home() / ".cache" / "kulp" / "evals" / "phase2" / slug
    main(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) == 3 else default)
