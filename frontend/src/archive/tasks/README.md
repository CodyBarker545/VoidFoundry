# Tasks page (archived 2026-12-20, T-DIR-9a): menu entry only

The Tasks menu entry is gone, but no code moved: `TasksPage` lives in `src/Execution.tsx`, which the Changes page still uses.
A Changes card shows "Review and merge on Tasks" for proposed or blocked runs, and that opens `TasksPage` with the run
(`App.tsx` keeps the `Tasks` route for that link only). Moving it would break that live path, so it stays until the Changes page
has its own run review. `TasksPage` tests stay in `tests/execution.test.tsx` and `tests/demo-findings.test.tsx`.
Why: the human's rule is "do not delete but archive the old code and things we no longer will need, same with the tests"
(`docs/DIRECTION.md`); archive only what nothing live uses. Replaced by the session screen with the chat mirror and the board.
