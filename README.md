# investigate

**Turn engineering questions into experiments.**

```bash
# in your coding agent:
/investigate Can we use a cheaper model without breaking reliability?
```

## Install

**Skill only** (recommended):
```bash
git clone https://github.com/remyxai/investigate ~/investigate
cp -r ~/investigate/skills/investigate ~/.claude/skills/
```

**Full toolkit** (CLI + skill):
```bash
pip install investigate-cli
```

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
investigate share
```

Produces three artifacts:

| Artifact | What it is | Who it's for |
|---|---|---|
| `investigation.html` | Self-contained page with the bundle embedded — opens in any browser, no hosting | Humans |
| GitHub gist | Secret gist with the bundle JSON | Coding agents |
| `investigation_bundle.json` | Portable, digest-manifested record | File-based import |

Every shared investigation carries the install instructions — a colleague who finds your result useful can install the skill in two commands and run their own.

## Example

[Agent economics](examples/agent-economics/DECISION_BRIEF.md) — cut investigation cost 87% at identical reliability.

## License

MIT
