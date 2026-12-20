# Agents page (archived 2026-12-20, T-DIR-9a)

- `AgentsPage.tsx` (registry, revisions, team versions; it also showed on Overview) and `agents.css`.
- Why: the human's rule is "do not delete but archive the old code and things we no longer will need, same with the tests"
  (`docs/DIRECTION.md`, "What is archived"). Replaced by the session screen with the chat mirror and the board.
- Tests: `tests/archive/agents-page.test.tsx` (its second test drives `App` through Overview and will need updating on restore).
- Still used elsewhere: `src/validation/badge` (imported here, stays).
- Restoring is a normal ticket (see `../README.md`).
