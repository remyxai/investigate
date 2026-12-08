# investigate

Local-first experimental decision intelligence: turn engineering questions
into pre-registered, budget-constrained experiments with adversarial
baselines and auditable receipts.

## What it is

A methodology (skill + method cards) plus an enforcement CLI. The
methodology is the product; the CLI is for contexts where willing
compliance isn't enough — teams, gated workflows, audit requirements.

## Quick start

```bash
pip install -e ".[test]"
investigate init "Should we adopt X over Y?"
investigate gather --kind internal-code --ref src/ --note "the incumbent"
investigate decide --render-prompt        # -> author the pre-registration
investigate decide --submit prereg.json   # -> validate
investigate challenge --render-prompt     # -> independent challenge pass
investigate challenge --submit ch.json    # -> upheld or overturned
investigate decide --lock                 # -> nothing locks past its challenger
investigate arm add A --source <repo>
investigate dispatch --arm A --timeout 1500
investigate ledger
investigate close --outcome <registered-label>
```

## The discipline (enforced, not requested)

- No dispatch without a locked pre-registration (question, adversarial
  baseline with rejected candidates, experiment ladder starting at
  fidelity 0, budget ceiling, stopping rule with an `inconclusive` row)
- No lock without an upheld challenge — an overturned challenge requires
  a revised pre-registration, not an argument
- No close under an unregistered outcome
- No spend past the budget ceiling without an audited amendment
- Every dispatched hand answers from retained evidence BEFORE executing
  (the phase-1 gate), and both phases are recorded
- Direct execution goes through `investigate run --actor <name>` — there is
  no unrecorded way to spend

## When NOT to use the CLI

If you're a solo developer with a capable agent and no audit requirement,
the skill (`skills/investigate/SKILL.md`) and its method cards carry the
methodology. The CLI earns its keep when someone else needs to trust the
record.

## Status

Alpha. Known limitations: dispatch tested against `claude -p` (the agent
command is overridable via `EXPDESIGN_AGENT_CMD`; the seam is
agent-agnostic but only smoke-tested against a stub); receipt emission
and ledger persistence are young; hand-experiment sizing is guidance,
not enforcement.

## License

MIT
