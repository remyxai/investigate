# Verify your investigate MCP install

The server is the same binary everywhere (`investigate-mcp`, from
`pipx install investigate-cli[mcp]`). Registration differs per client; the
checks after it do not.

## Step 0: verify the server itself (before any client)

```bash
command -v investigate-mcp          # resolves to your pipx bin
python examples/mcp-walkthrough/walkthrough.py investigate-mcp
```

The walkthrough drives the real server over stdio with the stdlib alone and
runs the full lifecycle in `walkthrough-demo/`. If it prints
`OK: full lifecycle over MCP`, the server is good and any client problem is
registration, not the server.

## Register

Most clients read the same JSON block:

```json
{ "mcpServers": { "investigate": { "command": "investigate-mcp" } } }
```

| Client | Where the block goes |
| --- | --- |
| Claude Code | `.mcp.json` at the project root, or `claude mcp add --scope user investigate -- investigate-mcp` |
| Codex | TOML instead of JSON: `[mcp_servers.investigate]` with `command = "investigate-mcp"` in `~/.codex/config.toml` |
| Gemini CLI | `.gemini/settings.json` at the project root (same JSON block) |
| Grok Build (formerly Cursor) | `grok mcp add investigate -- investigate-mcp`, or `.grok/settings.json` (same JSON block), or `/mcps` |
| Windsurf | `mcp_config.json` in the Windsurf/Codeium config directory |

Reload the client's MCP panel after editing.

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

## Verification status

Verified rows reflect runs on this repo's setup. If you verify a row on
yours, open a PR that updates this table — that is the intended way this
matrix stays honest.

| Client | Status |
| --- | --- |
| Claude Code | Verified 2026-12-16 (2.1.348): full lifecycle headless via `--allowedTools "mcp__investigate__*"` |
| Codex CLI | Verified 2026-12-16 (0.178.0): full lifecycle headless via `codex exec --dangerously-bypass-approvals-and-sandbox`. Without the bypass, exec denies MCP tool calls under every approval mechanism (per-server `approval_mode` included); the flag is documented for externally-sandboxed environments only. |
| Gemini CLI | Verified 2026-12-16 (0.74.0): full lifecycle headless with `--allowed-mcp-server-names investigate --approval-mode auto_edit`, `GEMINI_API_KEY` set, `GEMINI_CLI_TRUST_WORKSPACE=true`. Without `--allowed-mcp-server-names` the server connects but its tools are never declared to the model. |
| Grok Build (formerly Cursor, renamed 2026-11-30) | Registration verified 2026-12-16 (Grok 2.0.21): `grok mcp add` + `grok mcp list` + `grok inspect` discover the server auth-free, and Grok Build auto-imports Claude Code registrations (ours was found in `~/.claude.json`). Model-driven tool calls are the only untested link: sign-in requires SuperGrok / X Premium Plus or card-funded credits. The checklist above is the verification pass for a subscriber. |
| Windsurf | Registered, unverified. |

## Unattended runs

Headless flags differ per client.

```bash
# Claude Code 2.1.348, verified 2026-12-16 (full lifecycle):
claude -p "your prompt" --allowedTools "mcp__investigate__*"

# Gemini CLI 0.74.0, verified 2026-12-16 (full lifecycle):
GEMINI_CLI_TRUST_WORKSPACE=true gemini --allowed-mcp-server-names investigate \
  --approval-mode auto_edit -p "your prompt"   # with GEMINI_API_KEY set
```

```bash
# Codex CLI 0.178.0, verified 2026-12-16 (full lifecycle).
# exec denies MCP tool calls without the bypass; use it only in an
# externally-sandboxed environment (container, CI runner, throwaway VM):
codex exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox \
  "your prompt"
```

If the tools do not appear, re-check Step 0 first: a client-side failure is
almost always a PATH or registration-JSON problem, not a server problem.
