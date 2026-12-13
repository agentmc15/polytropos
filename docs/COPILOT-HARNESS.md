# The Copilot harness

A guide to the GitHub Copilot CLI side of this monorepo: the same per-task model routing and
cost-awareness this plugin gives Claude Code, ported to Copilot's own agent/model mechanics.

See [../copilot-docs/README.md](../copilot-docs/README.md) ([HTML](../copilot-docs/index.html)) for the task-oriented user guide to this harness.

---

## What this is

This repo now has two independent surfaces:

- **Repo root** — the Claude Code plugin (`.claude-plugin/`, `skills/`, `bin/`), live-installed
  via the local marketplace. Unchanged by this work.
- **`copilot/`** — the Copilot harness bundle: `aesop.toml` (the manifest, source of truth for
  what the bundle contains, in the TOML dialect of aesop's v1 schema) plus a `.github/` tree of
  native Copilot config files. Both are
  hand-authored in the formats aesop's (`github:agentmc15/aesop`) Copilot emitter produces as of
  commit `5506617` — `aesop compile` is never run in this repo; `tests/test_copilot_bundle.py`
  enforces that the manifest and the bundle stay consistent by hand.
- **Shared core** — `data/` holds two pricing files that never merge (`pricing.json` for Claude
  Code, `pricing.copilot.json` for Copilot); `bin/copilot_pricing.py` is the cost engine both the
  bundle's agent and this doc read; `bin/harness_select.py` detects which harness(es) are on
  `PATH` and materializes the Copilot bundle into a Copilot home.

## Install into Copilot CLI

```bash
python3 bin/harness_select.py detect
python3 bin/harness_select.py install --harness copilot
```

`detect` reports whether `claude` and `copilot` are on `PATH` and prints the right next step for
each. `install --harness copilot` copies every `copilot/.github/agents/*.agent.md` file into
`<home>/agents/`, rewriting every `{{POLYTROPOS_ROOT}}` placeholder to this repo's absolute
path along the way — Copilot has no `${CLAUDE_PLUGIN_ROOT}`-style runtime variable, so the
placeholder has to be resolved at install time instead of read at run time. The default home is
`~/.copilot`; override it with `--copilot-home <dir>`. Add `--dry-run` to see the destination
paths without writing anything.

**The installer will not overwrite what it does not own.** Each destination is classified before
anything is written: absent (installed), already identical (left alone), written by this
installer and unchanged since (refreshed — the routine upgrade, no flag needed), or *anything
else*. That last case — a same-named agent you wrote yourself, or your edits to one of ours — is
**preserved**, printed with its reason, and the command exits 2. It used to be overwritten
silently. To take those destinations over anyway, rerun with `--adopt-existing`, which writes
the bundle's version and keeps your prior bytes beside it as `<name>.polytropos-bak`. Ownership
is recorded in `<home>/polytropos/install-manifest.json`; delete it and every destination
becomes unowned again.

**Precedence gotcha:** an agent under `~/.copilot/agents/` overrides a same-named agent defined
at the repo level, so a stale installed copy of `route.agent.md` silently shadows an updated one
in `copilot/.github/agents/` until you reinstall.

A repo can also adopt the bundle without the installer, by copying `copilot/.github/` into itself
directly — useful if you want the config checked into a project rather than materialized into a
personal Copilot home.

## Route a task

Ask the `route` agent before an expensive run, the same way you'd ask this plugin's `/route`
skill. Two ways to invoke it:

- Interactive: `/agent` inside a Copilot CLI session, then pick `route`.
- One-shot: `copilot --agent route --prompt "<task description>"`.

It classifies the task into a tier (`cheap` / `mid` / `strong` / `frontier`), estimates cost for
2-3 candidate models across vendors, and returns a compact table — candidates, USD, AI Credits,
one-line rationale each, the recommendation bolded — followed by the single command to act on it.

There are five ways to act on a recommendation:

| Mechanism | How |
|---|---|
| One-shot dispatch | `copilot -p "<task>" --model <model-id>` |
| Interactive switch | `/model` inside a session (policy-disabled models prompt to enable) |
| Session default | `COPILOT_MODEL=<model-id>` environment variable |
| Persistent default | `"model"` key in `~/.copilot/settings.json` (or `$COPILOT_HOME/settings.json`) |
| Per-agent pin | `model:` frontmatter in a `.github/agents/*.agent.md` or `~/.copilot/agents/*.agent.md` file |

## Pricing: AI Credits

Copilot bills all model usage — input, cached input, output; Anthropic models and the GPT-5.6
and GPT-6 families also bill cache writes — in **AI Credits (AIC)**, at a fixed USD rate encoded
as `billing_unit.usd_per_credit` in `data/pricing.copilot.json`. Code completions and next-edit
suggestions are not billed in AIC.

Paid individual plans match their subscription price to a base AIC allowance 1:1, plus a flex
allotment GitHub can rebalance: `pro` ($10/mo → 1,500 AIC), `pro-plus` ($39/mo → 7,000 AIC),
`max` ($100/mo → 20,000 AIC) each carry a fixed `included_aic_per_month` in the data file; `free`
has a small variable allowance; `business` and `enterprise` pool AIC at the org level instead of a
fixed per-seat number. (Recall 1 AIC = `usd_per_credit`, i.e. one cent.)

The table below is a **snapshot of `data/pricing.copilot.json`, cached `2026-12-13`** — treat it
as a labeled point-in-time reference, not a live source; the file itself is authoritative. Prices
are USD per million tokens (MTok).

**The 31-row snapshot, checked on 2026-12-13,** is cumulative from the published 2026-09-24
baseline. Seven rows joined in November — `claude-fable-5.2`, `gpt-6.1-terra`,
`claude-haiku-5.5`, `gemini-4-hydrogen`, `gemini-4-argon`, `gemini-4-carbon`, and `grok-4.5` —
then six joined in December: `gpt-6.2-astra`, `gpt-6.2-sol`, `gpt-6.3-astra`, `gemini-4-neon`,
`mai-code-2`, and `mai-code-2-flash`. Twelve rows moved to `retired_models` in the November
snapshot, followed by `claude-opus-4.8-fast`, retired on 2026-11-30, in December. The refresh also
applied GitHub's current $4 input / $0.20 cached input / $20 output rates to Gemini 4 Argon and
Carbon after their promotions ended. The account's Copilot CLI `/model` picker confirmed, on
2026-09-24 and without sending a model prompt, the displayed names of Claude Fable 5.1, Claude
Opus 5.5, GPT-6 Astra/Sol/Luna, Gemini 3.8 Flash, MAI-Code-1.1-Flash, Grok 4.7, and Kimi K3.

> **Slug evidence differs by row.** Zero-prompt CLI checks on 2026-09-24 opened
> `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `claude-fable-5.1`, `claude-opus-5.5`,
> `gemini-3.8-flash`, `mai-code-1.1-flash`, `grok-4.7`, and `kimi-k3` with their expected display
> names and used 0 AIC. All 13 rows added after the published baseline come from GitHub's pages
> alone: no Copilot CLI check was run for them, so their slugs follow the file's naming convention
> and remain unverified until `/model` shows them. The file deliberately puts GPT-6 Astra, GPT-6
> Sol, Gemini 3.8 Flash, and GPT-6 Luna first in their tiers because file order supplies the
> no-preference defaults.
>
> **Fable is opt-in.** GitHub says Fable 5, 5.1 and 5.2 retain prompts and outputs by default for
> safety classifiers, subject to its documented ZDR/EFS conditions. All three remain selectable, but
> GPT-6 Astra is the default frontier lane. Never infer an account's Fable entitlement from this
> registry; `/model` and organization policy remain authoritative.

| Tier | Model | Vendor | $ in | $ cached in | $ out | flags |
|---|---|---|---:|---:|---:|---|
| frontier | `gpt-6-astra` | openai | $10.00 | $1.00 | $50.00 | long-ctx >272K; default |
| frontier | `claude-fable-5.1` | anthropic | $10.00 | $0.25 | $50.00 | retention caveat |
| frontier | `claude-fable-5.2` | anthropic | $8.00 | $0.20 | $40.00 | retention caveat |
| frontier | `claude-fable-5` | anthropic | $10.00 | $1.00 | $50.00 | retention caveat |
| frontier | `gpt-6.2-astra` | openai | $8.00 | $0.40 | $40.00 | long-ctx >272K |
| frontier | `gpt-6.3-astra` | openai | $8.00 | $0.40 | $40.00 | long-ctx >272K |
| strong | `gpt-6-sol` | openai | $2.00 | $0.20 | $10.00 | long-ctx >272K; default |
| strong | `gpt-6.1-sol` | openai | $2.00 | $0.10 | $10.00 | long-ctx >272K |
| strong | `claude-opus-5.5` | anthropic | $4.00 | $0.20 | $20.00 | — |
| strong | `gpt-5.3-codex` | openai | $1.75 | $0.175 | $14.00 | — |
| strong | `gpt-5.6-sol` | openai | $4.00 | $0.40 | $20.00 | long-ctx >272K |
| strong | `grok-4.6` | xai | $2.00 | $0.50 | $6.00 | long-ctx >200K |
| strong | `kimi-k3` | moonshot | $3.00 | $0.30 | $15.00 | — |
| strong | `gemini-4-argon` | google | $4.00 | $0.20 | $20.00 | — |
| strong | `gemini-4-carbon` | google | $4.00 | $0.20 | $20.00 | — |
| strong | `gpt-6.2-sol` | openai | $2.00 | $0.10 | $10.00 | long-ctx >272K |
| strong | `mai-code-2` | microsoft | $0.50 | $0.025 | $2.50 | promo→2027-05-16 |
| mid | `gemini-3.8-flash` | google | $0.75 | $0.075 | $3.75 | promo→2026-12-31; default |
| mid | `claude-sonnet-5` | anthropic | $2.00 | $0.20 | $10.00 | — |
| mid | `claude-sonnet-5.5` | anthropic | $2.00 | $0.10 | $10.00 | — |
| mid | `gpt-6.1-terra` | openai | $1.00 | $0.05 | $5.00 | long-ctx >272K |
| mid | `gemini-4-hydrogen` | google | $1.50 | $0.075 | $7.50 | — |
| mid | `grok-4.7` | xai | $2.00 | $0.50 | $6.00 | long-ctx >200K |
| mid | `grok-4.5` | xai | $2.00 | $0.50 | $6.00 | long-ctx >200K |
| mid | `gemini-4-neon` | google | $3.00 | $0.15 | $15.00 | — |
| cheap | `gpt-6-luna` | openai | $0.10 | $0.01 | $0.50 | long-ctx >272K; default |
| cheap | `mai-code-1.1-flash` | microsoft | $0.20 | $0.02 | $1.20 | — |
| cheap | `claude-haiku-4.5` | anthropic | $1.00 | $0.10 | $5.00 | — |
| cheap | `claude-haiku-5.5` | anthropic | $0.10 | $0.01 | $0.50 | long-ctx >100K |
| cheap | `gpt-5.6-luna` | openai | $0.20 | $0.02 | $1.20 | long-ctx >200K |
| cheap | `mai-code-2-flash` | microsoft | $0.05 | $0.005 | $0.25 | promo→2027-05-16 |

`gemini-3.8-flash` carries GitHub's published promotional rate through 2026-12-31. `mai-code-2`
and `mai-code-2-flash` carry promotional rates through 2027-05-16; their post-promotion rates are
recorded in the file. Long-context rows apply their stepped rates when one request exceeds
the stated threshold; the estimator's whole-request simplification is documented in
`bin/copilot_pricing.py`. Retired rows are not in this table: they live in the file's
`retired_models`, each with its `retired_on` date. Two of them, `claude-opus-4.8` and
`claude-sonnet-4.6`, GitHub still serves to individual subscribers on annual plans; they stay
retired here because a monthly subscriber cannot select them. GPT-5.4 nano is on GitHub's pricing
page but not offered in Copilot CLI, so it has no row.

## Updating Copilot prices

1. Edit `data/pricing.copilot.json` only — pull fresh numbers from the URL in its own
   `update_from` field.
2. Bump its `cached_date`.
3. Refresh this doc's snapshot table in the *same* change (it's hand-maintained, not generated).
4. Rerun `python3 -m unittest discover -s tests` — `tests/test_copilot_bundle.py` and the cost
   engine's regression tests both read this file.

**The next promo re-check is Gemini 3.8 Flash.** Its `promo.until` is 2026-12-31; MAI Code 2 and
2 Flash follow on 2027-05-16. Read `update_from` at or after each date, then either replace the
rate fields and remove the `promo` block or restate its extension. The correction lands in this doc
together with the data file.

## Beyond routing: budget mode and `goliath`

Two bundle capabilities are neither routing nor part of the original Phase-2 workflow narrative in
[COPILOT-WORKFLOW.md](COPILOT-WORKFLOW.md). Both are **skill-only** — a
`copilot/.github/skills/<name>/SKILL.md` with no same-named `.agent.md` — so each is invoked as
`/budget` or `/goliath` in a prompt (or auto-loaded when a request matches its `description:`),
never through `copilot --agent`.

### Budget mode — `/budget`, and `run --budget`

Budget mode runs an *existing* kit on a lower dispatch ladder when AI Credits are tight. It moves
where the execute driver dispatches and nothing else — not the kit's scope, not how it verifies,
not how it reviews. The driver surface:

```bash
python3 bin/copilot_execute.py run --kit <dir> --task <id> --budget --dry-run
python3 bin/copilot_execute.py run --kit <dir> --task <id> --budget [--budget-profile M]
python3 bin/copilot_execute.py budget --kit <dir>
```

`--budget` dispatches one tier below the task's pin, with the cheapest tier as the floor — one
rung, never two, and never a rung it invented. `--budget-profile` names which task profile the
cost estimate is figured at; the accepted values are the `task_profiles` keys in
`data/pricing.copilot.json`, and an unknown one exits 2 before anything is dispatched. The
separate `budget --kit <dir>` subcommand reads that kit's `NOTES.md` and totals the runs recorded
there into a ledger plus a verdict; it dispatches nothing and spends nothing.

What budget mode deliberately leaves alone: the verifier, which is already at the floor tier, and
`review`, which takes no budget flag at all and always dispatches the reviewer at its standard
tier. The architect drop is **taught, not enforced** — the driver never dispatches the architect,
so the skill tells you to pick that tier yourself from `python3 bin/copilot_pricing.py models`
rather than from memory, because the roster and its tiers can change underneath you.

The measurement is a labeled estimate over a named task profile, never a bill, and it is allowed
to come back negative: `BACKFIRED` is the driver's own word for a run whose escalations cost more
than its demotion saved. At kit level the headline net covers only `done` runs — blocked runs, and
runs where no demotion was possible, are reported on their own labeled lines instead of being
folded into it. `tests/test_copilot_budget.py` is the enforcement: it pins the
one-tier/floor-cheapest demotion, the rung a demoted task escalates back to, the `NOTES.md` line
shape, and the not-counted and `BACKFIRED` reporting paths.

How the demotion interacts with the escalation ladder inside one `run` is described where that
ladder is: [COPILOT-WORKFLOW.md](COPILOT-WORKFLOW.md#budget-mode).

### `goliath` — a ten-role pipeline policy

`copilot/.github/skills/goliath/SKILL.md` is a Copilot-CLI-only orchestration *policy*. The
architect plans first, then the full R10 tier from [ROLE-EXPERIMENT.md](ROLE-EXPERIMENT.md)
runs in its canonical order — scout, implementer, test-author, verifier, second-verifier,
red-team, reviewer, security-auditor, docs-editor, and synthesizer — and the work is accepted
only when all ten report success against the architect's plan (the three roles that produce no
adjudicable findings by completing their duty); on failure the exact evidence goes back to the
responsible role and only the failed stage reruns. It ships no driver and no agent of its own:
it is instructions for sequencing dispatches
(`copilot -p "<role brief>" --model <resolved-id> --effort=max`) plus a reporting contract — a
closing ledger naming each role, the model actually used, any fallback taken, files changed,
verify commands and their results, the reviewer decision, and the red-team and
security-auditor findings, and no success claim when a required role could not run.

Its per-role model table lives in the skill as a primary plus one fallback per role, by display
name only, with every dispatch at Max reasoning effort. The implementer's own model doubles as
every role's fallback, so a checking role that falls back shares the implementer's model and
the ledger must flag it. The skill requires resolving each row against
`python3 bin/copilot_pricing.py models` and the live `/model` picker before dispatch, and if
every candidate for a role is unavailable the run stops and names the missing role rather than
substituting a model outside that role's row. Because `bin/copilot_execute.py` forwards no
effort flag, a goliath run dispatches directly instead of through that driver. `grok-4.6` and
`gemini-3.7-flash` were originally added to `data/pricing.copilot.json` for an earlier goliath
roster; GitHub retired `gemini-3.7-flash` on 2026-10-19 and it now lives in `retired_models`. The
current roster uses neither Grok nor Gemini.

## Statusline (experimental)

Copilot CLI (added ~May 2026, modeled on Claude Code's statusline) can run a command that
renders a live status line, the Copilot-side parity twin of this plugin's own Claude Code
statusline (`bin/statusline.py`). **Treat this integration as experimental** — Copilot's
payload schema is only partly documented publicly, so `bin/copilot_statusline.py` parses every
field defensively and degrades to a plain fallback line rather than ever crashing.

Enable it inside a Copilot CLI session, then apply the change:

```
/statusline
/restart
```

`/statusline` walks you through pointing Copilot at a command; give it this repo's script by
absolute path. The resulting block in `~/.copilot/settings.json` looks like:

```json
{
  "experimental": true,
  "statusLine": {
    "type": "command",
    "command": "python3 /absolute/path/to/polytropos/bin/copilot_statusline.py"
  }
}
```

(`experimental: true` is Copilot's own gate for this still-evolving feature, not something this
repo adds.) Copilot pipes a JSON payload to the command's stdin on each render; the script
prints one line back, e.g. (a real capture, Copilot CLI v1.0.70):

```
claude-sonnet-5 | 17.7 AIC (~$0.18) | ctx 3% | 25m45s
```

Model name (`model.id`, falling back to a trimmed `model.display_name`), AI Credits (`ai_used.total_nano_aiu / 1e9` — the nano scale
is confirmed, so the USD gloss computed from `data/pricing.copilot.json`'s
`billing_unit.usd_per_credit` is always shown alongside it, never a hardcoded rate),
context-window percentage (`context_window.current_context_used_percentage`), session duration
(`cost.total_duration_ms`), and cache/premium-request counts each render only when the payload
actually carries that field; an empty, invalid, or field-free payload prints a minimal fallback
line instead of crashing. Older/flatter top-level field names are still tried as fallbacks for
schema-drift tolerance.

### `--compact`: complementing Copilot's built-in footer

Copilot CLI also has its own **built-in** statusline footer, toggled independently via
`showCustom`-style widgets in its settings — and that built-in footer already renders model
name, context %, and `Session: N AIC used`. If you run this script's default (full) line
*alongside* that built-in footer, three of its four segments just repeat what Copilot already
shows you.

`--compact` (alias `--slim`) fixes that by printing **only** the segments the built-in footer
doesn't have: the USD value of the session's AIC, and session duration — joined by ` · `, e.g.:

```
~$0.18 · 25m45s
```

It derives both figures via the exact same helpers the full line uses (no re-derivation, no
new pricing lookup path). Degradation is honest, never a placeholder: if the USD figure isn't
derivable but duration is, it prints duration alone; if neither is available, it prints an
**empty line** — the point being that this widget should contribute nothing when it has
nothing to add, rather than a dash or "n/a". The default (no `--compact`) mode is completely
unchanged.

Point `~/.copilot/settings.json`'s command at the `--compact` form to run it alongside the
built-in footer:

```json
{
  "experimental": true,
  "statusLine": {
    "type": "command",
    "command": "python3 /absolute/path/to/polytropos/bin/copilot_statusline.py --compact",
    "showCustom": true
  }
}
```

(Omit `--compact` — i.e. use the plain command from the block above — if you'd rather run this
script standalone, without Copilot's built-in footer, and want the full model/AIC/ctx/duration
line.)

The real payload schema is now pinned from a live capture, but the script still supports the
capture affordance in case it ever drifts:

```bash
python3 bin/copilot_statusline.py --capture /tmp/copilot-statusline-payload.json
# or: --debug   (writes the raw payload to stderr instead of a file)
```

Point `~/.copilot/settings.json`'s command at this form temporarily, trigger a render, then
inspect the captured file to confirm or correct the field names this script assumes — see the
docstring atop `bin/copilot_statusline.py` for the exact key list.

## Phase 2 roadmap

Items 1–3 of the original roadmap are now built — see
[COPILOT-WORKFLOW.md](COPILOT-WORKFLOW.md) for the architect → execute → verify → escalate
workflow (`bin/copilot_execute.py` + the `architect`/`implementer`/`verifier`/`reviewer`
agents), the budget-capped Ralph goal loop (`bin/copilot_ralph.py`), and the vendored
`lessons-loop` skill.

Phase 3 (cost visibility) is now built — see [COPILOT-COSTVIZ.md](COPILOT-COSTVIZ.md) for
`bin/copilot_usage.py` and the pooled-AIC `runway --pool-aic` extension. The aesop compile
round-trip has a written spec ([AESOP-COMPILE-PROPOSAL.md](AESOP-COMPILE-PROPOSAL.md)) to be
executed in aesop's own repo; Ralph per-tick real-cost feedback remains deferred
(`.claude/kits/copilot-costviz/PLAN.md`).
