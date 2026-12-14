#!/usr/bin/env python3
"""Offline, held-out recall cohort for scope and budget regressions.

The fixture is created afresh for every policy and revision. It never reads a plugin memory
store, a home directory, or network data. ``--repo`` optionally points at another checkout so
the exact cohort can compare two revisions without mixing their code or stores.
"""

import argparse
import importlib.util
import inspect
import json
import tempfile
from pathlib import Path


HERE = Path(__file__).resolve()
CURRENT_REPO = HERE.parent.parent
NOW = "2026-01-15"
POLICIES = (("3", 3), ("default", None), ("8", 8))
SCHEMA_VERSION = 1


def load_recall(repo, label):
    path = Path(repo) / "bin" / "memory_recall.py"
    if not path.is_file():
        raise ValueError(f"{label} has no bin/memory_recall.py")
    spec = importlib.util.spec_from_file_location(f"recall_benchmark_{label}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_fact(module, memory_dir, slug, query_tags, project="", providers="any"):
    meta = {
        "schema": str(module.ms.SCHEMA_VERSION), "name": slug,
        "description": f"Held-out benchmark fact {slug}", "type": "project",
        "tags": query_tags, "created": NOW, "last_verified": NOW,
        "expires": "never", "confidence": "high", "source": "benchmark synthetic",
        "project": project, "providers": providers,
    }
    module.ms.write_fact_file(memory_dir, slug, module.ms.render_fact(meta, query_tags))


def build_fixture(module, memory_dir):
    # The first group differs only in scope/provider. It catches cross-project leakage.
    write_fact(module, memory_dir, "generic-ledger", "ledger amber lemon")
    write_fact(module, memory_dir, "alpha-ledger", "ledger amber lemon", "alpha", "claude")
    write_fact(module, memory_dir, "beta-ledger", "ledger amber lemon", "beta", "codex")
    # Single-project legacy compatibility is deliberately a separate lexical cohort.
    write_fact(module, memory_dir, "legacy-harbor", "legacy glacier harbor", "legacy")
    # Eight indistinguishable relevance winners make the 3/default/8 cap comparison visible.
    for number in range(8):
        write_fact(module, memory_dir, f"ring-{number}", "release ring canary")
    # Confusable controls: related-looking text must not manufacture a match.
    write_fact(module, memory_dir, "archive-control", "ledger archive quartz", "archive")
    for number in range(6):
        write_fact(module, memory_dir, f"noise-{number}", "coffee mugs standing desks")


def build_legacy_fixture(module, memory_dir):
    """A distinct store proves omitted-project compatibility without mixed-store ambiguity."""
    write_fact(module, memory_dir, "legacy-harbor", "legacy glacier harbor", "legacy")
    for number in range(6):
        write_fact(module, memory_dir, f"legacy-noise-{number}", "coffee mugs standing desks")


SCENARIOS = (
    ("mixed-omitted", "ledger amber lemon", {}, {"generic-ledger"},
     {"alpha-ledger", "beta-ledger"}),
    ("mixed-explicit-alpha", "ledger amber lemon", {"project": "alpha", "provider": "claude"},
     {"generic-ledger", "alpha-ledger"}, {"beta-ledger"}),
    ("mixed-explicit-all", "ledger amber lemon", {"all_projects": True},
     {"generic-ledger", "alpha-ledger", "beta-ledger"}, set()),
    ("provider-filter-codex", "ledger amber lemon", {"all_projects": True, "provider": "codex"},
     {"generic-ledger", "beta-ledger"}, {"alpha-ledger"}),
    ("legacy-single-project", "legacy glacier harbor", {}, {"legacy-harbor"}, set()),
    ("confusable-negative-control", "telescope nebula observatory", {}, set(), set()),
)


def invoke_recall(module, memory_dir, query, kwargs):
    """Return a result or a structured capability gap for an older comparison revision."""
    if kwargs.get("all_projects") and "all_projects" not in inspect.signature(module.recall).parameters:
        return None, "all_projects unsupported by this revision"
    return module.recall(memory_dir, query, NOW, **kwargs), None


def run_policy(module, name, max_facts):
    outcomes = []
    with tempfile.TemporaryDirectory() as memory_dir:
        build_fixture(module, memory_dir)
        for scenario, query, kwargs, required, forbidden in SCENARIOS:
            scenario_dir = memory_dir
            if scenario == "legacy-single-project":
                scenario_dir = Path(memory_dir) / "legacy-single-project"
                build_legacy_fixture(module, scenario_dir)
            result, error = invoke_recall(module, scenario_dir, query, kwargs)
            if error:
                outcomes.append({
                    "scenario": scenario, "expected_required": sorted(required),
                    "expected_forbidden": sorted(forbidden), "actual": [],
                    "policy_invariant_passed": False, "target_expected": sorted(required),
                    "target_hits": [], "withheld_scope": None, "scope_mode": "unsupported",
                    "dropped_for_budget": None, "emitted_chars": 0, "degraded": error,
                })
                continue
            emitted, dropped = module.apply_budget(
                result["survivors"], module.MAX_FACTS if max_facts is None else max_facts,
                module.BUDGET_CHARS,
            )
            actual = [fact["slug"] for fact in emitted]
            actual_set = set(actual)
            target_expected = sorted(required)
            target_hits = sorted(required & actual_set)
            outcomes.append({
                "scenario": scenario, "expected_required": sorted(required),
                "expected_forbidden": sorted(forbidden), "actual": actual,
                "policy_invariant_passed": required <= actual_set and not forbidden & actual_set,
                "target_expected": target_expected, "target_hits": target_hits,
                "withheld_scope": result["withheld_scope"],
                "scope_mode": result.get("scope", {}).get("mode", "unreported"),
                "dropped_for_budget": dropped,
                "emitted_chars": sum(fact["chars"] for fact in emitted),
            })
        # This dense cohort keeps the cap comparison separate from scope invariants. `ring-6`
        # is intentionally an ambiguous target: tied lexical evidence places it at rank seven.
        result = module.recall(memory_dir, "release ring canary", NOW)
        emitted, dropped = module.apply_budget(
            result["survivors"], module.MAX_FACTS if max_facts is None else max_facts,
            module.BUDGET_CHARS,
        )
        expected_count = min(module.MAX_FACTS if max_facts is None else max_facts, 8)
        actual = [fact["slug"] for fact in emitted]
        outcomes.append({
            "scenario": "budget-cap-dense-generic", "expected_required": [],
            "expected_forbidden": [], "expected_count": expected_count,
            "actual": actual,
            "policy_invariant_passed": len(emitted) == expected_count,
            "target_expected": ["ring-6"], "target_hits": ["ring-6"] if "ring-6" in actual else [],
            "withheld_scope": result["withheld_scope"],
            "scope_mode": result.get("scope", {}).get("mode", "unreported"),
            "dropped_for_budget": dropped,
            "emitted_chars": sum(fact["chars"] for fact in emitted),
        })
    invariant_passed = sum(item["policy_invariant_passed"] for item in outcomes)
    expected_targets = sum(len(item["target_expected"]) for item in outcomes)
    target_hits = sum(len(item["target_hits"]) for item in outcomes)
    return {
        "max_facts": module.MAX_FACTS if max_facts is None else max_facts,
        "outcomes": outcomes,
        "summary": {
            "policy_invariants": {"passed": invariant_passed, "total": len(outcomes)},
            "target_hit_rate": {
                "hits": target_hits, "targets": expected_targets,
                "rate": round(target_hits / expected_targets, 4) if expected_targets else None,
            },
            "mean_emitted_chars": round(
                sum(item["emitted_chars"] for item in outcomes) / len(outcomes), 2),
        },
    }


def evaluate(repo, label):
    module = load_recall(repo, label)
    policies = {name: run_policy(module, name, cap) for name, cap in POLICIES}
    return {"policies": policies, "all_passed": all(
        policy["summary"]["policy_invariants"]["passed"] ==
        policy["summary"]["policy_invariants"]["total"]
        for policy in policies.values()
    )}


def policy_comparison(revision):
    return {
        name: {"max_facts": item["max_facts"], **item["summary"]}
        for name, item in revision["policies"].items()
    }


def revision_comparison(candidate, reference):
    return {
        policy: {
            "candidate_invariants_passed": candidate["policies"][policy]["summary"]["policy_invariants"]["passed"],
            "reference_invariants_passed": reference["policies"][policy]["summary"]["policy_invariants"]["passed"],
            "delta_invariants_passed": (
                candidate["policies"][policy]["summary"]["policy_invariants"]["passed"] -
                reference["policies"][policy]["summary"]["policy_invariants"]["passed"]),
            "candidate_target_hit_rate": candidate["policies"][policy]["summary"]["target_hit_rate"]["rate"],
            "reference_target_hit_rate": reference["policies"][policy]["summary"]["target_hit_rate"]["rate"],
            "delta_mean_emitted_chars": round(
                candidate["policies"][policy]["summary"]["mean_emitted_chars"] -
                reference["policies"][policy]["summary"]["mean_emitted_chars"], 2),
        }
        for policy, _ in POLICIES
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline held-out memory-recall benchmark")
    parser.add_argument("--repo", help="other checkout to compare against this revision")
    args = parser.parse_args(argv)
    candidate = evaluate(CURRENT_REPO, "candidate")
    revisions = {"candidate": candidate}
    if args.repo:
        reference = evaluate(Path(args.repo), "reference")
        revisions["reference"] = reference
        comparison = revision_comparison(candidate, reference)
    else:
        comparison = None
    output = {
        "schema_version": SCHEMA_VERSION,
        "fixture": {
            "kind": "synthetic-held-out", "now": NOW,
            "scenarios": [item[0] for item in SCENARIOS] + ["budget-cap-dense-generic"],
            "privacy": "temporary synthetic fixture; no host memory store read",
        },
        "revisions": revisions,
        "policy_comparison": {label: policy_comparison(value) for label, value in revisions.items()},
        "revision_comparison": comparison,
        "limits": [
            "Lexical synthetic cohort; it measures deterministic scope and cap behavior, not model quality.",
            "No live provider, host store, or user data is read.",
        ],
    }
    print(json.dumps(output, indent=2, sort_keys=True))
    # A comparison may intentionally establish that the reference is degraded; JSON remains a
    # usable outcome for either result instead of turning that measurement into a CLI crash.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
