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
           ✓ Routing: 40% cut, 3/3 edge cases passed
           ? Prompt compression: untested on edge cases
EVIDENCE   Reproduction commands below.
```

## The method

1. **Pre-register** the question, alternatives, budget, and stopping rule before any evidence.
2. **Challenge** the baseline — is there a stronger simpler alternative?
3. **Investigate** at the cheapest fidelity that resolves the question.
4. **Close** only under a pre-committed outcome.
5. **Export** a portable evidence bundle.

Full method in [`skills/investigate/SKILL.md`](skills/investigate/SKILL.md)
and seven method cards in [`skills/investigate/methods/`](skills/investigate/methods/).

## Example

[Agent economics](examples/agent-economics/DECISION_BRIEF.md) — cut
investigation cost 87% at identical reliability.

## Share what you learn

```bash
investigate export
```

Produces a portable bundle (question, experiments, evidence, digest).
Send it to a colleague; their agent can continue the investigation.

## License

MIT
