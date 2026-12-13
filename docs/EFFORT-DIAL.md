# The effort dial — cross-harness contract

The effort dial is each non-Claude harness's reasoning-effort ladder, surfaced honestly to the
extent its CLI actually supports it. This doc records the contract, the mechanism per harness,
house guidance, where the facts came from, and the open items still deferred — so none of it
depends on this kit's conversation history. The ladders are not the same list on both harnesses,
and neither is frozen: read them from the data, never from this sentence.

## 1. The contract

The dial is DATA, not prose. Each harness's vocabulary lives ONLY in its own pricing file's
`knobs.reasoning_efforts` block, and is derived at run time — never hardcoded in a skill, prompt,
agent body, or script:

```bash
python3 bin/codex_pricing.py knobs      # Codex: lowercase API tokens
python3 bin/copilot_pricing.py knobs    # Copilot: Title-Case display forms
```

The two vocabularies never mix. As labeled snapshots of their own files — Codex at
**2026-12-13** and Copilot at **2026-12-13** — run the two commands above for the live lists.
Codex's
`knobs.reasoning_efforts` in `data/pricing.codex.json` is
`["low","medium","high","xhigh","max","ultra"]`, the literal tokens passed to
`-c model_reasoning_effort=<level>`; Copilot's `knobs.reasoning_efforts` in
`data/pricing.copilot.json` is `["Low","Medium","High","Extra High","Max"]`, what the
`/model` picker renders on screen. A Codex token never appears in a Copilot file or bundle body,
and a Copilot display word never stands in for a Codex flag value.

The two lists are not the same ladder with different casing, and it is worth naming how they
differ at both ends. The Codex list is a **shared fixed-effort ladder**, not a per-model menu: its
`reasoning_efforts_note` records what the local Codex runtime's `debug models` probe reported
on 2026-09-24, and says supported levels vary by model — consult a model's own
`supported_reasoning_efforts` before assuming a level is available to it. GPT-6.3 Astra's local
catalog entry also carries `persistent`, which is a model-specific mode. OpenAI's model page says
to omit reasoning effort when using persistent reasoning, so it is excluded from the shared fixed
ladder. The fixed ladder has
no `minimal` and does have `ultra`; the Copilot display list starts at `Low`, has no `Ultra`, and
tops out at `Max`, matching the CLI's `low | medium | high | xhigh | max` tokens. Where the
earlier GPT-5.6 announcement ladder (§4) and the Codex file disagree, the file
governs what `-c model_reasoning_effort=` may actually be set to on this machine, because it is
what the runtime itself reported.

## 2. Per-harness mechanism table

| Harness | Mechanism | Status |
|---|---|---|
| Codex | `-c model_reasoning_effort=<level>` on `codex exec`, and `codex_execute.py run --effort <level>` (validated against `knobs.reasoning_efforts` at run time — an unknown level errors before dispatch; under the opt-in `adaptive` routing policy an omitted effort is the model's own default, raised one step for a difficult task when the model reports that step, and a rung that cannot take the chosen level runs at its own default with the attempt saying so) | Confirmed |
| Copilot | Interactive `/model` picker; ←/→ arrow keys adjust the "Reasoning" column on the selected row. For headless commands, `copilot -p` accepts `--effort=LEVEL` or `--reasoning-effort=LEVEL`, where `LEVEL` is `low`, `medium`, `high`, `xhigh`, or `max`. Per-model picker support is recorded in `data/pricing.copilot.json`; rows showing `—` have no dial, while observed adjustable rows default to "Medium" | Interactive and headless CLI mechanisms confirmed; Polytropos's execute driver does not yet forward a chosen effort |
| Claude Code | — | Out of scope here; effort is managed in-model, not by a CLI dial |

The headless Copilot flags are a CLI capability, not yet a Polytropos execution-driver feature:
`bin/copilot_execute.py` does not accept or forward an effort selection. Its dispatched work
therefore uses the CLI/model default until that forwarding path is deliberately implemented and
verified. Codex's `--effort` path is already live in `bin/codex_execute.py`.

## 3. Guidance

- Omit the dial for routine work — the harness default applies (Copilot's observed default is
  "Medium"; Codex has no forced default).
- Step up ONE level at a time, only on failure evidence — never start at the top.
- Reach for the low end of the ladder for bulk or latency-sensitive work.
- Effort is orthogonal to model choice: a deeper effort level does not substitute for a tier
  jump. When a model has failed at the top of the ladder it actually supports — the last level in
  its own `supported_reasoning_efforts` on Codex, `Max` in the Copilot picker — that is a
  capability gap, not an effort problem.
- Burn honesty differs by harness. Codex under a ChatGPT subscription draws down opaque
  usage/rate limits, not dollars — any dollar figure shown for a subscription run is a labeled
  API-equivalent relative-burn proxy, never a bill (`billed_usd` stays null). Copilot AI Credits
  are real money, settled at the data-defined `billing_unit.usd_per_credit` rate.

## 4. Data provenance (historical captures, plus the 2026-09-24 Codex runtime probe)

- **GPT-5.6 announcement PDF (2026-07-18, authoritative for the announced ladder).** Confirms the
  ascending token ladder `minimal | low | medium | high | xhigh | max` — `max` is the deepest of
  those, giving more reasoning time than `xhigh`. GPT-5.6 (Sol/Terra/Luna) is GA across ChatGPT,
  Codex, and the API. This is a July snapshot of an announcement, superseded on both ends by the
  next bullet for what Codex actually accepts.
- **Codex runtime `debug models` probe (2026-09-24) and the local catalog capture
  (2026-12-13).** The earlier probe established the public fixed-effort ladder and the 2026-12-13 catalog
  capture supplied availability and supported-effort facts for newer cost-only rows. As of
  `data/pricing.codex.json`'s own `cached_date` **2026-12-13**, `ultra` is **in**
  `knobs.reasoning_efforts` — a rung on the ladder this file publishes, not only a mode — and
  `minimal` is not. The file keeps a `knobs.modes.ultra` entry for the behavior that comes with
  it; quoting its note: "Reported by the local Codex runtime as a supported reasoning effort for
  Astra, Sol, and Terra, with automatic task delegation; Luna does not report support. No pricing
  multiplier is inferred." Read that literally, and note what it does not say: it does not name a
  fan-out count, it does not say how the delegation is invoked or configured, and it explicitly
  declines to infer a price effect. It is also per-model, so a level in the shared ladder is not a
  level every model takes. The catalog's GPT-6.3 Astra `persistent` label is a separate special
  mode, not an extra fixed-effort rung.
- **`knobs.modes.fast` (same file).** Its note: "Codex fast mode: priority processing
  for time-sensitive work — the published speed lever. CLI surface and pricing impact unpublished
  as of cached_date — no flag or multiplier invented." So `fast` remains a published mode with no
  known CLI surface — nothing in this repo sets it, and nothing here should invent a flag for it.
- **Copilot `/model` picker screenshots (user-supplied).** The Reasoning column is the
  mechanism — footer literally reads "←/→ reasoning effort". Two display words were directly
  observed: "Medium" (default) and "Extra High" (Sol cycled up). Sol's picker cost panel shows
  500 / 3,000 / 50 / 625 credits per 1M tokens (input / output / cached input / cache write) —
  matching `gpt-5.6-sol`'s rates in `data/pricing.copilot.json` exactly.
- **GitHub Copilot CLI command reference and local `copilot --help` (2026-09-24).** Both document
  `--effort=LEVEL` and `--reasoning-effort=LEVEL` for headless Copilot commands, with the
  lowercase token ladder `low | medium | high | xhigh | max`. This confirms the headless CLI
  surface; it does not establish that the current execution driver forwards a selection.
- **Pricing registries.** `data/pricing.codex.json` records the locally observed Codex roster at
  its 2026-12-13 snapshot and its supported effort sets. `data/pricing.copilot.json` records the
  Copilot roster at its 2026-12-13 snapshot, with rows that say individually whether a picker or
  zero-prompt check confirmed their slug. Each file models a long-context tier only where its source
  publishes one. Read the current file rather than carrying a historical rate or threshold forward.

The pricing files are the live source of truth for all of the above; historical captures explain
why a field exists but are not substitutes for reading the dated data.

## 5. Open items ledger

| Open item | Single correctable point |
|---|---|
| The three unobserved Copilot display renderings (Low/High/Max) | `pricing.copilot.json` → `knobs.reasoning_efforts_note` |
| Polytropos Copilot execution-driver effort forwarding | `bin/copilot_execute.py` plus its CLI contract and tests |
| `fast` mode's CLI surface and pricing impact (both unpublished); and, now that `ultra` is a ladder rung, how its automatic task delegation is invoked or configured — the note records the behavior, not a control | `pricing.codex.json` → `knobs.modes` notes |
| Future Copilot roster or picker changes | `pricing.copilot.json` → `model_ids_note` and the dated picker evidence |
| Future Codex catalog or effort-support changes | `pricing.codex.json` → each model's `supported_reasoning_efforts` and `model_ids_note` |

A Claude-side `effort` skill is out of scope: Claude Code manages effort in-model, not through a
CLI dial, so there is no Claude-side counterpart to port.
