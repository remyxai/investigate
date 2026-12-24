# investigate

**Turn engineering questions into evidence-backed decisions — and a knowledge base that compounds.**

Investigate is an open-source skill, local-first CLI, and MCP server that
helps your coding agent systematically investigate engineering tradeoffs and
run targeted experiments. Every investigation is captured as structured,
reusable knowledge — what was tested, what was established, what remains
uncertain, and why the decision was made — so the next developer or agent
can build on it instead of rediscovering the answer. It works with any MCP
agent.

Use it when reading the code or generating a solution isn't enough to know
what actually works — or when the answer may already exist in work you have
already done.

```bash
/investigate Can we reduce CI runtime without losing regression coverage?

/investigate Is this optimization faster than a properly tuned baseline?

/investigate Why did our model's reliability regress after this change?
```

Instead of another plausible answer, you get a tested recommendation,
supporting evidence, unresolved questions, and an investigation that another
developer or agent can continue.

**[Explore an investigation](https://remyxai.github.io/investigate/example-investigation.html)**
(no install, no account, runs in your browser)

![Investigation viewer](docs/viewer-screenshot-crop.png)

Every investigation produces an inspectable record of what was tested, what
was learned, what remains uncertain, and why a decision was made. The
screenshot is a crop; the link above is the complete interactive viewer, and
[the example](examples/warmup-decision/) is importable.

## When to use it

| Use case | Example question |
|---|---|
| Performance | Is this optimization worth the added complexity? |
| Cost reduction | Can we switch to a cheaper model without losing reliability? |
| Architecture | Which implementation better fits our workload? |
| Debugging | What actually caused this regression? |
| Code review | Does this proposed change justify its maintenance cost? |
| Experiment selection | Which tests do we actually need to run? |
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

The same methodology is also an MCP stdio server — same CLI core, same
SQLite ledger, same refusals:

```bash
pipx install investigate-cli[mcp]
```

Register it in your agent (project scope keeps it with the repo):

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
ledger flags stale presentations and records supersession. The flagging is
explicit, the revision is yours to make, and corrected knowledge never
silently overwrites history. Budget ceilings govern recorded execution and
acquisition, not every possible side activity of an agent.

```bash
investigate share                 # local artifacts only; nothing uploads
investigate share --publish-gist  # additionally upload a gist (unlisted,
                                  # not access-controlled)
```

## Knowledge that outlives the investigation

Findings do not stay trapped in one investigation. Record them explicitly,
with the scope and provenance that make them safe to reuse:

```bash
investigate observe 3 --property sequential_coverage \
  --conditions "cli suite, python 3.10" --instrument "pytest timing" \
  --scope "this suite on this runner"
investigate claim "Flock-based dispatch prevents duplicate work" \
  --type mechanism --sources execution:2 --scope "single-writer workflows"
investigate apply --claim claim:1 --decision d1 --applicability applicable \
  --rationale "same reservation pattern" --influenced "chose flock over polling" \
  --revalidation "any change to the dispatch path"
investigate registry --query "which reservation pattern resolved this?"
investigate export-lc --dest ./learning_contract/   # portable Learning Contract store
investigate episodes --jsonl episodes.jsonl         # append-only learning record
```

Observations carry provenance and scope, claims cite their supporting
evidence, and `apply` records that a prior finding influenced a decision —
including what would warrant re-assessing it later. `registry` indexes
exported stores so a new investigation can find relevant prior knowledge,
and `export-lc` writes the record as a
[Learning Contract](https://github.com/remyxai/learning-contract) store
(install with `investigate-cli[lc]`).

## Why Investigate?

| Ordinary coding-agent workflow | Investigate |
|---|---|
| Proposes a solution | Investigates competing alternatives |
| Runs tests as needed | Defines what evidence would resolve the question |
| Produces a conversation | Produces a portable investigation |
| Relies on previous session context | Provides explicit evidence and continuation context |
| Revisits findings manually | Tracks evidence corrections and superseded decisions |

These are differences in workflow design, not claims that Investigate
consistently outperforms ordinary agents; see the research notes below.

## Built through experimentation

We use Investigate to investigate its own design. Our experiments have
explored reducing agent execution costs, avoiding unnecessary experiments,
transferring findings across agent sessions, and maintaining knowledge as
evidence changes. We are actively comparing Investigate against strong
conventional workflows, well-maintained Markdown and native coding-agent
capabilities included, and are interested in where structured investigation
provides measurable value and where simpler approaches are sufficient.

Investigate is in public alpha. See [known limitations](docs/limitations.md)
and [security considerations](SECURITY.md).

## Contributing, security, license

**Feel free to open an issue describing a challenging
engineering decision you're working through**. 
Security issues: see [SECURITY.md](SECURITY.md). 
MIT license.
