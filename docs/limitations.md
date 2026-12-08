# Known limitations (alpha)

## Dispatch layer

- **Agent compatibility**: tested against `claude -p`; the agent command
  is overridable via `EXPDESIGN_AGENT_CMD` and the seam is smoke-tested
  against a stub, but no real second-agent (Codex, OpenCode, Gemini)
  invocation has been verified end-to-end.
- **Permission model**: hands run with `acceptEdits + Bash(python3:*)`;
  interpreters outside that grant are auto-denied (observed: `.venv/bin/python`).
- **Timeout handling**: timed-out hands are recorded as `hand_failure`
  with partial output; recovery is manual (re-dispatch).

## Investigation lifecycle

- **Single-session**: no cross-session resume of a dispatch in progress.
- **Budget enforcement**: acquisition-minutes are self-reported by hands;
  the ceiling gate sums these, but there's no wall-clock enforcement.
- **Receipt persistence**: receipts are written to disk and ledgered, but
  there's no tamper-detection beyond the digest manifest.

## What we mean by "orchestration and evidence recording" (not "enforcement")

The CLI records and gates what it can see. It cannot prevent an agent
from executing commands outside the runtime. The `run --actor` command
provides a sanctioned path for direct execution; it does not close the
unrecorded paths. Until the execution boundary is tested under pressure,
"enforcement" would be an overclaim.

## Evaluation status

Evaluated on three decision shapes (reuse, calibration, selection) plus
a handoff test and a self-investigation — all pre-registered, all
scorer-verified. n=1 model family, willing-compliance regime. The
methodology-as-text finding means capable agents can apply the method
without the CLI; the CLI's measured value is challenge-loop iteration,
budget enforcement, failure recording, and audit artifacts.
