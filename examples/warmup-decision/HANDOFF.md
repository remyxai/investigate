<!-- investigate-context/v1 digest=2aea59e8215ef8708892caa9e3686b4fc76ae285015633f953eafa9d7383197d revision={"challenge":1,"entry":3,"gate":0,"gathered":0,"hand":0,"preregistration":1} -->
# Investigation handoff

**Question:** Does momentum beta-ramp warmup improve contaminated direction recovery over fixed beta=0.95?
**State:** `closed`
**Dispatch:** blocked — investigation closed under 'reject'

## Investigation metadata
- **Active pre-registration:** `preregistration:1`
- **Active challenge:** `challenge:1`
- **Challenge binding:** explicit
- **Presentation binding:** explicit
- **Counts:** gathered=0, arms=0, hands=0, entries=3, active\_evidence=1, open\_gates=0
- **Budget:** 0 recorded acquisition-minutes / 60.0 maximum; exhausted=False

## Current decision
- **Outcome:** reject
- **Decision:** keep fixed beta
- **Rationale:** paired parity-matched medians are near-zero in every cell; no case for changing the default
- **Limitations:** probe fidelity only; production-horizon behavior unmeasured
- **Authority:** `close:3` (explicit)

## Decision summary
- **Headline:** No case for a default change
- **One Liner:** Warmup is near-neutral across contamination cells.
- **Recommendation:** Keep fixed beta=0.95.
- **Carried Forward:** Verify comparator parity before reading comparisons.

## Active evidence
- `evidence:1` — warmup\_probe.json (probe, direct, digest `36d2e1f6f875ad24`)

## Reusable findings
- **Warmup is near-neutral; no case for a default change:** Paired parity-matched medians \(warmup minus fixed\): iid\_sparse -0.0054, iid\_cauchy +0.00325, persistent -0.00093. No cell shows a consequential benefit.
  - Implication: Keep fixed beta=0.95; revisit only with production-horizon measurements.
  - Sources: `evidence:1`

## Validation gaps
- **close\_limitation:** probe fidelity only; production-horizon behavior unmeasured (`close:3`)

## Work not executed
- Fidelity `0` — **unknown:** momentum dynamics reading (cost: 5m)
- Fidelity `1` — **unknown:** deterministic direction-recovery probe (cost: 10m)
- Fidelity `2` — **unknown:** training comparison (cost: 8h)

## Reading order
Read first: `close:3`, `presentation`, `preregistration:1`, `challenge:1`, `evidence:1`

Resolve a stable reference with `investigate context --ref <ref>`. This file is generated; the ledger remains authoritative.
