#!/usr/bin/env python3
"""Offline, independent 500-case pricing regression gate.

This evaluator intentionally owns its rate oracle.  It calls the shipped pure helpers
only to observe a result; expected values are arithmetic over the constants below.
It neither reads credentials nor makes network or provider-client calls.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

SCHEMA = "polytropos.eval-pricing/1"
EPSILON = 1e-10
PROFILES = {"XS": (10_000, 1_000), "S": (40_000, 4_000), "M": (150_000, 15_000),
            "L": (400_000, 40_000), "XL": (1_500_000, 100_000)}


@dataclass(frozen=True)
class Case:
    id: str
    harness: str
    expected: float
    args: tuple[Any, ...]


def _load(root: Path, name: str) -> Any:
    path = root / "bin" / name
    if not path.is_file():
        raise ValueError(f"missing pure pricing helper: {path}")
    spec = importlib.util.spec_from_file_location(f"offline_eval_{name}_{id(root)}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _claude(profile: str, hit: float, rates: tuple[float, float, float]) -> float:
    inp, out = PROFILES[profile]
    return (inp * ((1 - hit) * rates[0] + hit * rates[2]) + out * rates[1]) / 1_000_000


def _tokens(inp: int, out: int, cached: int, writes: int, rates: tuple[float, float, float, float]) -> float:
    return (inp * rates[0] + cached * rates[1] + writes * rates[2] + out * rates[3]) / 1_000_000


def _copilot(profile: str, hit: float, rates: tuple[float, float, float]) -> float:
    inp, out = PROFILES[profile]
    return (inp * ((1 - hit) * rates[0] + hit * rates[1]) + out * rates[2]) / 1_000_000


def build_cases() -> list[Case]:
    cases: list[Case] = []
    def add(harness: str, expected: float, *args: Any) -> None:
        cases.append(Case(f"pricing-{len(cases) + 1:03d}", harness, expected, args))
    # These are transcribed facts, deliberately not loaded from implementation data.
    for i in range(80):
        p, h = tuple(PROFILES)[i % 5], (i % 16) / 20
        add("claude-code", _claude(p, h, (2, 10, .1)), p, "claude-sonnet-5-5", h)
    for i in range(30):
        p, h = tuple(PROFILES)[i % 5], i / 30
        add("claude-code", _claude(p, h, (8, 40, .2)), p, "claude-fable-5-2", h)
    for i in range(40):
        p, h = tuple(PROFILES)[i % 5], i / 40
        add("claude-code", _claude(p, h, (2, 10, .2)), p, "claude-sonnet-5", h)
    for i in range(100):
        size = 272_001 + i if i % 2 else 272_000 - i
        rates = (10, 1, 12.5, 45) if size > 272_000 else (5, .5, 6.25, 30)
        inp, out, cached, writes = 10_000 + 137 * i, 1_000 + 19 * i, 31 * i, 17 * i
        add("codex", _tokens(inp, out, cached, writes, rates), "gpt-5.6-sol", inp, out, cached, writes, size)
    for i in range(40):
        size = 200_001 + 1_800 * i
        rates = (.4, .04, .5, 1.8) if size > 272_000 else (.2, .02, .25, 1.2)
        inp, out, cached, writes = 6_000 + 73 * i, 700 + 7 * i, 11 * i, 5 * i
        add("codex", _tokens(inp, out, cached, writes, rates), "gpt-5.6-luna", inp, out, cached, writes, size)
    added = (("gpt-6.1-sol", (2, .1, 2.5, 10)), ("gpt-6.1-terra", (1, .05, 1.25, 5)),
             ("gpt-6.2-sol", (2, .1, 2.5, 10)), ("gpt-6.2-astra", (8, .4, 10, 40)),
             ("gpt-6.3-astra", (8, .4, 10, 40)))
    for i in range(50):
        model, base = added[i % len(added)]
        size = 272_001 if i % 2 else 100_000
        rates = tuple(x * (2 if n < 3 else 1.5) for n, x in enumerate(base)) if size > 272_000 else base
        inp, out, cached, writes = 12_000 + 83 * i, 900 + 13 * i, 23 * i, 3 * i
        add("codex", _tokens(inp, out, cached, writes, rates), model, inp, out, cached, writes, size)
    for i in range(50):
        inp, out, cached = 4_000 + 59 * i, 300 + 11 * i, 9 * i
        add("codex", _tokens(inp, out, cached, 0, (.2, .02, 0, 1.25)), "gpt-5.4-nano", inp, out, cached, 0, 100_000 + i)
    for i in range(30):
        p, h = tuple(PROFILES)[i % 5], i / 30
        add("copilot", _copilot(p, h, (2, .1, 10)), p, "claude-sonnet-5.5", h)
    copilot = (("claude-fable-5.2", (8, .2, 40)), ("claude-haiku-5.5", (.1, .01, .5)),
               ("gemini-4-argon", (4, .2, 20)), ("gpt-6.2-astra", (8, .4, 40)),
               ("grok-4.5", (2, .5, 6)), ("mai-code-2", (.5, .025, 2.5)))
    for i in range(70):
        model, rates = copilot[i % len(copilot)]
        p, h = ("XS", "S")[i % 2], i / 100
        add("copilot", _copilot(p, h, rates), p, model, h)
    for i in range(10):
        p, h = ("XS", "S")[i % 2], i / 10
        add("copilot", _copilot(p, h, (.1, .01, .5)), p, "gpt-6-luna", h)
    if len(cases) != 500 or len({(c.harness, c.args) for c in cases}) != 500:
        raise ValueError("The pricing gate requires 500 distinct input tuples")
    return cases


def observe(case: Case, modules: dict[str, Any], pricing: dict[str, Any]) -> float:
    if case.harness == "claude-code":
        return modules["claude-code"].est_tick(pricing["claude-code"], *case.args)
    if case.harness == "codex":
        return modules["codex"].cost_tokens(pricing["codex"], *case.args)["usd_api"]
    return modules["copilot"].est_cost(pricing["copilot"], *case.args, today=date(2026, 12, 13))["usd"]


def negative_mutation_detected(modules: dict[str, Any], pricing: dict[str, Any]) -> bool:
    """Prove the comparison rejects a changed input rate without touching disk."""
    sample = build_cases()[0]
    mutated = copy.deepcopy(pricing)
    mutated["claude-code"]["models"]["claude-sonnet-5-5"]["input_per_mtok"] += 1
    mutated_actual = observe(sample, modules, mutated)
    return not (abs(mutated_actual - sample.expected) <= EPSILON)


def evaluate(root: Path) -> dict[str, Any]:
    modules = {"claude-code": _load(root, "aesop_bridge.py"), "codex": _load(root, "codex_pricing.py"),
               "copilot": _load(root, "copilot_pricing.py")}
    pricing = {name: module.load_pricing() for name, module in modules.items()}
    failures, groups = [], {name: {"total": 0, "passed": 0} for name in modules}
    cases = build_cases()
    for case in cases:
        groups[case.harness]["total"] += 1
        try:
            actual = observe(case, modules, pricing)
        except (KeyError, ValueError) as exc:
            actual, ok = f"coverage-miss:{type(exc).__name__}", False
        except Exception as exc:
            actual, ok = f"error:{type(exc).__name__}", False
        else:
            ok = abs(actual - case.expected) <= EPSILON
        groups[case.harness]["passed"] += int(ok)
        if not ok:
            failures.append({"id": case.id, "harness": case.harness, "expected": case.expected, "actual": actual})
    # A comparison that would accept a deliberate price mutation is an invalid gate.
    negative_detected = negative_mutation_detected(modules, pricing)
    return {"schema": SCHEMA, "repo": root.name, "cases": 500, "passed": 500 - len(failures),
            "failed": len(failures), "failures": failures, "groups": groups,
            "negativeMutation": {"case": cases[0].id, "detected": negative_detected},
            "notes": ["Expected values are a local independent oracle; no network, credentials, or clients are used.",
                      "This checks pricing arithmetic and thresholds, not live availability, entitlement, or invoices."]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", action="append", type=Path, help="target export; repeat to compare targets")
    args = parser.parse_args()
    roots = [p.resolve() for p in (args.repo or [Path.cwd()])]
    reports = [evaluate(root) for root in roots]
    output: Any = reports[0] if len(reports) == 1 else {"schema": SCHEMA, "reports": reports}
    print(json.dumps(output, sort_keys=True, allow_nan=False))
    return 0 if all(r["failed"] == 0 and r["negativeMutation"]["detected"] for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
