# Security Policy

## Threat model (concise)

Investigate is a local-first CLI that stores investigation records in a SQLite
ledger, embeds evidence payloads in exported JSON bundles, renders a
self-contained HTML viewer, and dispatches headless coding agents against arm
directories. The assets at stake are: the integrity of recorded engineering
knowledge, the secrecy of anything inadvertently captured in records, and the
containment of agent execution.

Mitigation status legend: **tested** = exercised by an automated check;
**implemented** = present in code, not yet covered by a fixture;
**outstanding** = known gap, tracked as a release requirement.

| Threat | Vector | Mitigation | Status | Residual risk |
|---|---|---|---|---|
| Stored-script injection in the shared viewer | Untrusted bundle text embedded in HTML could break out of a `<script>` element | Bundle embedded as a JSON-escaped string literal with every `<` escaped (`<`) and restored via `JSON.parse`; CI exercises generation + embedded-bundle recovery with a hostile `</script>` payload | tested | Viewer template itself is frozen; treat viewer changes as security-relevant |
| Prompt injection via evidence | Evidence payloads and proposal documents are untrusted prose later read by headless agents | Agents run with scoped tools in arm directories; phase-1 gate answers from retained evidence before execution; traces retained for audit | implemented | Behavioral, not OS-level; a malicious payload can still influence an agent that reads it — do not ingest untrusted evidence into investigations whose agents hold credentials |
| Tampered or path-traversing bundles on import | Imported manifests, arm names, evidence paths | Manifest digest verification **when a manifest digest is present** (bundles without one are not digest-checked); arm and evidence paths resolved and required to stay inside the target root; unsafe imports leave no partial state | implemented | Digest verification is conditional on the sender including a manifest; verify digests out of band when receiving bundles from third parties |
| Secret leakage into records, projections, exports, handoffs | Notes, evidence filenames, prose fields | `clean_text` redacts secret assignments, token-shaped values, and absolute paths; projections are metadata-only (no evidence bodies); stable-ref resolution is deny-by-default | implemented | Redaction is pattern-based; review exports before publishing anywhere public |
| Stale or misbound knowledge presented as current | Revised closes, corrected evidence, challenges attached to the wrong design | Close supersession; presentation staleness bindings (`stale_close`, `stale_evidence`); challenge submissions must bind to the exact reviewed pre-registration digest; citation classification flags partial grounding | implemented | Detection is not repair; stale records remain visible as history |
| Ledger tampering | Direct SQLite edits | Ledger is append-mostly; exports carry content digests; `investigate verify` re-checks recorded consistency (recorded digests vs payloads, bundle structure) | implemented | `verify` performs specific consistency checks, not comprehensive tamper detection; a determined local attacker with write access can edit anything — treat the export digest chain as the integrity anchor |

## Status: public alpha

The repository history has been audited (credentials, customer names,
internal references) before becoming public. Automated fixtures cover the
viewer embedding boundary (hostile `</script>` payload containment and
bundle recovery), the local-only share default, tampered-manifest refusal,
hostile import paths, redaction shapes (assignment, token, path, control
characters — the fixture suite caught and fixed an `sk_`-underscore gap),
and manifest-absent import disclosure (accepted, with the unverified-contents
warning never silent).

## Supply chain

- Runtime dependencies: **none** (the CLI is stdlib-only; PyYAML is
  test-only, as is pytest).
- The wheel built by CI installs from this repository's locked source; no
  post-install scripts, no network calls at runtime.
- The viewer is a self-contained static HTML file shipped as package data;
  it loads no external resources.

## Reporting

Security issues: open a private security advisory on this repository, or
contact the maintainers directly. Do not open public issues for
vulnerabilities.
