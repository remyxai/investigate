# Crash-resume state

Externalize state to the artifact: PROGRESS/phase files in the worktree, the
ledger in the investigation root, receipts beside evidence. Five platform
failures (connection drops, rate limits, usage caps, session exits) caused
zero lost work under this pattern. `investigate resume` reconstructs from the
ledger; hands re-orient from worktree state.
