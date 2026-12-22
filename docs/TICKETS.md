# Open work and verification gaps

See [MILESTONE](MILESTONE.md) for priorities and [IMPLEMENTATION](IMPLEMENTATION.md) for merged evidence.

| Work | Current state | Remaining work |
|---|---|---|
| T-CODEX-BOARD | Merged. The client-owned tools replaced MCP elicitation, and the findings of the owed Claude review were fixed in `7fcea28`. | None known. Generic MCP elicitation remains refused. |
| T-CODEX-IMAGES | Merged. The encoded request is checked before a model call is spent, and a refused message leaves no turn (`3ad07aa`). | Claude has no equivalent size preflight. |
| T-PLAN-APPROVE | Merged in `01b923f`. The mode change waits for delivery, and a contradictory mode report stops the session. | A live Plan to Ask check on the final code: the last one ran on `54e0ff1`. |
| T-REVIEW4 | Merged in `01b923f`. It fixes the findings of the Codex review of `23e5d00`. | No cross-provider review of the fixes. The operator waived it on 2026-12-21: "skip codex review move on". |
| T-PUSH-APPROVE | Merged in `8bfaff2`. A recognised push shows a card in attended human local sessions. | No cross-provider review: the operator approved the merge without one on 2026-12-21. A live Codex push is untested. |
| T-TURN-REASON | Merged in `7e407ee`. A failed turn says why in plain words. | The Claude limit message is covered by tests only. |
| T-SUITE-9 | Closed by decision on 2026-12-21: no structural push guard. The strict expected failures stay as the record of known gaps. | None planned. See [Security](SECURITY.md#trusted-local-execution). |
| Board card drag into the chat | The button and a simulated drop work. | One real mouse drag by the operator. |
| Codex commits from a chat | By inspection, the sandbox cannot write the main repository's `.git`. A live branch creation was refused. | Decide after a live check. Do not make that folder writable. |
| Small leftovers | Known, not started | `evaluation.py` does not end a session after a refused send. `frontend/src/archive/tasks/README.md` still says App.tsx keeps the Tasks route. |
| T-DIR-7 and T-DIR-8 | Deferred product work | Project setup through chat and game screenshots remain optional follow-ups. |
| Git buttons | Idea, not requested | Commit, push and pull in the UI. |

[Execution records, decisions and review exceptions of 2026-12-21](evidence/2026-12-21-tickets.md).

[Prior tickets, execution records, failed gates and review exceptions](evidence/2026-12-20-tickets.md).
