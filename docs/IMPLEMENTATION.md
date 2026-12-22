# Implementation and verification

## Latest merged verification

| Revision | Scope | Evidence | Remaining limits |
|---|---|---|---|
| `7e407ee` | Plain-language turn failures | Exact full gate passed: 1,573 backend tests, 460 frontend tests, migration head check and build, 1,086 s. Run `gate-7e407ee`. The app showed the Codex usage-limit message on a real failed turn. | The Claude limit message was not seen live. |
| `8bfaff2` | Push approval card | Exact full gate passed: 1,573 backend tests, 445 frontend tests, migration head check and build, 1,014 s. Run `gate-8bfaff2`. One live Claude Haiku turn showed the card, and the allowed push reached a disposable local repository. | No cross-provider review. The live Codex turn ended with `usageLimitExceeded` before any command. |
| `01b923f` | Plan approval on delivery, Codex approval checks, quarantine rules, trimmed menu, board and chat fixes | Exact full gate passed: 1,523 backend tests, 443 frontend tests, migration head check and build, 1,040 s. Run `gate-01b923f`. One live gpt-6.2-sol turn in Ask ran an allowed command with exit code 0. The request named the environment `local`. | The last review covered `23e5d00` and was Fix Needed. The fixes were not reviewed again. |
| `22bebec` | Hidden-card removal and plan approval handoff | Traced gate `hidden-push-22bebec-r2` passed with 1,408 backend tests, 426 frontend tests, migration head check and build. The first run failed the two-second parser timing assertion. All four timing cases passed in isolation before the full retry. | The hidden-card action uses the existing recoverable close behavior. |
| `6e7e7ad` | Board files and the covered-PDF loading correction | Exact full gate passed: 1,408 backend tests, 425 frontend tests, Alembic check and build. Run `gate-6e7e7ad`, summary `check-6e7e7add-3a2afb-20261220-182954.json`. Chromium exercised delayed PDF rendering and dragging over PDF and 3D cards, log `cand13-overlap-browser-6e7e7ad.log`. | A covered PDF stays visible but accepts no pointer input until uncovered. The exact original Claude board-review finding was unavailable. |
| `1ec21fa` | First board-files batch and Claude plan approval | Board files and plan approval merged. A supervised Claude plan approval was observed on the feature revision. | The failure-path findings were fixed in `01b923f`. |
| `ce37514` | Codex board MCP and image attachment features | Supplied gate reported 1,391 backend tests passing. Two approved live calls observed a board post and a correct answer about an attached image. | The independent review was Fix Needed. Positive controls do not resolve the open findings in [TICKETS](TICKETS.md). |

Run artifacts live in the sibling `VoidFoundryWorkspaces/runs` folder. Reports named in [TICKETS](TICKETS.md) are in the workspace root.

## Local Codex review follow-up

151 focused tests passed for adapter behavior, board posts, attachment cleanup and the model budget. A supervised Plan-mode turn with a synthetic image recognized the image, requested legacy elicitation for the board tool, received a refusal and produced no board post. The queued image buffer was empty at turn end.

The client-owned tools use the installed CLI 0.178.0 experimental schema. Two approved gpt-6.2-sol Plan-mode turns produced the expected note and comparison events, with the comparison posted after resuming the same thread. A separate approved Ask-mode turn edited a synthetic source file and posted a note. The browser showed the checkpoint diff, saved a subsequent note edit and rendered the locally added Gentle Guardian model from Pawns of Divinity. Run record `board-proof-22bebec`.

On 2026-12-21 the operator authorized proceeding to main after the final cross-provider review gap was described. The exact candidate still requires its full push gate. See [TICKETS](TICKETS.md) for the review disposition.

## Earlier evidence

- [Ticket execution history of 2026-12-21](evidence/2026-12-21-tickets.md)
- [Implementation log through 2026-12-20](evidence/2026-12-20-implementation.md)
- [Ticket execution history through 2026-12-20](evidence/2026-12-20-tickets.md)
- [Historical milestone and verification snapshots](evidence/2026-12-20-milestones.md)
- [Benchmarks](BENCHMARKS.md)
