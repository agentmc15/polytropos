"""Regression checks for the independent evaluation gate itself."""
from __future__ import annotations

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))
try:
    import eval_pricing
finally:
    sys.path.pop(0)


class PricingEvaluationTests(unittest.TestCase):
    def test_matrix_is_exactly_500_independent_cases(self):
        cases = eval_pricing.build_cases()
        self.assertEqual(500, len(cases))
        self.assertEqual(500, len({case.id for case in cases}))
        self.assertEqual(500, len({(case.harness, case.args) for case in cases}))

    def test_mutated_pricing_input_is_rejected(self):
        root = Path(__file__).parent.parent
        modules = {
            "claude-code": eval_pricing._load(root, "aesop_bridge.py"),
            "codex": eval_pricing._load(root, "codex_pricing.py"),
            "copilot": eval_pricing._load(root, "copilot_pricing.py"),
        }
        pricing = {name: module.load_pricing() for name, module in modules.items()}
        self.assertTrue(eval_pricing.negative_mutation_detected(modules, pricing))


    def test_frozen_prices_pass_the_production_gate(self):
        report = eval_pricing.evaluate(Path(__file__).resolve().parents[1])
        self.assertEqual((report["passed"], report["failed"]), (500, 0))
        self.assertTrue(report["negativeMutation"]["detected"])
