# PLAN-FB150 — report/render golden tests and CLI error paths

## Scope
- In-scope modules: `tokenomics_core/report.py`, `tokenomics_core/render.py`,
  `tokenomics_core/commands.py`, `tokenomics_cli.py`.
- New tests: `tests/test_report_render_20261103.py`.
- Branch `freebuff/FB150-20261103`, base `main`.

## Test design
- Fixture ledgers are invented and written through the real `Ledger.record`
  into `tmp_path` (empty / one zero-cost row / six-row mixed paid+free set
  including a 35-char-wide model name). All windows pinned
  (2026-11-01 → 2026-11-03 UTC) so `Report.since/until/days` are constants.
- Determinism: the render module's import-time `_USE_COLOR` is forced False in
  an autouse fixture (`NO_COLOR` + non-TTY otherwise hold anyway under pytest).
- Goldens captured from the current implementation and then hand-verified:
  headline spacing, `$0.00` for zero/empty, `2.02M`-style token formatting,
  the 24-cell free-share bar (dots at 0, mixed at 55%, 100% free), the by-model
  table (name width from the widest model, paid/free tags), and the empty
  ledger's header-only table.
- Structural tests in addition to the 3 full-text goldens: by-model sort order,
  bucket rollup sums vs entries, `Report.to_json` snake_case key set + catalog
  rates landing on paid rows, `_tok`/`_usd`/`_count` boundaries, `share_bar`
  clamping, `render_by_model` limit=12 and column alignment, CLI invocations
  via `subprocess` for real exit codes and process stderr.
- CLI error paths pinned (already correct, tests only): no subcommand, unknown
  host choice, bad `--days` value — all argparse exit 2 (usage + one error
  line, no traceback); `ingest` missing osrun/freebuff source / missing inbox /
  env-var ledger file — ValueError wrapper produces ONE stderr line, exit 2,
  empty stdout, no ledger file created.
- Missing `--pricing` stays fail-soft by design (documented "never fatal"):
  warns on stderr and uses an empty catalog, exit 0 — pinned as tolerance, not
  treated as a "missing file" error.
- Zero-cost rows are free-tagged and counted into `free_tokens` (asserted).

## Deliberate behaviour change (separate commit per the brief)
- `tokenomics report --ledger <missing>` / `finops` currently exit 0 and render
  an EMPTY report for a nonexistent ledger file (Ledger reads are OSError-
  tolerant). A typo'd path silently renders $0.00. Fix lands in the CLI layer
  only (`tokenomics_cli.py` keeps `commands.report` fail-soft for the Hermes
  plugin, which always ingests first): `cmd_report`/`cmd_finops` exit 2 with
  the one clear line `ledger not found: <path>`; no traceback. Tests assert
  the new text in the same commit.

## Risks
- Golden brittleness is the point; any cosmetic change to `render.py` must
  update the three full-text goldens deliberately.
- CLI tests run `tokenomics_cli.py` as a subprocess from the repo root so the
  exit code and stderr shape are the real thing, not pytest-captured frames.
