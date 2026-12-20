# Implementation and verification

## Latest merged verification

| Revision | Scope | Evidence | Remaining limits |
|---|---|---|---|
| `6e7e7ad` | Board files and the covered-PDF loading correction | Exact full gate passed: 1,408 backend tests, 425 frontend tests, Alembic check and build. Run `gate-6e7e7ad`, summary `check-6e7e7add-3a2afb-20261220-182954.json`. Chromium exercised delayed PDF rendering and dragging over PDF and 3D cards, log `cand13-overlap-browser-6e7e7ad.log`. | A covered PDF stays visible but accepts no pointer input until uncovered. The exact original Claude board-review finding was unavailable. |
| `1ec21fa` | First board-files batch and Claude plan approval | Board files and plan approval merged. A supervised Claude plan approval was observed on the feature revision. | [Failure-path review remains open](TICKETS.md). |
| `ce37514` | Codex board MCP and image attachment features | Supplied gate reported 1,391 backend tests passing. Two approved live calls observed a board post and a correct answer about an attached image. | The independent review was Fix Needed. Positive controls do not resolve the open findings in [TICKETS](TICKETS.md). |

Run artifacts live in the sibling `VoidFoundryWorkspaces/runs` folder. Reports named in [TICKETS](TICKETS.md) are in the workspace root.

## Earlier evidence

- [Implementation log through 2026-12-20](evidence/2026-12-20-implementation.md)
- [Ticket execution history through 2026-12-20](evidence/2026-12-20-tickets.md)
- [Historical milestone and verification snapshots](evidence/2026-12-20-milestones.md)
- [Benchmarks](BENCHMARKS.md)
