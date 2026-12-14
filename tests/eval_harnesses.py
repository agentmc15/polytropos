#!/usr/bin/env python3
"""Run the release gate's mapped offline contracts and emit per-harness evidence JSON."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

SCHEMA = "polytropos.eval-harnesses/1"
HARNESSES = ("claude-code", "codex", "copilot", "cursor")
FAILED_TEST = re.compile(r"^(?:FAIL|ERROR): ([^(\s]+)", re.MULTILINE)


def summarize(report: dict[str, Any], harness: str) -> dict[str, Any]:
    cells = [contract["cells"][harness] for contract in report["contracts"]]
    runs = [cell["run"] for cell in cells if cell["run"]]
    installed = [cell["installed_client"] for cell in cells if cell["installed_client"]]
    states = sorted({state["verdict"] for state in installed})
    mapped = sum(cell["test_count"] for cell in cells)
    ran = sum(run["ran"] for run in runs)
    skipped = sum(run["skipped"] for run in runs)
    failed_test_ids = sorted({
        test_id
        for run in runs
        for test_id in FAILED_TEST.findall(run.get("detail", ""))
    })
    missing = not states or any("missing" in state for state in states)
    outcome = "pass" if mapped and mapped == ran and skipped == 0 and all(run["ok"] for run in runs) and not missing else "fail"
    return {"id": harness, "stubConformance": {"mapped": mapped,
            "ran": ran, "passed": sum(run["ran"] - run["failures"] - run["errors"] - run["skipped"] for run in runs),
            "failed": sum(run["failures"] + run["errors"] for run in runs), "skipped": skipped,
            "unresolved": sum(len(cell["unresolved"]) for cell in cells), "failedTestIds": failed_test_ids},
            "installedClient": {"state": states, "verification": "registry-recorded; no client was spawned"},
            "outcome": outcome}


def evaluate(root: Path) -> dict[str, Any]:
    command = [sys.executable, "-B", "bin/release_gate.py", "contracts", "--run", "--json", "--repo-root", str(root)]
    completed = subprocess.run(command, cwd=root, text=True, capture_output=True, check=False)
    # Some mapped legacy tests deliberately exercise CLI output.  Those tests inherit the
    # gate's stdout, so locate the final release-gate JSON object instead of treating their
    # harmless diagnostic text as a protocol failure.
    decoder = json.JSONDecoder()
    gate = None
    for position, char in enumerate(completed.stdout):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(completed.stdout[position:])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and candidate.get("schema") == "polytropos.release-gate/1":
            gate = candidate
    if gate is None:
        raise RuntimeError("release gate did not emit its contracts JSON report")
    harnesses = [summarize(gate, name) for name in HARNESSES]
    return {"schema": SCHEMA, "repo": root.name, "command": ["python3", "-B", "bin/release_gate.py", "contracts", "--run", "--json"], "exitCode": completed.returncode,
            "harnesses": harnesses, "gate": {"unresolved": gate["unresolved"], "failed": gate["failed"]},
            "notes": ["Each harness runs only mapped in-process unit tests through a stub.",
                      "Installed-client states come from the capability registry and are not evidence of a client run.",
                      "No external provider or harness client is invoked."]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    report = evaluate(parser.parse_args().repo.resolve())
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0 if report["exitCode"] == 0 and not report["gate"]["unresolved"] and not report["gate"]["failed"] and all(h["outcome"] == "pass" for h in report["harnesses"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
