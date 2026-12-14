"""Stdlib unittest regression suite for bin/memory_recall.py (PLAN.md D4/D5/D6 recall engine).

SAFETY CONTRACT (binds every test in this file): no test here ever reads or writes the real
gitignored ``memory/`` store at the plugin root, and no test here resolves the caller's real
home directory via the stdlib ``Path.home`` helper. Every ``mr.main([...])`` / ``mr.recall(...)``
call passes an EXPLICIT ``--memory-dir`` (or path) pointed at a fresh
``tempfile.TemporaryDirectory()`` fixture plus an EXPLICIT ``--now YYYY-MM-DD`` — never the real
defaults ``memory_recall.py`` falls back to at runtime, and never wall-clock "today". The recall
engine writes nothing anywhere (``--demo`` writes only inside its own temp dir). The ONLY
subprocess use anywhere in this file is one determinism smoke that invokes
``bin/memory_recall.py --demo`` via ``sys.executable`` (a sanctioned self-invocation, not a
third-party CLI); it reads no store and writes nothing outside the tool's own temp dir.

``bin/`` is not a package; both modules are loaded via importlib by absolute path computed from
this file's own location (``BIN_DIR``), mirroring ``tests/test_journal_collect.py``.
"""

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"
RECALL_PY = BIN_DIR / "memory_recall.py"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, BIN_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ms = _load("memory_store")
mr = _load("memory_recall")

NOW = "2026-01-15"


def _write_fact(memory_dir, slug, **overrides):
    """Write a fact file directly (bypassing the store CLI's add-time --now stamping and dedup
    gate) so recall tests can pin exact dates, tags, and bodies. Returns the written Path."""
    meta = {
        "schema": str(ms.SCHEMA_VERSION),
        "name": overrides.get("name", slug),
        "description": overrides.get("description", ""),
        "type": overrides.get("type", "reference"),
        "tags": overrides.get("tags", ""),
        "created": overrides.get("created", NOW),
        "last_verified": overrides.get("last_verified", NOW),
        "expires": overrides.get("expires", "never"),
        "confidence": overrides.get("confidence", "high"),
        "source": overrides.get("source", "test"),
        "project": overrides.get("project", ""),
        "providers": overrides.get("providers", ms.DEFAULT_PROVIDERS),
    }
    body = overrides.get("body", "")
    path = ms.fact_path(memory_dir, slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ms.render_fact(meta, body))
    return path


def _add_noise(memory_dir, count=5):
    """Write ``count`` unrelated facts (no query term anywhere) so a realistic corpus size
    keeps BM25 idf meaningful — in a tiny homogeneous store a term shared by every fact has
    near-zero idf and nothing clears the gate, which is correct BM25 behavior, not a bug."""
    for i in range(count):
        _write_fact(memory_dir, f"noise-{i}", name=f"Coffee note {i}", type="user",
                    tags="misc", body="An unrelated note about coffee mugs and standing desks.")


def _call_main(argv):
    """Run mr.main(argv) in-process with stdout captured -> (rc, stdout_text)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = mr.main(argv)
    return rc, buf.getvalue()


def _recall_argv(memory_dir, query, extra=()):
    return ["--memory-dir", str(memory_dir), "--now", NOW, "--query", query] + list(extra)


class ConstantsTests(unittest.TestCase):
    def test_pinned_constants_exact(self):
        self.assertEqual(mr.MAX_FACTS, 5)
        self.assertEqual(mr.BUDGET_CHARS, 4000)
        self.assertEqual(mr.GATE_MIN_SCORE, 1.0)
        self.assertEqual(mr.GATE_MIN_TERMS, 2)
        self.assertEqual(mr.K_SAT, 1.2)
        self.assertEqual(mr.STALE_MULT, 0.6)
        self.assertEqual(mr.CONF_MULT, {"high": 1.0, "medium": 0.9, "low": 0.7})
        self.assertEqual(mr.FIELD_WEIGHTS,
                         {"name": 3, "tags": 3, "description": 2, "body": 1})
        self.assertEqual(mr.GATE_EMPTY_LINE,
                         "no memory above the relevance gate for this query")
        self.assertIn("the", mr.STOPWORDS)
        self.assertIn("with", mr.STOPWORDS)


class GateTests(unittest.TestCase):
    def test_irrelevant_query_recalls_nothing(self):
        """A populated store queried about none of its facts -> the pinned gate-empty line,
        exit 0 (an empty recall is a SUCCESS, not an error — PLAN.md D6)."""
        with tempfile.TemporaryDirectory() as d:
            _write_fact(d, "editor-prefs", name="Editor preferences", type="user",
                        tags="editor, formatting", body="Two-space indentation on save.")
            _write_fact(d, "favorite-color", name="Favorite color", type="user",
                        tags="preference", body="The favorite color is teal.")
            rc, out = _call_main(_recall_argv(d, "kubernetes cluster autoscaling"))
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), mr.GATE_EMPTY_LINE)

    def test_gate_tag_exception_single_term(self):
        """A single-term query matching an EXACT tag token surfaces the fact even though it
        matched fewer than GATE_MIN_TERMS distinct terms (PLAN.md D6 tag exception). Rare-term
        idf (from the surrounding corpus) plus the tag+name+body weight clears GATE_MIN_SCORE."""
        with tempfile.TemporaryDirectory() as d:
            _write_fact(d, "k8s-cluster", name="Kubernetes cluster", type="reference",
                        tags="kubernetes, ops",
                        body="The kubernetes cluster runs the kubernetes workloads.")
            _add_noise(d)  # raise idf for the rare 'kubernetes' term
            rc, out = _call_main(_recall_argv(d, "kubernetes"))
        self.assertEqual(rc, 0)
        self.assertIn("[k8s-cluster]", out)
        self.assertIn("Recalled memory (1 facts", out)


class ExpiredStaleTests(unittest.TestCase):
    def test_expired_withheld_and_stale_marked(self):
        """Expired facts are absent from recall AND counted as withheld; a stale fact is
        present, carries the STALE marker, and scores BELOW an otherwise-identical fresh fact
        (PLAN.md D5/D7). Both non-expired facts share body/tags so only freshness differs."""
        with tempfile.TemporaryDirectory() as d:
            body = "Deploy the build to cloudflare workers."
            tags = "deploy, cloudflare"
            _write_fact(d, "fresh-fact", name="Fresh deploy note", type="reference",
                        tags=tags, created="2026-01-10", last_verified="2026-01-10", body=body)
            # project TTL is 90d; verified 2025-09-01 is >90d before 2026-01-15 -> stale.
            _write_fact(d, "stale-fact", name="Stale deploy note", type="project",
                        tags=tags, created="2025-09-01", last_verified="2025-09-01", body=body)
            _write_fact(d, "gone-fact", name="Expired deploy note", type="reference",
                        tags=tags, expires="2025-12-31", body=body)
            _add_noise(d)

            rc, out = _call_main(_recall_argv(d, "deploy the build to cloudflare workers"))
            rc_json, out_json = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers", ["--json"]))

        self.assertEqual(rc, 0)
        self.assertEqual(rc_json, 0)
        # Expired absent from the surfaced block, counted as withheld.
        self.assertNotIn("[gone-fact]", out)
        self.assertIn("1 expired fact(s) withheld", out)
        # Stale present and marked.
        self.assertIn("[stale-fact]", out)
        self.assertIn("STALE, verify before relying", out)
        # Stale scores below the otherwise-identical fresh fact.
        data = json.loads(out_json)
        self.assertEqual(data["withheld_expired"], 1)
        scores = {f["slug"]: f["score"] for f in data["facts"]}
        self.assertIn("fresh-fact", scores)
        self.assertIn("stale-fact", scores)
        self.assertLess(scores["stale-fact"], scores["fresh-fact"])
        self.assertEqual([f["slug"] for f in data["facts"]], ["fresh-fact", "stale-fact"])

    def test_include_expired_surfaces_and_counts_in_corpus(self):
        with tempfile.TemporaryDirectory() as d:
            _write_fact(d, "gone-fact", name="Expired deploy note", type="reference",
                        tags="deploy, cloudflare", expires="2025-12-31",
                        body="Deploy the build to cloudflare workers now.")
            _add_noise(d)
            rc, out = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers", ["--include-expired"]))
        self.assertEqual(rc, 0)
        self.assertIn("[gone-fact]", out)
        self.assertNotIn("expired fact(s) withheld", out)


class BudgetTests(unittest.TestCase):
    def test_budget_truncates_whole_facts(self):
        """A gate survivor that would overflow --budget-chars is dropped ENTIRELY (never a
        partial body) with a trailing +N more line; a smaller earlier fact still lands whole."""
        with tempfile.TemporaryDirectory() as d:
            big_body = "Deploy the build to cloudflare workers. " + ("x" * 600)
            _write_fact(d, "small-fact", name="Small deploy", type="reference",
                        tags="deploy, cloudflare", last_verified="2026-01-10",
                        body="Deploy the build to cloudflare workers.")
            _write_fact(d, "big-fact", name="Big deploy", type="reference",
                        tags="deploy, cloudflare", last_verified="2026-01-09", body=big_body)
            _add_noise(d)
            # Budget fits the small fact but not the big one.
            rc, out = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers",
                             ["--budget-chars", "200"]))
        self.assertEqual(rc, 0)
        self.assertIn("[small-fact]", out)
        self.assertNotIn("[big-fact]", out)
        # No partial body of the dropped fact leaked.
        self.assertNotIn("xxxxx", out)
        self.assertIn("(+1 more above the gate", out)

    def test_top_fact_exceeds_budget_emits_pointer(self):
        """The single edge case: when the TOP survivor's body alone exceeds the budget, its
        header lands with a pointer line instead of the body (never a partial body)."""
        with tempfile.TemporaryDirectory() as d:
            huge = "Deploy the build to cloudflare workers. " + ("y" * 5000)
            _write_fact(d, "huge-fact", name="Huge deploy", type="reference",
                        tags="deploy, cloudflare", body=huge)
            _add_noise(d)
            rc, out = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers",
                             ["--budget-chars", "150"]))
        self.assertEqual(rc, 0)
        self.assertIn("[huge-fact]", out)
        self.assertIn("body exceeds budget — read memory/facts/huge-fact.md", out)
        self.assertNotIn("yyyyy", out)

    def test_max_facts_cap_drops_with_more_line(self):
        with tempfile.TemporaryDirectory() as d:
            for i, lv in enumerate(["2026-01-10", "2026-01-09", "2026-01-08"]):
                _write_fact(d, f"deploy-{i}", name=f"Deploy note {i}", type="reference",
                            tags="deploy, cloudflare", last_verified=lv,
                            body="Deploy the build to cloudflare workers.")
            _add_noise(d)
            rc, out = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers", ["--max-facts", "1"]))
        self.assertEqual(rc, 0)
        self.assertIn("Recalled memory (1 facts", out)
        self.assertIn("(+2 more above the gate", out)


class OrderingTests(unittest.TestCase):
    def test_tiebreak_last_verified_then_slug(self):
        """Equal final scores -> fresher last_verified first; equal dates -> slug ascending.
        All three facts share body/tags/type/confidence so raw scores are identical."""
        with tempfile.TemporaryDirectory() as d:
            body = "Deploy the build to cloudflare workers."
            tags = "deploy, cloudflare"
            # zulu & alpha share the newest date -> slug ascending between them; older is last.
            _write_fact(d, "zulu", name="Z", type="reference", tags=tags,
                        created="2026-01-12", last_verified="2026-01-12", body=body)
            _write_fact(d, "alpha", name="A", type="reference", tags=tags,
                        created="2026-01-12", last_verified="2026-01-12", body=body)
            _write_fact(d, "middle", name="M", type="reference", tags=tags,
                        created="2026-01-05", last_verified="2026-01-05", body=body)
            _add_noise(d)
            rc, out = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers", ["--json"]))
        self.assertEqual(rc, 0)
        data = json.loads(out)
        order = [f["slug"] for f in data["facts"]]
        # Same score across all three; newest date pair ordered by slug, then the older one.
        self.assertEqual(order, ["alpha", "zulu", "middle"])
        self.assertAlmostEqual(data["facts"][0]["score"], data["facts"][2]["score"])


class JsonShapeTests(unittest.TestCase):
    def test_json_shape_and_rounding(self):
        with tempfile.TemporaryDirectory() as d:
            _write_fact(d, "deploy-target", name="Deploy target", type="reference",
                        tags="deploy, cloudflare",
                        body="Deploy the build to cloudflare workers.")
            _add_noise(d)
            rc, out = _call_main(
                _recall_argv(d, "deploy the build to cloudflare workers", ["--json"]))
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(set(data.keys()),
                         {"schema_version", "query", "facts", "dropped_for_budget",
                          "withheld_expired", "withheld_scope", "scope", "notes"})
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["query"], ["deploy", "build", "cloudflare", "workers"])
        fact = data["facts"][0]
        self.assertEqual(set(fact.keys()),
                         {"slug", "name", "type", "confidence", "state", "score", "chars",
                          "body", "provenance"})
        self.assertEqual(set(fact["provenance"]),
                         {"source", "project", "trust", "providers", "created",
                          "last_verified", "expires"})
        # score rounded to 4 decimals.
        self.assertEqual(fact["score"], round(fact["score"], 4))
        self.assertEqual(data["dropped_for_budget"], 0)
        self.assertEqual(data["withheld_expired"], 0)


class MissingStoreTests(unittest.TestCase):
    def test_missing_store_dir_friendly_line(self):
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "does-not-exist"
            rc, out = _call_main(_recall_argv(missing, "deploy build cloudflare"))
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "no memory store yet")

    def test_missing_store_json(self):
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "does-not-exist"
            rc, out = _call_main(_recall_argv(missing, "deploy build", ["--json"]))
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["facts"], [])
        self.assertEqual(data["withheld_expired"], 0)


class DemoDeterminismTests(unittest.TestCase):
    def test_demo_byte_stable_via_self_invocation(self):
        """The ONE sanctioned subprocess: invoke the tool itself twice via sys.executable and
        assert byte-identical output (PLAN.md determinism tripwire)."""
        run1 = subprocess.run([sys.executable, str(RECALL_PY), "--demo"],
                              capture_output=True, text=True)
        run2 = subprocess.run([sys.executable, str(RECALL_PY), "--demo"],
                              capture_output=True, text=True)
        self.assertEqual(run1.returncode, 0)
        self.assertEqual(run2.returncode, 0)
        self.assertEqual(run1.stdout, run2.stdout)
        # The demo visibly demonstrates all three safeguards.
        self.assertIn("[deploy-target]", run1.stdout)
        self.assertIn("STALE, verify before relying", run1.stdout)
        self.assertIn("expired fact(s) withheld", run1.stdout)
        self.assertIn("(+1 more above the gate", run1.stdout)


if __name__ == "__main__":
    unittest.main()


class ProvenanceAndScopeTests(unittest.TestCase):
    """Recall preserves where a fact came from, and refuses to recall out of scope (step 13).

    Recall used to hand back a body and a name. A consumer could not tell a rule the user
    stated from an observation imported out of a transcript — and imported text arriving in a
    session's context with no such marking is how somebody else's note becomes an instruction.
    """

    def _store(self, **fields):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        d = Path(td.name)
        meta = {
            "schema": "1", "name": "Deploy rule", "description": "how deploys go",
            "type": "project", "tags": "deploy cloudflare workers",
            "created": "2026-01-01", "last_verified": "2026-01-10",
            "expires": "never", "confidence": "high", "source": "team wiki",
        }
        meta.update(fields)
        text = ms.render_fact(meta, "Deploy the build to cloudflare workers with wrangler.")
        ms.write_fact_file(d, "deploy-rule", text)
        # A realistic corpus, for the same reason `_add_noise` exists: in a one-document store
        # every term has near-zero idf and nothing clears the gate.
        _add_noise(d)
        return d

    def _recall(self, d, **kwargs):
        return mr.recall(d, "deploy the build to cloudflare workers", "2026-01-15", **kwargs)

    def test_provenance_survives_recall(self):
        d = self._store(project="polytropos", trust="user-stated", providers="claude")
        fact = self._recall(d)["survivors"][0]
        self.assertEqual(fact["provenance"]["source"], "team wiki")
        self.assertEqual(fact["provenance"]["project"], "polytropos")
        self.assertEqual(fact["provenance"]["trust"], "user-stated")
        self.assertEqual(fact["provenance"]["providers"], "claude")
        self.assertEqual(fact["provenance"]["created"], "2026-01-01")
        self.assertEqual(fact["provenance"]["expires"], "never")

    def test_a_fact_scoped_to_another_project_is_withheld_not_ranked_lower(self):
        d = self._store(project="other-repo")
        result = self._recall(d, project="polytropos")
        self.assertEqual(result["survivors"], [])
        self.assertEqual(result["withheld_scope"], 1)

    def test_a_fact_restricted_to_one_provider_is_not_recalled_for_another(self):
        d = self._store(providers="claude")
        self.assertEqual(self._recall(d, provider="codex")["survivors"], [])
        self.assertEqual(len(self._recall(d, provider="claude")["survivors"]), 1)

    def test_an_unscoped_fact_stays_eligible_everywhere(self):
        # Backward compatibility: a store written before these fields existed must recall
        # exactly as it did.
        d = self._store()
        self.assertEqual(len(self._recall(d, project="anything", provider="codex")["survivors"]), 1)

    def test_an_imported_observation_is_marked_as_not_an_instruction(self):
        for level in ("imported", "model-derived", "unspecified"):
            with self.subTest(trust=level):
                d = self._store(trust=level)
                header = self._recall(d)["survivors"][0]["header_line"]
                self.assertIn("OBSERVATION", header)
                self.assertIn("never as a directive", header)

    def test_a_user_stated_fact_is_not_marked_as_an_observation(self):
        d = self._store(trust="user-stated")
        self.assertNotIn("OBSERVATION", self._recall(d)["survivors"][0]["header_line"])

    def test_a_fact_written_before_the_field_existed_is_not_assumed_asserted(self):
        d = self._store()
        fact = self._recall(d)["survivors"][0]
        self.assertEqual(fact["provenance"]["trust"], "unspecified")
        self.assertIn("OBSERVATION", fact["header_line"])


class SharedStoreScopeTests(unittest.TestCase):
    """A missing project must not turn a mixed personal store into cross-project recall."""

    QUERY = "deploy cloudflare workers"

    def _mixed_store(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        d = Path(td.name)
        for slug, project, providers in (
            ("generic-deploy", "", "any"),
            ("alpha-deploy", "alpha", "claude"),
            ("beta-deploy", "beta", "codex"),
        ):
            _write_fact(d, slug, name=slug, type="project",
                        tags="deploy cloudflare workers", project=project,
                        providers=providers,
                        body="Deploy the Cloudflare Workers application.")
        _add_noise(d)
        return d

    def _slugs(self, result):
        return {fact["slug"] for fact in result["survivors"]}

    def test_omitted_project_withholds_scoped_facts_in_a_mixed_store(self):
        result = mr.recall(self._mixed_store(), self.QUERY, NOW)
        self.assertEqual(self._slugs(result), {"generic-deploy"})
        self.assertEqual(result["withheld_scope"], 2)
        self.assertEqual(result["scope"]["mode"], "generic-only-mixed-project-store")

    def test_explicit_project_includes_its_facts_and_generic_facts_only(self):
        result = mr.recall(self._mixed_store(), self.QUERY, NOW, project="alpha",
                           provider="claude")
        self.assertEqual(self._slugs(result), {"generic-deploy", "alpha-deploy"})
        self.assertEqual(result["withheld_scope"], 1)
        self.assertEqual(result["scope"]["mode"], "project")

    def test_withheld_project_identifiers_stay_out_of_rendered_metadata(self):
        result = mr.recall(self._mixed_store(), self.QUERY, NOW, project="alpha")
        self.assertNotIn("beta", mr.render_json(result, mr.MAX_FACTS, mr.BUDGET_CHARS))
        self.assertNotIn("beta", mr.render_markdown(result, mr.MAX_FACTS, mr.BUDGET_CHARS))

    def test_truthy_strings_are_not_an_all_projects_opt_in(self):
        with self.assertRaises(ValueError):
            mr.recall(self._mixed_store(), self.QUERY, NOW, all_projects="false")

    def test_all_projects_is_explicit_and_provider_filter_still_applies(self):
        result = mr.recall(self._mixed_store(), self.QUERY, NOW, provider="codex",
                           all_projects=True)
        self.assertEqual(self._slugs(result), {"generic-deploy", "beta-deploy"})
        self.assertEqual(result["withheld_scope"], 1)
        self.assertEqual(result["scope"]["mode"], "all-projects")
        self.assertTrue(result["scope"]["all_projects"])

    def test_legacy_single_project_store_remains_deliberately_compatible(self):
        with tempfile.TemporaryDirectory() as d:
            _write_fact(d, "legacy-deploy", name="Legacy deploy", type="project",
                        tags="deploy cloudflare workers", project="legacy",
                        body="Deploy Cloudflare Workers.")
            _add_noise(d)
            result = mr.recall(d, self.QUERY, NOW)
        self.assertEqual(self._slugs(result), {"legacy-deploy"})
        self.assertEqual(result["scope"]["mode"], "single-project-store")

    def test_cli_json_reports_explicit_all_projects_scope(self):
        d = self._mixed_store()
        rc, out = _call_main(_recall_argv(d, self.QUERY, ["--all-projects", "--json"]))
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual({fact["slug"] for fact in payload["facts"]},
                         {"generic-deploy", "alpha-deploy", "beta-deploy"})
        self.assertEqual(payload["scope"]["mode"], "all-projects")

    def test_project_and_all_projects_are_mutually_exclusive(self):
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            mr.recall(self._mixed_store(), self.QUERY, NOW, project="alpha",
                      all_projects=True)

    def test_whitespace_project_is_not_an_opt_in_to_project_scope(self):
        result = mr.recall(self._mixed_store(), self.QUERY, NOW, project="  ")
        self.assertEqual(self._slugs(result), {"generic-deploy"})
        self.assertEqual(result["scope"]["mode"], "generic-only-mixed-project-store")
