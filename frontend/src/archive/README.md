# Archived frontend (2026-12-20, T-DIR-9a)

These pages were retired by the direction in `docs/DIRECTION.md`. The human's rule: "do not delete but archive the old
code and things we no longer will need, same with the tests." So nothing here was deleted; each file was moved with
`git mv` (history follows) and is kept for reference.

**What replaced them:** the session screen (the chat mirror on the left, the board behind it). Sessions, Projects and Settings
are the menu now; Validation and Analytics are views inside Settings. Changes, Tasks (`Execution.tsx`) and Knowledge are
hidden, not archived (2026-12-21): their components and tests stay in place, with no menu entry or route.

**Status of this folder**
- Excluded from the type check (`tsconfig.json` `exclude`), from Vitest (`vite.config.ts` `test.exclude`) and from the
  bundle (nothing imports it). Imports inside still point at the live files they used, so they stay accurate while those exist.
- Restoring a page is a normal ticket: move the folder back, re-add the route and menu entry in `src/App.tsx`, move its tests
  back from `tests/archive/`, and run the checks. Backend routes for all of these stay registered.

| Folder | Page | Notes |
| --- | --- | --- |
| `main-chat/` | Main Chat | The conversation, plan and workflow-picker page. |
| `agents/` | Agents (and the registry on Overview) | Agent registry, revisions and team versions. |
| `overview/` | Overview | Hero card, provider cards, agent registry (a component rebuilt from what `App.tsx` rendered), plus the "Older pages" menu CSS. |
| `tasks/` | Tasks | Nothing moved: see its README. |
| `assets/` | Assets | The menu entry was a placeholder with no page: see its README. |

**Still used by live code (left where they are)**
- `src/Execution.tsx`: `TasksPage` (hidden from the menu), `PlanActivity` (only the archived
  Main Chat renders it; its tests still run), `RunPanel`, `ChangesPage` and the shared types.
- `src/Workbench.tsx` and `src/workbench/*` (the session screen), `src/Markdown.tsx` (the transcript), `src/validation/badge`.
- `src/style.css` rules `.hero`, `.mesh`, `.cards`, `.badge*`, `.icon-badge*`: the Projects page and other pages use them.
