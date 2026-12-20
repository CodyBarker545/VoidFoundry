# Main Chat (archived 2026-12-20, T-DIR-9a)

- `Chat.tsx`, `chat.css` (every rule is scoped under `.chat`), `WorkflowPicker.tsx` (from `src/chat/`), `Assignment.tsx` (from `src/plan/`).
- Why: the human's rule is "do not delete but archive the old code and things we no longer will need, same with the tests"
  (`docs/DIRECTION.md`, "What is archived"). Replaced by the session screen with the chat mirror and the board.
- Tests: `tests/archive/chat.test.tsx`, `plan-assignment.test.tsx`, `workflow-picker.test.tsx`. The Markdown-injection test that sat
  in `chat.test.tsx` tests the live `Markdown` and was kept as `tests/markdown.test.tsx`.
- Still used by this page and left in place: `Workbench`, `Markdown`, `PlanActivity` (in `src/Execution.tsx`).
- Restoring is a normal ticket (see `../README.md`). The backend chat routes are untouched.
