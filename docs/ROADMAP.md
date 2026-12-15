# Roadmap

**Superseded.** The authoritative platform roadmap is [MILESTONE.md](MILESTONE.md), with specifications in [milestones/](milestones/). Verification evidence is in [IMPLEMENTATION.md](IMPLEMENTATION.md). The original Phase 2 proposal follows for historical context. Its items map as follows: 1 → A and F (provider verification), 2 → C and G (workspaces, worker isolation), 3 → B, C and B.5 (bound approvals, knowledge), 4 → C and D (human-dispatched task, validation, review). Its deferrals (autonomous scheduling, model evaluation, asset previews, MCP execution) are now scheduled in C, F and E.

Phase 1 ends at local inspection, provider contracts and mock diagnostics.

## Phase 2 proposal requiring approval

1. Authenticate Claude manually. Approve one bounded smoke per provider, then verify continuation against an owned session and capture sanitized schema fixtures.
2. Establish an isolated worker outside all managed repositories with explicit read grants and no inherited tools. Exercise escape, cancellation and crash recovery tests on disposable data.
3. Bind approvals to task, project, session, configuration and revision. Add event replay, redaction and a read-only knowledge browser for the game.
4. Add one human-dispatched task in a disposable worktree with deterministic validation and independent review. Require explicit acceptance before any transfer to the game.

Defer autonomous scheduling, model evaluation, asset previews and MCP execution. Godot gameplay stays external.
