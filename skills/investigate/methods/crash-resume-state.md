# Crash-resume state

Externalize authoritative state to the investigation ledger and keep receipts
beside evidence. Five platform failures (connection drops, rate limits, usage
caps, session exits) caused zero lost work under this pattern.

A fresh agent starts with:

```bash
investigate context
```

Read the compact current decision and `read_first` references before opening
bulk evidence. Resolve a record only when needed with
`investigate context --ref <stable-ref>`; use `read_on_demand` for the remaining
history. `investigate resume` retains the short lifecycle/status view for older
workflows, but `context` is the continuation contract.

For tools that need a conventional entry file, generate one explicitly:

```bash
investigate context --format markdown --out HANDOFF.md
```

`HANDOFF.md` is a projection, not a second state store. Its first line identifies
the ledger revision and source digest. Regenerate it after any evidence, gate,
presentation, or close change. Never paste transcripts, raw evidence, commands,
stdout, credentials, or machine-local paths into the handoff; retrieve allowed
metadata through stable references instead.
