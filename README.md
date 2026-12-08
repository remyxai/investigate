# investigate

**Turn engineering questions into experiments.**

You're an engineer with a question that matters: *should we adopt the simpler architecture? Is the cheaper model good enough? Which of these two approaches actually works better?* You could guess, or you could investigate — design a discriminating experiment, run it, and decide from evidence.

`investigate` packages that practice so your coding agent does it methodically: pre-registered decisions, adversarial baselines, budget-constrained experiments, and auditable results.

## What it looks like

Open your coding agent and invoke the skill:

```
/investigate Can we replace our current model with a cheaper one
             without compromising tool-use reliability?

Budget: $10, 30 minutes
```

You get back a **decision brief** — not a transcript to reconstruct:

```
DECISION
  Reduce agent operating costs without compromising reliability.

ALTERNATIVES
  Smaller model · Selective routing · Prompt compression

FINDINGS
  ✓ Smaller model: 87% cost cut, 5/5 reliability tasks passed
  ✓ Routing: 40% cut, 3/3 passed (limited to tool-heavy workloads)
  ? Prompt compression: 15% cut, untested on edge cases

RECOMMENDATION
  Adopt the smaller model for tool-use; route edge cases.
  Evidence and reproduction commands below.
```

## Install (2 minutes)

### Option A: Claude Code skill (recommended)

```bash
git clone https://github.com/remyxai/investigate ~/.claude/skills/investigate-repo
cp -r ~/.claude/skills/investigate-repo/skills/investigate ~/.claude/skills/
```

Now `/investigate` is available in any Claude Code session.

### Option B: Full toolkit (CLI + skill)

```bash
pip install remyx-investigate
investigate init "your question here"
```

The CLI adds pre-registration gates, budget ceilings, challenge loops,
dispatch to isolated arms, and portable evidence bundles. It's alpha —
useful if you want the discipline enforced, not just suggested.

### Option C: Read the methodology

The full method is in [`skills/investigate/SKILL.md`](skills/investigate/SKILL.md)
and [`skills/investigate/methods/`](skills/investigate/methods/) — seven
method cards covering adversarial baselines, fidelity-0-first experiment
selection, multi-fidelity escalation, and pre-committed stopping rules.
Capable agents can apply it from the text alone.

## What the methodology does

| Step | What happens | Why it matters |
|---|---|---|
| **Pre-register** | Question, alternatives, budget, stopping rule — *before* any evidence | Prevents moving goalposts after seeing results |
| **Challenge the baseline** | An independent pass asks "is this really the strongest simpler alternative?" | Catches strawman comparisons that flatter the proposed design |
| **Phase-1 gate** | Every investigation answers from retained evidence *before* executing | Reuse quality is scored before spend |
| **Fidelity-0 first** | Read code and retained evidence before running anything | Analytical reading resolves more than intuition suggests |
| **Close under a registered outcome** | Only pre-committed decisions are valid conclusions | Inconclusive routes somewhere; it never authorizes scope creep |
| **Export a bundle** | Portable, digest-manifested investigation record | Share what you learned; the bundle is the cloud-sync contract |

## Worked example

[**Agent economics investigation**](examples/agent-economics/DECISION_BRIEF.md) —
"Can we cut the operating cost of AI coding-agent investigations by ≥50%
without compromising reliability?"

**Result:** 87–89% cost reduction per hand at identical 5/5 reliability.
Model class is the lever; execution scope is nearly free. The cheapest
cell ($0.13, 84 seconds) was also the fastest and flagged the hidden
coupling pre-execution.

Full pre-registration, challenge loop (overturned twice before upholding),
four-armed experiment, and close under the registered outcome — all
ledgered and verifiable via `investigate verify`.

## Share what you learn

After an investigation:

```bash
investigate export
```

produces a portable JSON bundle with your question, all pre-registrations,
challenges, hands, evidence, and a digest manifest. Send it to a colleague,
attach it to a PR, or keep it as your investigation record.

If a colleague's coding agent reads the bundle, it can continue the
investigation — picking up what's established, what's refuted, and what
remains open — without your conversation history.

## When NOT to use the CLI

If you're a solo developer with a capable agent and no audit requirement,
the skill text and method cards carry the methodology. The CLI earns its
keep when:
- You want budget ceilings **enforced**, not suggested
- You want the challenge loop to **refuse** weak baselines
- You want investigation records that someone else can verify
- You're working with a team that needs to trust the process

## Status

Alpha. 28 tests. Dispatch tested against `claude -p`; agent-agnostic seam
smoke-tested. Known limitations in the [docs](docs/limitations.md).

## License

MIT
