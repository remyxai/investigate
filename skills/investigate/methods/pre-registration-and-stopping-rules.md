# Pre-registration and stopping rules

Commit the decision rule before the evidence exists. The stopping rule has
>=2 outcome rows including an explicit "inconclusive" row whose decision
routes somewhere concrete. Close only under a registered outcome — closing
under an unregistered outcome is how scope creeps in. An experiment that
disproves your design is a successful experiment.

## The decision space must include rejection

Frame outcomes for the maintainer/owner who has to act, not the contributor
who wants the change. At minimum:

- distinct capability established → recommend inclusion
- advantage under narrow conditions → consider inclusion with explicit tradeoffs
- existing composition achieves equivalent benefit → prefer existing capabilities
- insufficient evidence → defer and identify what would change the decision

An investigation that can only ever improve the justification for an already
planned PR is advocacy with extra steps. The pre-registration is the
instrument for resisting unnecessary complexity only if "prefer what already
exists" is a pre-committed, reachable outcome — as it proved in the ROOT
investigation (route R3: a tuned one-line elementwise clip made the proposed
optimizer op redundant; closed no-advantage at 0.7 wall-minutes of probe
cost).
