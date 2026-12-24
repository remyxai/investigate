# Knowledge reuse example

Two investigations with real measurements, demonstrating knowledge
capture, export, discovery, application, and extension.

## What it demonstrates

**Investigation A — Set vs list lookup at n=10,000**: runs a real
`timeit` benchmark measuring set and list membership lookup. Records
the actual measurements as observations and exports a scoped finding
to a portable Learning Contract store.

**Investigation B — Does A's finding hold at n=10?**: discovers A's
finding through the local registry, assesses its applicability at
small collection sizes, records the application decision, then runs
a targeted experiment at n=10. The combined export includes both
investigations with traceable cross-references.

Both investigations perform actual measurements — no simulated or
historical results.

## Running it

```bash
pip install -e ".[lc]"
python3 examples/knowledge-reuse/make_example.py /tmp/knowledge_reuse_demo
```

No LLM calls, no network, no credentials. The `lc` extra (the
[Learning Contract](https://github.com/remyxai/learning-contract)
package) is required for cross-investigation knowledge reuse.

## What to look for

1. A's claim includes scope and exclusions — the finding applies at
   large n but explicitly excludes small n.
2. B discovers A's finding via the registry before designing its experiment.
3. B applies A's claim as `uncertain` (A's exclusions note small n is
   untested) and records what it influenced: focusing on the small-n
   boundary rather than re-measuring at large n.
4. B's experiment produces a complementary finding at small n.
5. The combined LC store passes referential integrity validation.

## Limitations

The experimental designs are predetermined — both investigations use
a fixed pre-registration rather than selecting experiments based on
what was discovered. The example demonstrates how measured knowledge
can be preserved, discovered and applied across investigations. It
does not demonstrate autonomous experiment selection.

## Output

```
/tmp/knowledge_reuse_demo/
  inv_a/      Investigation A's ledger (real timeit measurements)
  inv_b/      Investigation B's ledger (informed by A, real measurements)
  lc_a/       A's Learning Contract export
  lc_b/       B's combined export (includes A's records)
```

## Exploring

```bash
cd /tmp/knowledge_reuse_demo/inv_a && investigate context
cd /tmp/knowledge_reuse_demo/inv_b && investigate context
```
