# Overview page (archived 2026-12-20, T-DIR-9a)

- `Overview.tsx`: the page as `App.tsx` rendered it (active project hero, provider cards, agent registry), rebuilt as a component
  that takes the data as props. `App.tsx` no longer contains it. `Mesh` (the hero background) is still defined in `App.tsx`
  because the Projects fallback uses it, so it is passed in.
- `overview.css`: provider card rules moved out of `src/style.css`. `older-pages-nav.css`: the sidebar "Older pages" toggle
  rules moved out of `src/shell/shell.css`.
- Why: the human's rule is "do not delete but archive the old code and things we no longer will need, same with the tests"
  (`docs/DIRECTION.md`, "What is archived"). Replaced by the session screen with the chat mirror and the board.
- Behaviour change worth knowing: without the chat backend the app now opens on Projects (it opened on Overview).
- Tests: the original `tests/app.test.tsx` is kept as `tests/archive/app-older-pages.test.tsx`.
- Restoring is a normal ticket (see `../README.md`).
