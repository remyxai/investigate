# Verify your investigate MCP install

One page, four clients. The server is the same binary everywhere
(`investigate-mcp`, from `pipx install investigate-cli[mcp]`); only the
registration differs.

## Step 0: verify the server itself (before any client)

```bash
command -v investigate-mcp          # resolves to your pipx bin
python examples/mcp-walkthrough/walkthrough.py investigate-mcp
```

The walkthrough drives the real server over stdio with the stdlib alone and
runs the full lifecycle in `walkthrough-demo/`. If it prints
`OK: full lifecycle over MCP`, the server is good and any client problem is
registration, not the server.

## Claude Code

Project scope (committed with the repo; the whole team gets it):

```json
// .mcp.json at the project root
{ "mcpServers": { "investigate": { "command": "investigate-mcp" } } }
```

User scope (all projects):

```bash
claude mcp add --scope user investigate -- investigate-mcp
```

Headless `claude -p` discovers user-scoped servers from 2.1.348 onward.
Pre-approve the tools for unattended runs:

```bash
claude -p "your prompt" --allowedTools "mcp__investigate__*"
```

Verified 2026-12-16 on 2.1.348: full lifecycle ran headless with this setup.

## Cursor

`.cursor/mcp.json` at the project root, same shape as `.mcp.json` above, or
Settings -> MCP -> Add server. Reload from the MCP settings panel after
editing.

## Windsurf

`~/.codeium/windsurf/mcp_config.json`, same shape; then Refresh in the MCP
panel.

## Codex

`~/.codex/config.toml`:

```toml
[mcp_servers.investigate]
command = "investigate-mcp"
```

## Verify inside the client

Paste these, in order:

1. "Use investigate_predict on: Should we add response caching to cut p95
   latency?" — expect `performance_optimization`, fidelity 1, est. $5.
2. "Start an investigation with investigate_start for that question, then
   walk the lifecycle: decide with a design that has an adversarial baseline,
   budget, ladder and stopping rule; run the challenge (review the prompt the
   tool returns); lock; evaluate one piece of F0 evidence; close under an
   outcome from the stopping rule; then share."

What good looks like:

- nine `investigate_*` tools listed;
- routing answers before spending (`investigate_predict`);
- refusals behave: closing under an unregistered outcome is refused, sharing
  before a locked design is refused;
- the share tool writes `investigation_bundle.json` and a viewer HTML locally
  and uploads nothing unless you pass `publish: true`.

If the tools do not appear, re-check Step 0 first: a client-side failure is
almost always a PATH or registration-JSON problem, not a server problem.
