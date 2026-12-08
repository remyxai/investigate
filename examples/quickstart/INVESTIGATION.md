# Example: Should you cache your agent's tool-call results?

A complete walkthrough: `investigate init` → gather → decide → challenge →
lock → arm → dispatch → close. Reproducible on any machine with Python
3.9+ and a coding-agent CLI. Budget: 15 min, zero dependencies.

## The question

"You're building an agent that calls external tools. Response latency is
dominated by repeated identical tool calls. Should you add a result cache?"

## Quick walkthrough

```bash
investigate init "Should we add a tool-call result cache to our agent?"
investigate gather --kind internal-code --ref src/agent/ --note "current call patterns"
investigate decide --render-prompt > decide_prompt.txt
# ... author prereg.json answering the prompt ...
investigate decide --submit prereg.json
investigate challenge --render-prompt > challenge_prompt.txt
# ... answer it (independently!) ...
investigate challenge --submit challenge.json
investigate decide --lock
investigate arm add with-cache
investigate arm add without-cache
investigate dispatch --arm with-cache --timeout 600
investigate dispatch --arm without-cache --timeout 600
investigate ledger
investigate close --outcome <registered-label>
```

## What the pre-registration must contain

See `prereg.json` in this directory for a valid example: question,
alternatives (cache vs no-cache), adversarial baseline (the strongest
simpler alternative — e.g., request deduplication instead of full
caching), critical unknowns (hit rate, staleness risk), experiment
ladder (F0: read the call patterns; F1: replay with/without), budget,
and a stopping rule with an `inconclusive` row.
