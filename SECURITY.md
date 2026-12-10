# Security Policy

## Threat model (concise)

Investigate is a local-first CLI that stores investigation records in a SQLite
ledger, embeds evidence payloads in exported JSON bundles, renders a
self-contained HTML viewer, and dispatches headless coding agents against arm
directories. The assets at stake are: the integrity of recorded engineering
knowledge, the secrecy of anything inadvertently captured in records, and the
containment of agent execution.

| Threat | Vector | Mitigation | Residual risk |
|---|---|---|---|
| Prompt injection via evidence | Evidence payloads and proposal documents are untrusted prose later read by headless agents | Agents run with scoped tools in arm directories; phase-1 gate answers from retained evidence before execution; traces retained for audit | Behavioral, not OS-level; a malicious payload can still influence an agent that reads it — do not ingest untrusted evidence into investigations whose agents hold credentials |
| Stored-script injection in bundles | A bundle viewer that renders stored text as HTML could execute embedded script | Viewer escapes rendered content; bundles are JSON; no stored-script execution path | Viewer is frozen; treat viewer changes as security-relevant |
| Tampered or path-traversing bundles on import | Imported manifests, arm names, evidence paths | Manifest digest verification; arm and evidence paths resolved and required to stay inside the target root; unsafe imports leave no partial state | Verify digests out of band when receiving bundles from third parties |
| Secret leakage into records, projections, exports, handoffs | Notes, evidence filenames, prose fields | `clean_text` redacts secret assignments, token-shaped values, and absolute paths; projections are metadata-only (no evidence bodies); stable-ref resolution is deny-by-default | Redaction is pattern-based; review exports before publishing anywhere public |
| Stale or misbound knowledge presented as current | Revised closes, corrected evidence, challenges attached to the wrong design | Close supersession; presentation staleness bindings (`stale_close`, `stale_evidence`); challenge submissions must bind to the exact reviewed pre-registration digest; citation classification flags partial grounding | Detection is not repair; stale records remain visible as history |
| Ledger tampering | Direct SQLite edits | Ledger is append-mostly; exports carry content digests; `investigate verify` re-checks recorded digests | A determined local attacker with write access can edit anything; treat the export digest chain as the integrity anchor |

## Reporting

Security issues: open a private security advisory on this repository, or
contact the maintainers directly. Do not open public issues for
vulnerabilities.
