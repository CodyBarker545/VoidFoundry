# Repository standards

Claude and Codex both read this file. It holds the project rules every agent shares and says where every other rule lives.

Work in the independent D:\SoftwareEng\VoidFoundry Git root. Verify the root before writing or staging. Use the sibling VoidFoundryWorkspaces for temporary runs. Managed projects are separate repositories. Do not change them without explicit authorization.

Use typed contracts, small reviewable modules and migration revisions. Keep CLI specifics inside providers. Changes to capabilities require installed help evidence and failure tests. No provider output may select executables, approve work, extend scope or skip validation. Read docs/SECURITY.md. docs/AGENT_STANDARDS.md defines what VoidFoundry's own agents may do (product contracts).

Write and run tests as docs/TESTING.md says. Use synthetic fixtures and disposable repositories. Never invoke a model, upload files, add API billing, publish, commit or merge without explicit authorization. Never print credentials, raw CLI streams or environments. Document decisions, behavior changes and verification gaps.

**Product direction (2026-12-19):** Void Foundry is a viewer and control surface around real Claude Code and Codex sessions: one screen with projects and sessions, the session chat mirrored exactly, and a whiteboard of what the session produced. Read docs/DIRECTION.md before any product work. Old features and their tests are archived, never deleted (docs/DIRECTION.md, "Archiving"). Anything under an `archive/` folder (`frontend/src/archive`, `frontend/tests/archive`, `backend/app/archive`, `backend/tests/archive`) is retired: do not edit it, import from it, copy it into live code, run its tests or restore it, unless the human asks for that in their own words.

For milestone work read docs/MILESTONE.md, then only the relevant docs/milestones/MILESTONE_*.md and the documents it lists as prerequisites. Record verification in docs/IMPLEMENTATION.md.

## Where rules live

Each rule has one home. To change a rule, change it there; don't restate it in another file.

| Rules | Home |
|---|---|
| Shared project rules (this file) | AGENTS.md |
| Security, authority, managed projects | docs/SECURITY.md |
| How to design, write and run tests; fixtures; tiers | docs/TESTING.md ("Writing tests") |
| What VoidFoundry's own agents may do | docs/AGENT_STANDARDS.md |
| Orchestration (either Claude Code or Codex can lead): tickets, briefs, parallel builders, dispatch, reviews, gates, merging | docs/ORCHESTRATOR.md |
| Role responsibilities (Claude and Codex follow the same files) | `.claude/agents/`: `backend-builder.md`, `frontend-builder.md`, `test-engineer.md`, `reviewer.md`; `explorer.md` is a search helper |
| Product direction (what Foundry is for), archiving | docs/DIRECTION.md |
| What to build, what was built, the ticket board | docs/MILESTONE.md, docs/IMPLEMENTATION.md, docs/TICKETS.md |
