# Implementation and verification

## Latest merged verification

| Revision | Scope | Evidence | Remaining limits |
|---|---|---|---|
| `22bebec` | Hidden-card removal and plan approval handoff | Traced gate `hidden-push-22bebec-r2` passed with 1,408 backend tests, 426 frontend tests, migration head check and build. The first run failed the two-second parser timing assertion. All four timing cases passed in isolation before the full retry. | The hidden-card action uses the existing recoverable close behavior. |
| `6e7e7ad` | Board files and the covered-PDF loading correction | Exact full gate passed: 1,408 backend tests, 425 frontend tests, Alembic check and build. Run `gate-6e7e7ad`, summary `check-6e7e7add-3a2afb-20261220-182954.json`. Chromium exercised delayed PDF rendering and dragging over PDF and 3D cards, log `cand13-overlap-browser-6e7e7ad.log`. | A covered PDF stays visible but accepts no pointer input until uncovered. The exact original Claude board-review finding was unavailable. |
| `1ec21fa` | First board-files batch and Claude plan approval | Board files and plan approval merged. A supervised Claude plan approval was observed on the feature revision. | [Failure-path review remains open](TICKETS.md). |
| `ce37514` | Codex board MCP and image attachment features | Supplied gate reported 1,391 backend tests passing. Two approved live calls observed a board post and a correct answer about an attached image. | The independent review was Fix Needed. Positive controls do not resolve the open findings in [TICKETS](TICKETS.md). |

Run artifacts live in the sibling `VoidFoundryWorkspaces/runs` folder. Reports named in [TICKETS](TICKETS.md) are in the workspace root.

## Local Codex review follow-up

151 focused tests passed for adapter behavior, board posts, attachment cleanup and the model budget. A supervised Plan-mode turn with a synthetic image recognized the image, requested legacy elicitation for the board tool, received a refusal and produced no board post. The queued image buffer was empty at turn end.

The client-owned tools use the installed CLI 0.178.0 experimental schema. Two approved gpt-6.2-sol Plan-mode turns produced the expected note and comparison events, with the comparison posted after resuming the same thread. A separate approved Ask-mode turn edited a synthetic source file and posted a note. The browser showed the checkpoint diff, saved a subsequent note edit and rendered the locally added Gentle Guardian model from Pawns of Divinity. Run record `board-proof-22bebec`.

On 2026-12-21 the operator authorized proceeding to main after the final cross-provider review gap was described. The exact candidate still requires its full push gate. See [TICKETS](TICKETS.md) for the review disposition.

## Earlier evidence

- [Implementation log through 2026-12-20](evidence/2026-12-20-implementation.md)
- [Ticket execution history through 2026-12-20](evidence/2026-12-20-tickets.md)
- [Historical milestone and verification snapshots](evidence/2026-12-20-milestones.md)
- [Benchmarks](BENCHMARKS.md)
