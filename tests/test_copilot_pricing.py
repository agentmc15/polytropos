"""Stdlib unittest regression suite for bin/copilot_pricing.py.

bin/ is not a package; copilot_pricing.py is loaded via importlib by absolute path
computed from this file's own location, per PLAN.md D2 (same convention as
tests/test_aesop_bridge.py).

All pricing numbers used here are a synthetic fixture (deliberately fake, round
numbers) so this file never needs updating when data/pricing.copilot.json's real
prices change, and so nothing here could be mistaken for a real price. Crucially the
fixture's billing_unit.usd_per_credit is 0.5 -- NOT the real AIC rate -- to prove the
USD<->AIC conversion is derived from the pricing dict at run time, never hardcoded.
The only place this file touches the real data/pricing.copilot.json is the live-data
structural test and the CLI smoke test, both of which assert shape only (types,
required keys, positivity, vocabulary membership) -- never a price value.

No wall-clock assertions: every call that can be affected by promo logic passes
`today` explicitly as a `datetime.date`.
"""

import contextlib
import copy
import importlib.util
import io
import json
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, BIN_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cp = _load("copilot_pricing")
prefs = _load("copilot_prefs")


# ---- synthetic fixture --------------------------------------------------------------------
#
# Deliberately fake, round numbers.
#   - billing_unit.usd_per_credit = 0.5 (real value is nowhere near this).
#   - fake-cheap: plain model, no long_context/promo/cache_write, tier "cheap".
#   - fake-strong-lc: long_context model (threshold 100000, doubled rates), tier "strong".
#   - fake-promo: promo model (until 2030-01-01, far in the future -- never the real
#     clock) that also carries a cache_write_per_mtok, which must have zero effect on
#     the estimate.
#   - plans: "planA" has a fixed allowance (1000), "planB" has a null allowance.
#   - task_profiles: "S" is small (below the long-context threshold), "T" sits exactly
#     AT the long-context threshold (must still use base rates), "T_PLUS" sits above it
#     (must use long_context rates for the whole estimate).

FIXTURE = {
    "cached_date": "2020-01-01",
    "billing_unit": {
        "name": "AIC",
        "usd_per_credit": 0.5,
        "note": "Fixture unit -- deliberately not the real 0.01 rate.",
    },
    "plans": {
        "planA": {"usd_per_month": 10, "included_aic_per_month": 1000},
        "planB": {
            "usd_per_month": None,
            "included_aic_per_month": None,
            "note": "no fixed allowance in this fixture",
        },
    },
    "models": {
        "fake-cheap": {
            "display": "Fake Cheap",
            "vendor": "fake-vendor",
            "tier": "cheap",
            "input_per_mtok": 1.0,
            "cached_input_per_mtok": 0.1,
            "output_per_mtok": 2.0,
        },
        "fake-strong-lc": {
            "display": "Fake Strong LC",
            "vendor": "fake-vendor",
            "tier": "strong",
            "input_per_mtok": 2.0,
            "cached_input_per_mtok": 0.2,
            "output_per_mtok": 4.0,
            "long_context": {
                "threshold_tokens": 100000,
                "input_per_mtok": 4.0,
                "cached_input_per_mtok": 0.4,
                "output_per_mtok": 8.0,
            },
        },
        "fake-promo": {
            "display": "Fake Promo",
            "vendor": "fake-vendor",
            "tier": "mid",
            "input_per_mtok": 1.0,
            "cached_input_per_mtok": 0.1,
            "cache_write_per_mtok": 5.0,
            "output_per_mtok": 2.0,
            "promo": {"until": "2030-01-01", "note": "fixture promo, far future"},
        },
    },
    "task_profiles": {
        "S": {
            "label": "Small fixture profile (below LC threshold)",
            "input_tokens": 10000,
            "output_tokens": 1000,
        },
        "T": {
            "label": "Exactly at LC threshold",
            "input_tokens": 100000,
            "output_tokens": 10000,
        },
        "T_PLUS": {
            "label": "Above LC threshold",
            "input_tokens": 200000,
            "output_tokens": 10000,
        },
    },
}


class EstCostMathTests(unittest.TestCase):
    """fake-cheap: input=1.0, cached=0.1, output=2.0 per MTok, no long_context/promo."""

    def test_cache_hit_0_8(self):
        # effective_input_mult = (1 - 0.8) * 1.0 + 0.8 * 0.1 = 0.28
        # usd = 10000 * 0.28 / 1e6 + 1000 / 1e6 * 2.0 = 0.0028 + 0.002 = 0.0048
        result = cp.est_cost(
            FIXTURE, "S", "fake-cheap", cache_hit=0.8, today=date(2020, 1, 1)
        )
        self.assertAlmostEqual(result["usd"], 0.0048)
        # aic = usd / billing_unit.usd_per_credit (fixture's 0.5, not the real 0.01)
        self.assertAlmostEqual(result["aic"], 0.0048 / 0.5)
        self.assertAlmostEqual(result["aic"], 0.0096)
        self.assertEqual(result["rates_used"], "base")
        self.assertEqual(result["warnings"], [])

    def test_cache_hit_0(self):
        # usd = 10000 * 1.0 / 1e6 + 1000 / 1e6 * 2.0 = 0.01 + 0.002 = 0.012
        result = cp.est_cost(
            FIXTURE, "S", "fake-cheap", cache_hit=0, today=date(2020, 1, 1)
        )
        self.assertAlmostEqual(result["usd"], 0.012)
        self.assertAlmostEqual(result["aic"], 0.024)
        self.assertEqual(result["rates_used"], "base")


class LongContextBoundaryTests(unittest.TestCase):
    """fake-strong-lc: base 2.0/0.2/4.0, long_context (threshold 100000) 4.0/0.4/8.0."""

    def test_at_threshold_uses_base_rates(self):
        # input_tokens (100000) is NOT > threshold_tokens (100000) -> base rates.
        # usd = 100000 * (0.2*2.0 + 0.8*0.2) / 1e6 + 10000/1e6*4.0
        #     = 100000 * 0.56 / 1e6 + 0.04 = 0.056 + 0.04 = 0.096
        result = cp.est_cost(
            FIXTURE, "T", "fake-strong-lc", cache_hit=0.8, today=date(2020, 1, 1)
        )
        self.assertAlmostEqual(result["usd"], 0.096)
        self.assertEqual(result["rates_used"], "base")

    def test_above_threshold_uses_long_context_rates_for_whole_estimate(self):
        # input_tokens (200000) > threshold_tokens (100000) -> long_context rates
        # apply to the WHOLE estimate (both input and output legs).
        # usd = 200000 * (0.2*4.0 + 0.8*0.4) / 1e6 + 10000/1e6*8.0
        #     = 200000 * 1.12 / 1e6 + 0.08 = 0.224 + 0.08 = 0.304
        result = cp.est_cost(
            FIXTURE, "T_PLUS", "fake-strong-lc", cache_hit=0.8, today=date(2020, 1, 1)
        )
        self.assertAlmostEqual(result["usd"], 0.304)
        self.assertEqual(result["rates_used"], "long_context")


class CacheWriteExclusionTests(unittest.TestCase):
    """fake-promo carries cache_write_per_mtok=5.0; it must never affect the estimate."""

    def test_cache_write_present_has_zero_effect(self):
        baseline = cp.est_cost(
            FIXTURE, "S", "fake-promo", cache_hit=0.8, today=date(2020, 1, 1)
        )
        # Same input/cached/output rates as fake-cheap's "S" case -> same exact usd.
        self.assertAlmostEqual(baseline["usd"], 0.0048)

        # Wildly different cache_write_per_mtok -> identical usd.
        mutated = copy.deepcopy(FIXTURE)
        mutated["models"]["fake-promo"]["cache_write_per_mtok"] = 9999.0
        result_mutated = cp.est_cost(
            mutated, "S", "fake-promo", cache_hit=0.8, today=date(2020, 1, 1)
        )
        self.assertEqual(baseline["usd"], result_mutated["usd"])

        # Removing the key entirely -> still identical usd.
        stripped = copy.deepcopy(FIXTURE)
        del stripped["models"]["fake-promo"]["cache_write_per_mtok"]
        result_stripped = cp.est_cost(
            stripped, "S", "fake-promo", cache_hit=0.8, today=date(2020, 1, 1)
        )
        self.assertEqual(baseline["usd"], result_stripped["usd"])


class PromoWarningTests(unittest.TestCase):
    """fake-promo: promo.until = 2030-01-01. Boundary via `today` only, never the real clock."""

    def test_today_before_until_no_warning(self):
        result = cp.est_cost(
            FIXTURE, "S", "fake-promo", cache_hit=0.8, today=date(2029, 12, 31)
        )
        self.assertEqual(result["warnings"], [])

    def test_today_equals_until_no_warning(self):
        result = cp.est_cost(
            FIXTURE, "S", "fake-promo", cache_hit=0.8, today=date(2030, 1, 1)
        )
        self.assertEqual(result["warnings"], [])

    def test_today_after_until_appends_warning(self):
        result = cp.est_cost(
            FIXTURE, "S", "fake-promo", cache_hit=0.8, today=date(2030, 1, 2)
        )
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("2030-01-01", result["warnings"][0])
        self.assertIn("promo pricing ended", result["warnings"][0])

    def test_no_promo_model_never_warns(self):
        result = cp.est_cost(
            FIXTURE, "S", "fake-cheap", cache_hit=0.8, today=date(2099, 1, 1)
        )
        self.assertEqual(result["warnings"], [])


class PlanRunwayTests(unittest.TestCase):
    def test_tasks_per_month_floor_and_pct_of_allowance(self):
        # est_aic_per_task for "S" on fake-cheap at cache_hit=0.8 is 0.0096 (see
        # EstCostMathTests). planA.included_aic_per_month = 1000.
        # tasks_per_month = floor(1000 / 0.0096) = floor(104166.666...) = 104166
        # pct_of_allowance = 0.0096 / 1000 * 100 = 0.00096
        result = cp.plan_runway(
            FIXTURE, "planA", "S", "fake-cheap", cache_hit=0.8, today=date(2020, 1, 1)
        )
        self.assertAlmostEqual(result["est_aic_per_task"], 0.0096)
        self.assertEqual(result["tasks_per_month"], 104166)
        self.assertAlmostEqual(result["pct_of_allowance"], 0.00096)

    def test_null_allowance_plan_raises_keyerror_naming_plan(self):
        with self.assertRaises(KeyError) as cm:
            cp.plan_runway(
                FIXTURE, "planB", "S", "fake-cheap", cache_hit=0.8, today=date(2020, 1, 1)
            )
        self.assertIn("planB", str(cm.exception))

    def test_unknown_plan_raises_keyerror_listing_choices(self):
        with self.assertRaises(KeyError) as cm:
            cp.plan_runway(
                FIXTURE,
                "not-a-real-plan",
                "S",
                "fake-cheap",
                cache_hit=0.8,
                today=date(2020, 1, 1),
            )
        msg = str(cm.exception)
        self.assertIn("valid choices", msg)
        for plan_id in FIXTURE["plans"]:
            self.assertIn(plan_id, msg)


class PlanRunwayPoolTests(unittest.TestCase):
    """Pooled-AIC runway (PLAN.md D8): plan_runway's additive `pool_aic` keyword.

    Expectations are derived from cp.est_cost on the same fixture/profile/model
    rather than hand-copied rates, so these tests still hold if the fixture's
    numbers ever change. Uses the file's own FIXTURE (planA fixed 1000 / planB
    null allowance, fake-cheap model, S profile) -- no new fixture data.
    """

    def _est_aic(self):
        return cp.est_cost(
            FIXTURE, "S", "fake-cheap", cache_hit=0.8, today=date(2020, 1, 1)
        )["aic"]

    def test_null_allowance_plan_with_pool_uses_pool(self):
        est_aic = self._est_aic()
        result = cp.plan_runway(
            FIXTURE, "planB", "S", "fake-cheap", cache_hit=0.8,
            today=date(2020, 1, 1), pool_aic=500,
        )
        self.assertEqual(result["allowance_source"], "pool")
        self.assertEqual(result["allowance_aic"], 500)
        self.assertEqual(result["tasks_per_month"], math.floor(500 / est_aic))
        self.assertAlmostEqual(result["pct_of_allowance"], est_aic / 500 * 100)

    def test_null_allowance_plan_without_pool_still_raises_keyerror(self):
        with self.assertRaises(KeyError) as cm:
            cp.plan_runway(
                FIXTURE, "planB", "S", "fake-cheap", cache_hit=0.8,
                today=date(2020, 1, 1),
            )
        msg = str(cm.exception)
        self.assertIn("planB", msg)
        self.assertIn("pool", msg.lower())

    def test_fixed_plan_with_pool_overrides_fixed_allowance(self):
        result = cp.plan_runway(
            FIXTURE, "planA", "S", "fake-cheap", cache_hit=0.8,
            today=date(2020, 1, 1), pool_aic=2000,
        )
        self.assertEqual(result["allowance_source"], "pool")
        self.assertEqual(result["allowance_aic"], 2000)

    def test_fixed_plan_without_pool_uses_plan_allowance_and_keeps_original_keys(self):
        result = cp.plan_runway(
            FIXTURE, "planA", "S", "fake-cheap", cache_hit=0.8,
            today=date(2020, 1, 1),
        )
        self.assertEqual(result["allowance_source"], "plan")
        self.assertEqual(result["allowance_aic"], 1000)
        for key in ("est_aic_per_task", "tasks_per_month", "pct_of_allowance"):
            self.assertIn(key, result)

    def test_pool_must_be_a_positive_number(self):
        for bad_pool in (0, -5):
            with self.assertRaises(ValueError):
                cp.plan_runway(
                    FIXTURE, "planA", "S", "fake-cheap", cache_hit=0.8,
                    today=date(2020, 1, 1), pool_aic=bad_pool,
                )

    def test_unknown_plan_with_pool_still_raises_keyerror(self):
        # A pool never legitimizes a bad plan id.
        with self.assertRaises(KeyError):
            cp.plan_runway(
                FIXTURE, "not-a-real-plan", "S", "fake-cheap", cache_hit=0.8,
                today=date(2020, 1, 1), pool_aic=500,
            )

    def test_cli_pool_json_reports_allowance_source_and_value(self):
        with mock.patch.object(cp, "load_pricing", return_value=FIXTURE):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cp.main(
                    ["runway", "planB", "S", "fake-cheap", "--pool-aic", "500", "--json"]
                )
            out = json.loads(buf.getvalue())
            self.assertEqual(out["allowance_source"], "pool")
            self.assertEqual(out["allowance_aic"], 500)

    def test_cli_no_pool_on_null_allowance_plan_exits_2_mentioning_pool(self):
        with mock.patch.object(cp, "load_pricing", return_value=FIXTURE):
            err = io.StringIO()
            with self.assertRaises(SystemExit) as cm:
                with contextlib.redirect_stderr(err):
                    cp.main(["runway", "planB", "S", "fake-cheap", "--json"])
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("pool", err.getvalue().lower())


class UnknownKeyTests(unittest.TestCase):
    def test_unknown_model_id_raises_keyerror_listing_choices(self):
        with self.assertRaises(KeyError) as cm:
            cp.est_cost(FIXTURE, "S", "not-a-real-model", today=date(2020, 1, 1))
        msg = str(cm.exception)
        self.assertIn("valid choices", msg)
        for model_id in FIXTURE["models"]:
            self.assertIn(model_id, msg)

    def test_unknown_profile_raises_keyerror_listing_choices(self):
        with self.assertRaises(KeyError) as cm:
            cp.est_cost(FIXTURE, "not-a-real-profile", "fake-cheap", today=date(2020, 1, 1))
        msg = str(cm.exception)
        self.assertIn("valid choices", msg)
        for profile_id in FIXTURE["task_profiles"]:
            self.assertIn(profile_id, msg)


class ModelsTableTests(unittest.TestCase):
    def test_preserves_file_order(self):
        rows = cp.models_table(FIXTURE, today=date(2020, 1, 1))
        self.assertEqual([r["id"] for r in rows], list(FIXTURE["models"]))

    def test_no_est_columns_without_profile(self):
        rows = cp.models_table(FIXTURE, today=date(2020, 1, 1))
        for row in rows:
            self.assertNotIn("est_usd", row)
            self.assertNotIn("est_aic", row)

    def test_est_columns_present_and_correct_with_profile(self):
        rows = cp.models_table(
            FIXTURE, profile="S", cache_hit=0.8, today=date(2020, 1, 1)
        )
        row = next(r for r in rows if r["id"] == "fake-cheap")
        self.assertIn("est_usd", row)
        self.assertIn("est_aic", row)
        self.assertAlmostEqual(row["est_usd"], 0.0048)
        self.assertAlmostEqual(row["est_aic"], 0.0096)


class KnobsCmdTests(unittest.TestCase):
    """cp.cmd_knobs via cp.main(["knobs", ...]) -- synthetic fixtures plus one live smoke."""

    def test_knobs_prints_efforts_and_notes(self):
        fixture = copy.deepcopy(FIXTURE)
        fixture["knobs"] = {
            "reasoning_efforts": ["Alpha", "Beta"],
            "reasoning_efforts_note": "fake note",
        }
        with mock.patch.object(cp, "load_pricing", return_value=fixture):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cp.main(["knobs"])
            out = buf.getvalue()
            self.assertIn("Alpha | Beta", out)
            self.assertIn("fake note", out)

    def test_knobs_absent_is_honest_and_exit_0(self):
        fixture = copy.deepcopy(FIXTURE)
        self.assertNotIn("knobs", fixture)
        with mock.patch.object(cp, "load_pricing", return_value=fixture):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cp.main(["knobs"])
            out = buf.getvalue()
            self.assertIn("no knobs recorded", out)

    def test_knobs_json_round_trips(self):
        fixture = copy.deepcopy(FIXTURE)
        fixture["knobs"] = {
            "reasoning_efforts": ["Alpha", "Beta"],
            "reasoning_efforts_note": "fake note",
        }
        with mock.patch.object(cp, "load_pricing", return_value=fixture):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cp.main(["knobs", "--json"])
            out = json.loads(buf.getvalue())
            self.assertEqual(out, fixture["knobs"])

    def test_knobs_real_file_smoke(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cp.main(["knobs"])
        out = buf.getvalue()
        self.assertIn("Extra High", out)
        self.assertIn("--effort=LEVEL", out)
        self.assertIn("does NOT yet forward", out)


class LiveDataStructureTests(unittest.TestCase):
    """Structural validation of the REAL data/pricing.copilot.json.

    No price/credit/allowance literals are asserted here -- only shape, types,
    positivity, and vocabulary membership.
    """

    def test_required_top_level_keys_present(self):
        pricing = cp.load_pricing()
        for key in ("cached_date", "billing_unit", "plans", "models", "task_profiles"):
            self.assertIn(key, pricing)

    def test_every_model_has_required_positive_fields(self):
        pricing = cp.load_pricing()
        valid_tiers = {"frontier", "strong", "mid", "cheap"}
        for model_id, info in pricing["models"].items():
            self.assertIn("display", info, model_id)
            self.assertIn("vendor", info, model_id)
            self.assertIn(info.get("tier"), valid_tiers, model_id)
            self.assertGreater(info["input_per_mtok"], 0, model_id)
            self.assertGreater(info["cached_input_per_mtok"], 0, model_id)
            self.assertGreater(info["output_per_mtok"], 0, model_id)
            if "long_context" in info:
                self.assertGreater(info["long_context"]["threshold_tokens"], 0, model_id)

    def test_task_profiles_are_exactly_xs_s_m_l_xl(self):
        pricing = cp.load_pricing()
        self.assertEqual(set(pricing["task_profiles"]), {"XS", "S", "M", "L", "XL"})

    def test_official_gpt56_rates_are_recorded_for_existing_copilot_rows(self):
        pricing = cp.load_pricing()
        expected = {
            "gpt-5.6-sol": ((4.0, 0.4, 5.0, 20.0), (8.0, 0.8, 10.0, 30.0), 272000),
            "gpt-5.6-terra": ((2.0, 0.2, 2.5, 12.0), (4.0, 0.4, 5.0, 18.0), 272000),
            "gpt-5.6-luna": ((0.2, 0.02, 0.25, 1.2), (0.4, 0.04, 0.5, 1.8), 200000),
        }
        self.assertNotIn("gpt-5.6-terra", pricing["models"])
        for model_id, (base_expected, long_expected, threshold) in expected.items():
            model = pricing["models"].get(model_id) or pricing["retired_models"][model_id]
            base = tuple(model[k] for k in (
                "input_per_mtok", "cached_input_per_mtok",
                "cache_write_per_mtok", "output_per_mtok",
            ))
            long_context = model["long_context"]
            long_rates = tuple(long_context[k] for k in (
                "input_per_mtok", "cached_input_per_mtok",
                "cache_write_per_mtok", "output_per_mtok",
            ))
            self.assertEqual(base, base_expected, model_id)
            self.assertEqual(long_rates, long_expected, model_id)
            self.assertEqual(long_context["threshold_tokens"], threshold, model_id)

        self.assertIn("GitHub's models-and-pricing page", pricing["pricing_refresh_note"])

    def test_current_account_confirmed_models_lead_each_tier(self):
        pricing = cp.load_pricing()
        expected_defaults = {
            "frontier": "gpt-6-astra",
            "strong": "gpt-6-sol",
            "mid": "gemini-3.8-flash",
            "cheap": "gpt-6-luna",
        }
        for tier, expected_id in expected_defaults.items():
            actual_id = next(
                model_id for model_id, info in pricing["models"].items()
                if info["tier"] == tier
            )
            self.assertEqual(actual_id, expected_id, tier)

    def test_current_refresh_rows_have_official_rates_and_confirmed_slugs(self):
        pricing = cp.load_pricing()
        expected = {
            "gpt-6-astra": (10.0, 1.0, 12.5, 50.0),
            "gpt-6-sol": (2.0, 0.2, 2.5, 10.0),
            "gpt-6-luna": (0.1, 0.01, 0.125, 0.5),
            "claude-fable-5.1": (10.0, 0.25, 12.5, 50.0),
            "claude-opus-5.5": (4.0, 0.2, 5.0, 20.0),
            "gemini-3.8-flash": (0.75, 0.075, None, 3.75),
            "mai-code-1.1-flash": (0.2, 0.02, None, 1.2),
            "grok-4.7": (2.0, 0.5, None, 6.0),
            "kimi-k3": (3.0, 0.3, None, 15.0),
        }
        for model_id, (input_rate, cached_rate, cache_write, output_rate) in expected.items():
            with self.subTest(model=model_id):
                model = pricing["models"][model_id]
                self.assertEqual(model["input_per_mtok"], input_rate)
                self.assertEqual(model["cached_input_per_mtok"], cached_rate)
                self.assertEqual(model.get("cache_write_per_mtok"), cache_write)
                self.assertEqual(model["output_per_mtok"], output_rate)
                self.assertIn("zero-prompt CLI check confirmed this slug", model["notes"])

        self.assertIn("Anthropic retention", pricing["models"]["claude-fable-5.1"]["notes"])
        self.assertEqual(pricing["models"]["gemini-3.8-flash"]["promo"]["until"], "2026-12-31")

    def test_2026_11_refresh_rows_carry_github_rates_and_say_they_are_unchecked(self):
        pricing = cp.load_pricing()
        expected = {
            "claude-fable-5.2": (8.0, 0.2, 10.0, 40.0),
            "gpt-6.1-terra": (1.0, 0.05, 1.25, 5.0),
            "claude-haiku-5.5": (0.1, 0.01, 0.125, 0.5),
            "gemini-4-hydrogen": (1.5, 0.075, None, 7.5),
            "gemini-4-argon": (4.0, 0.2, None, 20.0),
            "gemini-4-carbon": (4.0, 0.2, None, 20.0),
            "grok-4.5": (2.0, 0.5, None, 6.0),
        }
        defaults = {}
        for model_id, info in pricing["models"].items():
            defaults.setdefault(info["tier"], model_id)
        for model_id, (input_rate, cached_rate, cache_write, output_rate) in expected.items():
            with self.subTest(model=model_id):
                model = pricing["models"][model_id]
                self.assertEqual(model["input_per_mtok"], input_rate)
                self.assertEqual(model["cached_input_per_mtok"], cached_rate)
                self.assertEqual(model.get("cache_write_per_mtok"), cache_write)
                self.assertEqual(model["output_per_mtok"], output_rate)
                # no CLI was run for these rows: the note must say so and must not borrow
                # the 2026-09 rows' confirmation wording
                self.assertIn("no /model picker or zero-prompt CLI check", model["notes"])
                self.assertNotIn("confirmed this slug", model["notes"])
                self.assertNotEqual(defaults[model["tier"]], model_id)

        long_blocks = {
            "gpt-6.1-terra": (272000, 2.0, 0.1, 2.5, 7.5),
            "claude-haiku-5.5": (100000, 0.5, 0.05, 0.625, 2.5),
            "grok-4.5": (200000, 4.0, 1.0, None, 12.0),
        }
        for model_id, (threshold, input_rate, cached_rate, cache_write, output_rate) in (
            long_blocks.items()
        ):
            with self.subTest(long_context=model_id):
                block = pricing["models"][model_id]["long_context"]
                self.assertEqual(block["threshold_tokens"], threshold)
                self.assertEqual(block["input_per_mtok"], input_rate)
                self.assertEqual(block["cached_input_per_mtok"], cached_rate)
                self.assertEqual(block.get("cache_write_per_mtok"), cache_write)
                self.assertEqual(block["output_per_mtok"], output_rate)

        # Their 2026-11 promotions ended; the current catalog contains standard rates.
        for model_id in ("gemini-4-argon", "gemini-4-carbon"):
            self.assertNotIn("promo", pricing["models"][model_id])
            self.assertIn("prior $2/$0.10/$10 promotional rates", pricing["models"][model_id]["notes"])
        self.assertIn("Anthropic retention", pricing["models"]["claude-fable-5.2"]["notes"])
        self.assertEqual(pricing["models"]["claude-sonnet-5.5"]["cached_input_per_mtok"], 0.1)
        self.assertEqual(pricing["plans"]["max"],
                         {"usd_per_month": 100, "included_aic_per_month": 20000})

    def test_2026_12_cli_additions_have_published_rates_and_no_account_claim(self):
        pricing = cp.load_pricing()
        expected = {
            "gpt-6.2-astra": ("frontier", (8.0, 0.4, 10.0, 40.0), (272000, 16.0, 0.8, 20.0, 60.0)),
            "gpt-6.3-astra": ("frontier", (8.0, 0.4, 10.0, 40.0), (272000, 16.0, 0.8, 20.0, 60.0)),
            "gpt-6.2-sol": ("strong", (2.0, 0.1, 2.5, 10.0), (272000, 4.0, 0.2, 5.0, 15.0)),
            "gemini-4-neon": ("mid", (3.0, 0.15, None, 15.0), None),
            "mai-code-2": ("strong", (0.5, 0.025, None, 2.5), None),
            "mai-code-2-flash": ("cheap", (0.05, 0.005, None, 0.25), None),
        }
        defaults = {}
        for model_id, model in pricing["models"].items():
            defaults.setdefault(model["tier"], model_id)
        for model_id, (tier, rates, long_rates) in expected.items():
            with self.subTest(model=model_id):
                model = pricing["models"][model_id]
                self.assertEqual(model["tier"], tier)
                self.assertEqual(tuple(model.get(key) for key in (
                    "input_per_mtok", "cached_input_per_mtok", "cache_write_per_mtok", "output_per_mtok"
                )), rates)
                self.assertIn("no /model picker or zero-prompt CLI check", model["notes"])
                self.assertNotEqual(defaults[tier], model_id)
                if long_rates:
                    block = model["long_context"]
                    self.assertEqual(tuple(block.get(key) for key in (
                        "threshold_tokens", "input_per_mtok", "cached_input_per_mtok",
                        "cache_write_per_mtok", "output_per_mtok"
                    )), long_rates)
                else:
                    self.assertNotIn("long_context", model)

        for model_id, post_rates in (
            ("mai-code-2", "$1.00/$0.05/$5.00"),
            ("mai-code-2-flash", "$0.10/$0.01/$0.50"),
        ):
            promo = pricing["models"][model_id]["promo"]
            self.assertEqual(promo["until"], "2027-05-16")
            self.assertIn(post_rates, promo["note"])
        self.assertNotIn("gpt-5.4-nano", pricing["models"])

    def test_2026_12_fast_opus_retirement_preserves_historical_rates(self):
        pricing = cp.load_pricing()
        self.assertNotIn("claude-opus-4.8-fast", pricing["models"])
        model = pricing["retired_models"]["claude-opus-4.8-fast"]
        self.assertEqual(model["retired_on"], "2026-11-30")
        self.assertEqual(model["replacement"], "claude-opus-5.5")
        self.assertEqual(tuple(model[key] for key in (
            "input_per_mtok", "cached_input_per_mtok", "cache_write_per_mtok", "output_per_mtok"
        )), (10.0, 1.0, 12.5, 50.0))

    def test_active_notes_do_not_claim_superseded_default_or_cheapest_titles(self):
        pricing = cp.load_pricing()
        for model_id, model in pricing["models"].items():
            notes = model["notes"].lower()
            with self.subTest(model=model_id):
                self.assertNotIn("strongest non-fable", notes)
                self.assertNotIn("default strong-tier pick", notes)
                self.assertNotIn("cheapest input rate on the roster", notes)
        self.assertIn("gpt-6", pricing["billing_unit"]["note"].lower())

    def test_already_retired_rows_are_not_selectable(self):
        pricing = cp.load_pricing()
        for model_id in (
            "claude-opus-4.5", "claude-opus-4.6", "claude-sonnet-4.5",
            "claude-sonnet-4.6", "gemini-3.1-pro", "mai-code-1-flash",
            "claude-opus-4.7", "gemini-3.5-flash", "gemini-3.6-flash", "kimi-k2.7-code",
            "gemini-3.7-flash", "gpt-5-mini", "gpt-5.4", "gpt-5.4-mini", "gpt-5.5",
            "claude-opus-5", "gpt-5.6-terra", "claude-opus-4.8",
        ):
            self.assertNotIn(model_id, pricing["models"], model_id)
            self.assertIn(model_id, pricing["retired_models"], model_id)

    def test_2026_11_retirements_carry_githubs_dates_and_keep_their_rates(self):
        retired = cp.load_pricing()["retired_models"]
        expected = {
            "claude-opus-4.7": ("2026-10-02", "claude-opus-5.5", 5.0, 25.0),
            "gemini-3.5-flash": ("2026-10-02", "gemini-3.8-flash", 1.5, 9.0),
            "gemini-3.6-flash": ("2026-10-02", "gemini-3.8-flash", 0.75, 3.75),
            "kimi-k2.7-code": ("2026-10-02", "kimi-k3", 0.95, 4.0),
            "gemini-3.7-flash": ("2026-10-19", "gemini-3.8-flash", 0.75, 3.75),
            "gpt-5-mini": ("2026-10-19", "gpt-6-luna", 0.25, 2.0),
            "gpt-5.4": ("2026-10-19", "gpt-6.1-sol", 2.5, 15.0),
            "gpt-5.4-mini": ("2026-10-19", "gpt-6-luna", 0.75, 4.5),
            "gpt-5.5": ("2026-10-19", "gpt-6.1-sol", 5.0, 30.0),
            "claude-opus-5": ("2026-11-16", "claude-opus-5.5", 5.0, 25.0),
            "gpt-5.6-terra": ("2026-11-16", "gpt-6.1-terra", 2.0, 12.0),
            "claude-opus-4.8": ("2026-11-16", "claude-opus-5.5", 5.0, 25.0),
        }
        active = cp.load_pricing()["models"]
        for model_id, (retired_on, replacement, input_rate, output_rate) in expected.items():
            with self.subTest(model=model_id):
                model = retired[model_id]
                self.assertEqual(model["retired_on"], retired_on)
                self.assertEqual(model["replacement"], replacement)
                self.assertIn(replacement, active)
                self.assertEqual(model["input_per_mtok"], input_rate)
                self.assertEqual(model["output_per_mtok"], output_rate)
                self.assertNotIn("promo", model)
        self.assertIn("annual plans", retired["claude-opus-4.8"]["notes"])

    def test_retired_partition_preserves_rates_but_is_not_routable(self):
        pricing = cp.load_pricing()
        retired = pricing["retired_models"]
        self.assertEqual(set(retired) & set(pricing["models"]), set())
        model = retired["claude-sonnet-4.6"]
        self.assertEqual(model["retired_on"], "2026-09-01")
        self.assertEqual(model["replacement"], "claude-sonnet-5")
        self.assertEqual(model["input_per_mtok"], 3.0)
        with self.assertRaises(ValueError):
            prefs.parse_pin_flag("mid=claude-sonnet-4.6", pricing)
        with self.assertRaises(ValueError):
            prefs.effective_prefs(
                pricing, no_prefs=True, exclude_flags=("claude-sonnet-4.6",)
            )

    def test_kimi_k27_left_the_roster_on_its_scheduled_retirement(self):
        pricing = cp.load_pricing()
        self.assertNotIn("kimi-k2.7-code", pricing["models"])
        model = pricing["retired_models"]["kimi-k2.7-code"]
        self.assertEqual(model["tier"], "mid")
        self.assertEqual(model["retired_on"], "2026-10-02")
        self.assertIn("Retired from Copilot 2026-10-02", model["notes"])

    def test_current_github_rates_cover_grok_and_the_retired_gemini_row(self):
        pricing = cp.load_pricing()
        models = pricing["models"]
        grok = models["grok-4.6"]
        self.assertEqual(
            (grok["input_per_mtok"], grok["cached_input_per_mtok"], grok["output_per_mtok"]),
            (2.0, 0.5, 6.0),
        )
        self.assertEqual(
            (
                grok["long_context"]["input_per_mtok"],
                grok["long_context"]["cached_input_per_mtok"],
                grok["long_context"]["output_per_mtok"],
            ),
            (4.0, 1.0, 12.0),
        )
        gemini = pricing["retired_models"]["gemini-3.6-flash"]
        self.assertEqual(
            (gemini["input_per_mtok"], gemini["cached_input_per_mtok"], gemini["output_per_mtok"]),
            (0.75, 0.075, 3.75),
        )
        self.assertEqual(gemini["retired_on"], "2026-10-02")


class CliSmokeTests(unittest.TestCase):
    def test_models_json_against_real_pricing_parses(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cp.main(["models", "--json"])
        rows = json.loads(buf.getvalue())
        self.assertIsInstance(rows, list)
        real_pricing = cp.load_pricing()
        self.assertEqual([r["id"] for r in rows], list(real_pricing["models"]))


class PrefsCmdTests(unittest.TestCase):
    """cp.cmd_prefs via cp.main(["prefs", ...]) -- FIXTURE has NO frontier-tier model, the
    honesty case for an unresolvable tier. Every invocation passes --prefs <temp path> or
    --no-prefs -- never the real default prefs/copilot.json path.
    """

    def test_no_file_reports_absence_and_file_order_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "copilot.json"
            with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    cp.main(["prefs", "--prefs", str(prefs_path)])
                out = buf.getvalue()

            self.assertIn("source: (no prefs file)", out)
            self.assertIn("pins: (none)", out)
            self.assertIn("cheap", out)
            self.assertIn("fake-cheap", out)
            self.assertIn("fake-promo", out)
            self.assertIn("fake-strong-lc", out)
            self.assertIn("(none — no non-excluded model carries this tier)", out)

    def test_file_pin_marked_pinned_with_cross_tier_annotation_and_stale_tier_unresolvable(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "copilot.json"
            prefs_path.write_text(json.dumps({
                "schema_version": 1,
                "pins": {"mid": "fake-cheap"},
                "excludes": ["fake-strong-lc"],
            }))
            with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    cp.main(["prefs", "--prefs", str(prefs_path)])
                out = buf.getvalue()

            mid_line = next(line for line in out.splitlines() if line.strip().startswith("mid"))
            self.assertIn("fake-cheap", mid_line)
            self.assertIn("(pinned)", mid_line)
            self.assertIn("model's own tier: cheap", mid_line)

            strong_line = next(
                line for line in out.splitlines() if line.strip().startswith("strong")
            )
            self.assertIn("(none — no non-excluded model carries this tier)", strong_line)

    def test_flag_pin_over_file_conflicts_with_file_exclude_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "copilot.json"
            prefs_path.write_text(json.dumps({
                "pins": {"mid": "fake-cheap"},
                "excludes": ["fake-strong-lc"],
            }))
            with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
                err = io.StringIO()
                with self.assertRaises(SystemExit) as cm:
                    with contextlib.redirect_stderr(err):
                        cp.main([
                            "prefs", "--prefs", str(prefs_path),
                            "--pin", "mid=fake-strong-lc",
                        ])
                self.assertEqual(cm.exception.code, 2)
                self.assertIn("conflicts with exclude", err.getvalue())

    def test_flag_pin_replaces_only_its_tier_other_file_pin_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "copilot.json"
            prefs_path.write_text(json.dumps({
                "pins": {"mid": "fake-promo", "cheap": "fake-cheap"},
            }))
            with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    cp.main([
                        "prefs", "--prefs", str(prefs_path), "--pin", "mid=fake-cheap", "--json",
                    ])
                out = json.loads(buf.getvalue())

            self.assertEqual(out["pins"]["mid"], "fake-cheap")
            self.assertEqual(out["pins"]["cheap"], "fake-cheap")

    def test_malformed_file_notes_malformed_and_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "copilot.json"
            prefs_path.write_text("{not valid json")
            with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    cp.main(["prefs", "--prefs", str(prefs_path)])
                out = buf.getvalue()

            self.assertIn("malformed", out)
            self.assertIn("pins: (none)", out)
            self.assertIn("fake-cheap", out)

    def test_no_prefs_with_populated_file_ignores_it_and_uses_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "copilot.json"
            prefs_path.write_text(json.dumps({"pins": {"mid": "fake-cheap"}}))
            with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    cp.main(["prefs", "--prefs", str(prefs_path), "--no-prefs"])
                out = buf.getvalue()

            self.assertIn("source: (prefs file ignored: --no-prefs)", out)
            self.assertIn("pins: (none)", out)
            self.assertIn("fake-promo", out)

    def test_json_has_exactly_six_keys_and_null_frontier(self):
        with mock.patch.object(cp, "load_pricing", return_value=copy.deepcopy(FIXTURE)):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cp.main(["prefs", "--no-prefs", "--json"])
            out = json.loads(buf.getvalue())

        self.assertEqual(
            set(out), {"source", "pins", "excludes", "resolved", "resolved_via", "notes"}
        )
        self.assertIsNone(out["resolved"]["frontier"])


if __name__ == "__main__":
    unittest.main()
