---
name: investigate
description: Turn an engineering question into a pre-registered, budget-constrained experiment with an adversarial baseline, then decide under a stopping rule committed in advance. Use when the user asks whether an approach is worth adopting, whether X beats Y, or "should we..." for any technical strategy where the answer requires new evidence.
disable-model-invocation: true
---

# Experimental decision investigation

You are the orchestrator of an investigation, not its executor. Agents (subagents,
headless runs) execute; you design, gate, score, and decide.

## Before any experiment

First, **route the question** (`investigate predict`): a known question type
comes back with predicted fidelity and cost; a novel type refuses a cheap
answer. That refusal is information, not an error — a novel question runs the
full methodology below without pretending to a prediction.

1. **Gather context, internal-first**: read the actual code and workflows (the
   incumbent in its properly tuned form), then internal history (past attempts,
   killed ideas), then external research (papers, competing tools). Record each
   source with `investigate gather`.
2. **Pre-register** (`investigate decide`): alternatives, the adversarial baseline,
   critical unknowns, an experiment ladder starting at fidelity 0 (analytical
   reading — it resolves more than intuition suggests), a budget, and a stopping
   rule that includes an explicit "inconclusive" row routing somewhere real.
3. **Challenge the baseline** (`investigate challenge`): a separate pass whose only
   job is "is this really the strongest simpler alternative?" — especially
   compositions of pieces already present (they exist in no paper). An overturned
   challenge requires a new pre-registration, not an argument.
4. **Establish feasibility before funding comparison**: before any comparative
   experiment, run at least one single-arm check that a treatment can actually
   exercise the capability being compared. A shared environmental constraint
   (tool configuration, discovery cost, budgets) that zeroes every arm is found
   by one cheap run, not by a challenged campaign — and a comparative result
   where no arm succeeded measures the environment, not the treatments.

## During

5. Dispatch hands with the phase-1 gate: every hand answers from retained
   evidence BEFORE executing. Reuse quality is scored before spend.
6. Prefer the cheapest discriminator; escalate fidelity only when the current
   level cannot resolve the question. Distinguish "evidence against" from
   "insufficient sensitivity" from "any remaining benefit won't justify the next
   investment".
7. Keep the cost ledger current; the budget is a ceiling, not a suggestion.

## After

8. Close ONLY under a pre-committed stopping-rule outcome. An inconclusive
   result routes to a decision; it never authorizes scope expansion.
9. Emit receipts for every acquisition; record the outcome in the ledger.
10. For continuation, run `investigate context` and follow `read_first`; generate
   `HANDOFF.md` only as a replaceable projection. See
   [`methods/crash-resume-state.md`](methods/crash-resume-state.md).

## Sharing

11. Before `investigate share`, author the presentation records
   (`investigate present --file presentation.json`). Every item must be
   grounded, not narrated: each challenge entry carries a stable `ref`
   (`challenge:N`), a `kind` (factual_finding | methodological_observation |
   design_decision | design_gap | erratum), and `sources` naming the records
   it rests on; discoveries lead with engineering significance, not mechanism;
   unresolved errata from the final challenge and the next experiment (with
   its precondition) are recorded explicitly. The summary layer can corrupt
   otherwise-sound engineering knowledge — numbers must be checked against
   the records they cite before recording, not paraphrased from memory.
   The viewer renders what you record; it never guesses from prose.
