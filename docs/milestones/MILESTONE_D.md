# Milestone D — Validation, review and self-correction

Status: `[ ]` pending. [Master roadmap](../MILESTONE.md). Architecture: [PLATFORM_WORKFLOWS.md §9](../PLATFORM_WORKFLOWS.md#9-execution-and-validation-workflow). Design input: `agent-design/SELF_CORRECTION.md`, `agent-design/GUARDRAIL_POLICIES.md` §15 and §18, [AGENT_RUNTIME.md](../AGENT_RUNTIME.md).

Revised 2026-12-15: agents now test and fix their own work in their own worktree (or the C worker), so D's job is *independent* confirmation. Platform validation failures are fed back into the same agent session for a small, bounded number of rounds on synthetic and sandboxed work. C + C.5 + D together form the first end-to-end slice.

## Purpose
Turn a C or C.5 patch into a change the studio director can trust: platform-run validation (the agent's own test runs do not count as evidence), independent review, bounded correction through the same agent session, explicit human approval and conflict-safe application with rollback.

## Expected user experience
After a task or workbench session proposes a patch, the user sees validation results, review findings with severity and evidence, and any correction rounds (each one viewable as part of the agent session). They approve or reject the change. An approved change is applied to a disposable integration copy (and, only after G, to an activated project), re-validated, and can be rolled back.

## Prerequisites
C runtime and exit gate; C.5 for workbench proposals. Validation profiles are written by the operator; B.5 recommendations feed them later when B.5 exists. Read the design inputs above and [SECURITY.md](../SECURITY.md).

## Functional requirements
| Status | Requirement |
|---|---|
| `[ ]` | Automated validation profiles: typed, allowlisted command invocations with timeouts and parsers, operator-owned |
| `[ ]` | Project-specific validation requirements (from B.5 recommendations, approved by the human) |
| `[ ]` | Independent review by a separate execution, preferably a different provider (OD7); cross-provider review on by default for protected paths and large patches |
| `[ ]` | Best of two (opt-in): the same task on Claude Code and Codex in parallel, both validated, the reviewer or human picks |
| `[ ]` | Structured review findings (severity, path, evidence, rule citation) |
| `[ ]` | Deterministic failure classification (build, test, lint, environment, flake, timeout, policy) |
| `[ ]` | Bounded correction: failing validation evidence and blocking review findings are sent back into the same agent session. Default **2 rounds**, configurable per project (0 to turn off); progress and abuse detection (no progress, scope expansion, test weakening) stop the loop and escalate |
| `[ ]` | Selective task re-execution (only failed or affected tasks) |
| `[ ]` | Regression detection against measured baselines |
| `[ ]` | Approval invalidation when patch hash, base revision, policy or profile changes |
| `[ ]` | Test integrity enforcement (no deleted, skipped or weakened tests without explicit approval) |
| `[ ]` | Human change approval bound to patch hash |
| `[ ]` | Conflict-safe merge of approved branches (local mode: `git merge --no-ff` with conflict detection and no partial merge; isolated mode: patch application with base revision and three-way checks) |
| `[ ]` | Rollback and recovery (merge commits revertable with one click; backup before applying patches in isolated mode; revert on post-merge validation failure) |
| `[ ]` | Post-integration validation |

## Technical requirements
Validation runner executes only operator-configured executables with fixed argument templates in a fresh worktree of the task's branch (local mode) or a fresh worker workspace with the patch applied (isolated mode), separate from the agent's workspace, so the agent cannot influence the result. Executables never come from project files or model output. One render or GPU job at a time.

## Security requirements
Merging into a real project's branch is always a human click; it is available for projects enabled through G's local-mode checklist. Review agents run in Plan (read-only) mode in their own worktree. Correction requests cannot widen scope; scope expansion escalates to the human.

## Backend deliverables
`validation.py` (runner, parsers, classification), `review.py`, `integrity.py`, `correction.py` (loop guards), `integration.py` (apply, backup, revert, post-validation); extend the approval routes for change approval.

## Frontend deliverables
Validation page; findings and correction history on Changes; change approval with diff, evidence and residual risks.

## Database requirements
Extend `validation_results` and `review_findings` (or replace with execution-linked tables); add `validation_failures`, `correction_requests`, `escalations`, `flake_signatures`, `integrations` (apply and rollback records).

## Agent responsibilities
Implementer fixes only within its contract. Reviewer reports findings; it never edits. QA may author new tests only as a separate, test-scoped task.

## Provider requirements
Reviewer binding per project preference. Usage recorded per review and correction.

## Token efficiency considerations
Validation and classification are deterministic and cost no tokens. Review gets the diff, the contract and cited rules, and may read the repository on demand in read-only mode. Corrections receive only the failing evidence. Review runs only when the validation profile or a protected path requires it.

## Automated testing requirements
Mock loop scenarios: pass, repeated failure, ineffective correction, scope expansion, test weakening, timeout, flake; approval invalidation; apply conflict; rollback; post-integration failure.

## Acceptance scenarios
Synthetic project: a task patch fails validation, is classified, goes back to the agent session, is fixed in the second round and passes; another patch fails twice and escalates to the human; a workbench session's proposed patch passes validation and review, is approved, applied to a disposable integration copy, re-validated, then rolled back cleanly. Record tokens and time per verified task for both providers as the first single-agent baseline for F.

## Definition of done
All rows `[x]` with mock verification and one approved real run per provider; correction default is 2 rounds, configurable per project; single-agent baseline recorded in IMPLEMENTATION.md.

## Dependencies on other milestones
C, C.5. B.5 recommendations are optional input. Required by F and G.

## Current implementation status
Only legacy `validation_results` and `review_findings` tables from A. No producers.

## Remaining work
All.

## Known blockers
Waits on C's local mode (C20–C24).
