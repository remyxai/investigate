# investigate

**Turn engineering questions into experiments.**

```bash
# in your coding agent:
/investigate Can we use a cheaper model without breaking reliability?
```

## Install

**CLI + skill** (recommended — context, refs, and handoff generation need the CLI):
```bash
pipx install git+https://github.com/remyxai/investigate.git
git clone https://github.com/remyxai/investigate ~/investigate
cp -r ~/investigate/skills/investigate ~/.claude/skills/
```

**Skill only** (the method without the tooling — `investigate context`,
`--ref`, and HANDOFF generation will not be available):

## What you get

A **decision brief** — not a transcript:

```
DECISION   Adopt the smaller model; route edge cases.
FINDINGS   ✓ 87% cost cut, all reliability checks passed
           ? Prompt compression: untested on edge cases
EVIDENCE   Reproduction commands below.
```

## The method

1. **Pre-register** the question, alternatives, budget, and stopping rule before any evidence.
2. **Challenge** the baseline — is there a stronger simpler alternative?
3. **Investigate** at the cheapest fidelity that resolves the question.
4. **Close** only under a pre-committed outcome.
5. **Share** a portable investigation record.

Full method in [`skills/investigate/SKILL.md`](skills/investigate/SKILL.md) and seven method cards in [`skills/investigate/methods/`](skills/investigate/methods/).

## Continue an investigation

Give a fresh agent the current decision, active evidence, unresolved gaps, work
not executed, and the order in which to inspect the full history:

```bash
investigate context                         # deterministic JSON
investigate context --format yaml           # equivalent structured context
investigate context --format markdown --out HANDOFF.md
investigate context --ref close:12           # safe detail on demand
```

`HANDOFF.md` is generated from the ledger, not authoritative state of its own.
Its first line carries the source digest; regenerate it after the investigation
changes. Context output is metadata-only: evidence bodies, model transcripts,
commands, stdout, absolute paths, and credentials are omitted.

## Share what you learn

```bash
investigate share                 # local artifacts only; nothing is uploaded
investigate share --publish-gist  # additionally upload a secret gist
```

Produces:

| Artifact | What it is | Who it's for |
|---|---|---|
| `investigation.html` | Self-contained page with the bundle embedded — opens in any browser, no hosting | Humans |
| `investigation_bundle.json` | Portable, digest-manifested record | File-based import |
| GitHub gist (opt-in) | The bundle JSON for coding agents | `--publish-gist` only |

Every shared investigation carries the install instructions — a colleague who finds your result useful can install the skill in two commands and run their own.

## Example

[Warmup release decision](examples/warmup-decision/README.md) — a complete
self-contained investigation (bundle you can import, generated handoff,
deterministic regeneration script).

The sample figures above are illustrative. In our own controlled worker-cost
experiments, routing investigations through the method cut measured agent
expenditure on a decision task substantially (e.g., 87% on the agent-economics
case) — those are specific experimental results under recorded conditions, not
a general guarantee; see the method cards for the setups.

## License

MIT
