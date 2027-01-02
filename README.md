# investigate

[![CI](https://github.com/remyxai/investigate/actions/workflows/ci.yml/badge.svg)](https://github.com/remyxai/investigate/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/investigate-cli)](https://pypi.org/project/investigate-cli/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

**Make evidence-backed decisions. Build on what you've learned.**

Investigate is an open-source skill, CLI, and MCP server for investigating
engineering tradeoffs, designing targeted experiments, and capturing
reusable knowledge.

Use it when reading the code or generating a solution isn't enough to know
what actually works.

Build on findings from previous investigations, identify what remains
uncertain, and focus experiments on what you still need to learn.

An investigation should leave the next engineer with less to discover.

```bash
/investigate Can we reduce CI runtime without losing regression coverage?

/investigate Is this optimization faster than a properly tuned baseline?

/investigate Why did our model's reliability regress after this change?
```

Instead of another plausible answer, you get a tested recommendation,
supporting evidence, unresolved questions, and an investigation that
another developer or agent can continue.

**[Explore an investigation](https://remyxai.github.io/investigate/example-investigation.html)**
(no install, no account, runs in your browser)

![Investigation viewer](docs/viewer-screenshot-crop.png)

Every investigation produces an inspectable record of what was tested, what
was learned, what remains uncertain, and why a decision was made.

## When to use it

| Use case | Example question |
|---|---|
| Performance | Is this optimization worth the added complexity? |
| Cost reduction | Can we switch to a cheaper model without losing reliability? |
| Architecture | Which implementation better fits our workload? |
| Debugging | What actually caused this regression? |
| Code review | Does this proposed change justify its maintenance cost? |
| Knowledge reuse | What did we already establish, and does it still apply? |

## Quickstart

Prerequisites: Python 3.10+ and [pipx](https://pipx.pypa.io/).

```bash
pipx install investigate-cli[mcp]
```

That single install covers the CLI, the MCP server, and the skill. Skill
hosts copy the skill into their skills directory; MCP clients register
`investigate-mcp` (per-client setup: [docs/verify-install.md](docs/verify-install.md)).

Skill example (Claude Code):

```bash
git clone https://github.com/remyxai/investigate ~/investigate
mkdir -p ~/.claude/skills
cp -r ~/investigate/skills/investigate ~/.claude/skills/
```

Then invoke `/investigate` in your project with a question worth answering
carefully.

## Any MCP agent

The same install provides an MCP stdio server — same CLI core, same
SQLite ledger, same refusals. Register it in your agent (project scope
keeps it with the repo):

```json
// .mcp.json
{ "mcpServers": { "investigate": { "command": "investigate-mcp" } } }
```

Tools: `investigate_start` (begins an investigation, returns the routing
prediction), `investigate_predict` (known/novel + cost before spending),
`investigate_decide` (pre-register, then lock after a challenge is upheld),
`investigate_challenge` (renders the adversarial review prompt; submit the
verdict bound to the exact design version, or run a configured reviewer
server-side), `investigate_evaluate` (record evidence at F0/F1/F2),
`investigate_close` (close under a pre-committed outcome only),
`investigate_context` (continuation context for any agent),
`investigate_revise` (corrected-evidence brief + bound apply),
`investigate_share` (portable bundle + viewer, local by default).

A cold agent can recover a prior investigation's knowledge through the
context tool alone: `investigate_context` lists the investigation's own
knowledge claims (statement, applicability and exclusion conditions,
evidence sources) in `knowledge_claims` and its reading order, `ref`
resolves `knowledge_claim:<n>` and `observation:<n>` metadata, and
`knowledge_dirs` compiles prior claims from LC exports. Authorization is
**explicit**: a `knowledge_dirs` entry is served only when it is inside
this investigation's workspace or listed in the workspace's
`.investigate/authorized_stores.txt` (one path per line; an entry
authorizes itself and its subtree). A recognizable directory structure —
an `.investigate/` or Learning Contract marker — identifies a candidate
store but is **not** an authorization boundary: unregistered siblings
and symlinked markers are ignored and reported in `knowledge_scan`,
never silently. A scan that finds nothing says so: `knowledge_scan`
carries stores indexed, claims indexed and claims returned, dropped
malformed records are counted, and an all-refused scan states its zeros —
an empty result is never indistinguishable from a skipped scan.
Superseded claims and claims whose every source carries an effective
void are excluded from active reuse (a future-dated invalidation is not
yet in force).

Verify any install in one minute, no agent needed:

```bash
python examples/mcp-walkthrough/walkthrough.py investigate-mcp
```

Per-client registration and in-client checks: [docs/verify-install.md](docs/verify-install.md).

One investigation per working directory — the server operates on the
directory your agent opened it in.

## Explore an existing investigation (zero API cost)

Explore the workflow without spending anything. Import the bundled
synthetic example and inspect it with the CLI:

```bash
mkdir -p ~/investigate-demo && cd ~/investigate-demo

investigate import ~/investigate/examples/warmup-decision/investigation_bundle.json
investigate context --format markdown   # current state, gaps, reading order
investigate context --ref close:3       # the decision, on demand
investigate share                       # local HTML viewer; nothing uploads
# then open the generated investigation.html in your browser
```

No agent or LLM account is required. The example is synthetic; the
workflow, bindings, and supersession machinery are the real thing.

## Knowledge reuse across investigations

Investigations produce portable knowledge. A later investigation can
discover prior findings, assess their applicability, and build on them
rather than rediscovering what's already established.

The [`examples/knowledge-reuse/`](examples/knowledge-reuse/) directory
contains a complete, offline, two-investigation demonstration with real
measurements:

- **Investigation A** measures set vs list membership lookup at n=10,000
  using `timeit` and records a scoped finding with applicability conditions.
- **Investigation B** discovers A's finding through the registry, applies
  it with assessed applicability, then runs a targeted experiment at n=10
  to test where A's scope ends.

Both investigations perform actual measurements — no simulated results.
The combined export passes referential integrity validation.

```bash
# Install with the Learning Contract extra
pip install investigate-cli[lc]

# Run the example (offline, no LLM calls, no credentials)
python3 examples/knowledge-reuse/make_example.py /tmp/reuse_demo

# Explore what B learned from A
cd /tmp/reuse_demo/inv_b && investigate context
```

Knowledge reuse requires the `lc` extra: `pip install investigate-cli[lc]`.
It writes portable records in the
[Learning Contract](https://github.com/remyxai/learning-contract) format.

## Persistent objectives across investigations

Successive investigations answer different questions, but they often serve
the same goal. A workspace-scope **objective** records that goal once —
what "better" means, which metrics define it, and what must not regress —
so each investigation binds to a stable reference instead of re-deciding
what success is.

```bash
# one objective per workspace; digested, versioned, full history kept
investigate objective create --spec objective-spec.json
investigate objective show

# bind a design to an exact objective version (id@version)
investigate decide --submit design.json --objective obj-x@1

# the preferred baseline advances through decisions; the objective does not.
# the decision must resolve exactly (investigation + its close entry); resolution establishes decision identity, not deployment
investigate objective advance-baseline --config "v2 pipeline" \
    --investigation inv-7 --decision close:12 --evidence observation:34

# read-only report: decisions, reuse, unknowns — no ranking, no scores
investigate objective report
```

Four properties are deliberate:

- **Revisions are explicit and fully preserved.** An objective only
  changes via `objective revise`, which records what it supersedes and
  flags whether the change demands reassessing prior decisions — and
  every historical version stays recoverable, so a past decision can be
  reconstructed against the metrics it was actually judged under.
  Bindings name an exact version and digest; a stale or edited
  objective refuses to bind rather than being silently reinterpreted.
- **The baseline is not the objective.** Advancing the preferred
  configuration (A → B → C) is an append-only history of adoption
  decisions resting on resolvable evidence. A resolved decision
  (`decision_resolved`) establishes decision identity — that the close
  exists and its design bound this objective — not deployment; actual
  adoption stays operator-reported unless separately evidenced.
- **Reuse is measured in evidence levels, not mentions.** A finding
  being available, being consulted (a structured `prior_findings`
  reference in a design, investigation-qualified so independent
  acquisitions of the same content keep their distinct provenance),
  being applied (an application record with an applicability
  assessment), being reported as influential, and demonstrably changing
  an outcome are separate events — text mentions, bare hashes and
  colliding local entry ids prove nothing.
- **Unknown is not negative.** The report separates what was
  recommended, what was actually adopted, and what was observed after
  adoption — and a post-adoption observation only counts when it
  explicitly links the decision it measures. Missing evidence is
  unknown; incomparable measurements are listed, never ranked.

## How it works

```text
Engineering question
        ↓
Competing hypotheses
        ↓
Cheapest informative experiments
        ↓
Evidence-backed decision
        ↓
Reusable investigation
        ↓
Better-informed next decision
```

The methodology combines pre-registration, adversarial baseline challenges,
budget ceilings, and pre-committed stopping rules. It is described in
[`skills/investigate/SKILL.md`](skills/investigate/SKILL.md) and the method
cards in [`skills/investigate/methods/`](skills/investigate/methods/).

## Continue, revise, and share investigations

```bash
investigate context                         # deterministic JSON continuation state
investigate context --format markdown --out HANDOFF.md
investigate context --ref close:12          # safe detail on demand
investigate revise --evidence results.json  # correction brief: what is affected
# then run the exact --apply command the brief prints (validated, atomic)
```

`HANDOFF.md` is generated from the ledger, never authoritative state of its
own. Context output is metadata-only: evidence bodies, transcripts, commands,
absolute paths, and credentials are omitted. When evidence changes, the
ledger flags stale presentations and records supersession.

### What a close rests on

A close records its evidence accounting across **all** record kinds —
ingested evidence files, active observations, receipts — because a
measurement-shaped investigation may have no evidence files at all.
Existence is not sufficiency: the basis separates records the conclusion
**cites** (`--evidence-refs observation:16 receipt:25 ...`) from records
that merely exist. Citing a voided or superseded record refuses; the
cited set participates in close identity (a different citation is a
different close, not an idempotent retry); and a confirmed/refuted
outcome that cites nothing carries an explicit warning that the label
asserts a finding nothing recorded. Citation names records — it does not
establish that they satisfy the registered evidentiary requirements, so
each citation travels with the cited record's design binding (for an
observation, resolved through the execution that produced it), validity
conditions and applicability, with explicit nulls where a record
legitimately lacks a field: a visible gap, not a silent blank.

## Verifying a design digest

Every challenge binding cites the sha256 of the exact design version it
reviewed. The recipe is published, not implicit:

> sha256 over the UTF-8 encoding of the **ledger-stored** pre-registration
> document, serialized as compact JSON —
> `json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`.
> Server-injected bookkeeping keys (`_provenance`, `_amendment_note`) are
> **included**: they are part of the stored document the binding was computed
> over. The on-disk authoring file is **not** the hashed object.

```bash
investigate context                     # investigation.design_digest carries it
investigate verify-binding 4 3766e852…  # out-of-band check, exit 0/3
```

One shared canonicalization function computes every digest (submit, render,
context, verification), stale bindings are refused at verdict submission,
and historical digests keep verifying forever against the rows they named —
amending a design never rots the artifacts bound to its earlier versions.

## Resource budgets

An investigation can pre-register ceilings for the resources it consumes —
subagents, dollars, wall-hours, challenge rounds — and charge every use
against them. Accounting is deterministic: each charge is one append-only
ledger row, a resource's state is pure arithmetic over those rows, and
nothing is inferred or learned about how the budget "should" be spent.

```bash
investigate budget set subagents 6 --note "prereg v4"   # hard ceiling
investigate budget estimate wall_hours 8                # planning number
investigate budget charge subagents 1 --note "challenge v2 reviewer"
investigate budget status
```

A pre-registered ceiling is either **enforced** or **explicitly amended
before it is exceeded** — there is no third path. The charge that would
cross the ceiling refuses and prints the amendment command:

```text
refused: charging 1 to subagents would exceed the pre-registered ceiling
(6 charged + 1 > 6). A ceiling is either enforced or amended BEFORE it is
exceeded: investigate budget amend subagents 7 --reason ...
--authorized-by <human-or-orchestrator>
```

The distinctions that keep this honest:

- **Hard ceiling vs estimate.** `set`/`amend` refuse charges past them;
  `estimate` never refuses anything — it records what you expected beside
  what actually happened, and `status` shows the drift.
- **Amendment is an explicit, *authorized* act.** Changing a ceiling
  requires `--reason` **and** `--authorized-by` naming the human or
  controlling orchestrator taking responsibility for the increase.
  Without an authorizing party the amendment is recorded as a pending
  **proposal** that changes nothing: the ceiling stays enforced, and the
  next refusal names the proposal. *A reason is intent, not authority* —
  an agent cannot grant itself a larger budget merely by writing one.
  `authorized_by` is an attestation recorded in the ledger, not a
  credential check; the trust boundary is operational (see limitations).
  Amendments append rather than overwrite and cannot go below what is
  already charged — history cannot be un-spent.
- **Charges need attribution.** A charge without a note saying what
  consumed it refuses; accounting without attribution is not accounting.
- **No ceiling, no promise.** Charging a resource that never had a ceiling
  is bookkeeping (returned with `enforced: false`) — the refusal only
  guards a promise you actually made.
- **The close records the envelope.** When a budgeted investigation closes,
  the close row embeds every resource's ceiling, charges, authorized
  amendments AND pending proposals, so the conclusion, its authorized
  cost and any unauthorized asks are read together.
- **Enforcement is sequential.** Accounting is deterministic arithmetic
  over append-only rows and holds exactly when charges pass through one
  controlling orchestrator; concurrent chargers can each observe room
  under a ceiling and collectively exceed it. Atomic check-and-reserve is
  the known follow-up — until then, keep charging single-threaded.

```bash
investigate share                 # local artifacts only; nothing uploads
investigate share --publish-gist  # additionally upload a gist (unlisted,
                                  # not access-controlled)
```

## Why Investigate?

| Ordinary coding-agent workflow | Investigate |
|---|---|
| Proposes a solution | Investigates competing alternatives |
| Runs tests as needed | Defines what evidence would resolve the question |
| Produces a conversation | Produces a portable investigation |
| Relies on previous session context | Provides explicit evidence and continuation context |
| Revisits findings manually | Tracks evidence corrections and superseded decisions |

These are differences in workflow design, not claims that Investigate
consistently outperforms ordinary agents.

## Project status

Investigate is in public alpha.

The methodology is designed to improve engineering decisions through
targeted evidence acquisition and reuse of prior findings. We welcome
feedback on where it helps, where simpler workflows are sufficient, and
where it introduces unnecessary overhead.

See [known limitations](docs/limitations.md), [reproducible examples](examples/),
and [contribution guidelines](CONTRIBUTING.md).

## Contributing, security, license

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to run tests and contribute.
Security issues: see [SECURITY.md](SECURITY.md).
MIT license.
