# Example: beta-warmup release decision

A complete, self-contained investigation: pre-registration, bound adversarial
challenge, deterministic probe evidence, presentation, and a close under the
pre-committed `reject` row.

- `investigation_bundle.json` — the portable, digest-manifested record. Import
  it anywhere: `mkdir demo && cd demo && investigate import
  ../investigation_bundle.json`, then `investigate context` for the current
  state and `investigate context --ref close:3` for decision detail.
- `HANDOFF.md` — the generated continuation context (regenerate with
  `investigate context --format markdown --out HANDOFF.md` after any change;
  the first line carries the source digest).
- `make_example.py` — regenerates the whole investigation deterministically
  through the CLI (`python3 make_example.py /tmp/warmup_example`).

The scenario is synthetic (momentum warmup under contamination); the workflow,
bindings, and supersession machinery are the real thing.
