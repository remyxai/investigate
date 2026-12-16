---
name: Client verification report
about: Report a run of the investigate MCP checklist on a client we haven't verified
title: "[verify] <client> <version>"
labels: verification
---

Results of running the checklist from `docs/verify-install.md` on your setup.
Checked rows in that file's status table get updated from reports like this.

**Client and version:** e.g. Grok Build 2.0, Windsurf 2.1

**Registration method:** which file/panel, exactly what you put in it

**Checklist results:**

- [ ] Nine `investigate_*` tools listed
- [ ] `investigate_predict` returns `performance_optimization`, fidelity 1, est. $5
- [ ] Full lifecycle ran (start, decide, challenge, lock, evaluate, close, share)
- [ ] Refusals behave: unregistered close outcome refused, share before lock refused

**Anything that did not match the docs:** (registration quirks, flags, wording)

**Environment:** OS, install method (`pipx install investigate-cli[mcp]` or other)
