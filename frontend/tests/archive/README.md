# Archived frontend tests (2026-12-20, T-DIR-9a)

Tests of the retired pages, moved with `git mv` and kept, not run: `vite.config.ts` excludes `tests/archive/**` from Vitest and
`tsconfig.json` excludes it from the type check. Imports point at `src/archive/...` or the live files.
Why: the human's rule, "do not delete but archive the old code and things we no longer will need, same with the tests"
(`docs/DIRECTION.md`). Replaced by the session screen with the chat mirror and the board.

| File | Was |
| --- | --- |
| `chat.test.tsx` | Main Chat (its Markdown test lives on as `tests/markdown.test.tsx`) |
| `plan-assignment.test.tsx` | Plan assignment in Main Chat |
| `workflow-picker.test.tsx` | Workflow picker in Main Chat |
| `agents-page.test.tsx` | Agents page and Overview registry |
| `app-older-pages.test.tsx` | Snapshot of `app.test.tsx` before this change (Overview, registry, Main Chat project switching) |

Restoring a page is a normal ticket: move its tests back and fix the `../../src` paths.
