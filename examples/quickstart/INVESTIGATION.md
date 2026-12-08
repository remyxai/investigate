# Example: Should you cache your agent's tool-call results?

A complete walkthrough: `expdesign init` → gather → decide → challenge →
lock → arm → dispatch → close. Reproducible on any machine with Python
3.9+ and a coding-agent CLI. Budget: 15 min, zero dependencies.

## The question

"You're building an agent that calls external tools. Response latency is
dominated by repeated identical tool calls. Should you add a result cache?"

## Quick walkthrough

```bash
expdesign init "Should we add a tool-call result cache to our agent?"
expdesign gather --kind internal-code --ref src/agent/ --note "current call patterns"
expdesign decide --render-prompt > decide_prompt.txt
# ... author prereg.json answering the prompt ...
expdesign decide --submit prereg.json
expdesign challenge --render-prompt > challenge_prompt.txt
# ... answer it (independently!) ...
expdesign challenge --submit challenge.json
expdesign decide --lock
expdesign arm add with-cache
expdesign arm add without-cache
expdesign dispatch --arm with-cache --timeout 600
expdesign dispatch --arm without-cache --timeout 600
expdesign ledger
expdesign close --outcome <registered-label>
```

## What the pre-registration must contain

See `prereg.json` in this directory for a valid example: question,
alternatives (cache vs no-cache), adversarial baseline (the strongest
simpler alternative — e.g., request deduplication instead of full
caching), critical unknowns (hit rate, staleness risk), experiment
ladder (F0: read the call patterns; F1: replay with/without), budget,
and a stopping rule with an `inconclusive` row.
