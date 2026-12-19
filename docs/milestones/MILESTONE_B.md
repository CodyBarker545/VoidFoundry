# Milestone B — Conversational AI and project context

Status: `[~]` functionally complete and verified on 2026-12-15 (mock and real Claude); mock re-verification green again after the C0 fixture fix. [Master roadmap](../MILESTONE.md).

## Purpose
Let the studio director talk to a project-specific orchestrator that answers from approved project knowledge and produces validated, versioned development plans, without any execution.

## Expected user experience
The user selects a project, opens or creates a conversation in Main Chat, asks a question or describes work, and watches a streamed answer with citations. Development requests produce a plan card with tasks, assignments, dependencies and decisions. Follow-ups revise the plan; changed tasks lose their approval and unchanged ones keep it. Known commands answer instantly without a model.

## Prerequisites
Milestone A. Read [ORCHESTRATION.md](../ORCHESTRATION.md) and [SECURITY.md](../SECURITY.md).

## Functional requirements
| Status | Requirement | Evidence |
|---|---|---|
| `[x]` | Persistent project-specific conversations (create, rename, archive, restore, revision checks) | `backend/app/chat.py`; `test_history`, `test_acceptance_workflow` (restart) |
| `[x]` | Streaming responses with reattach after refresh and cancellation | NDJSON stream in `chat.py`; `test_cancel_auth_and_budget`, `test_stale_stream_marked_interrupted`; frontend `chat.test.tsx` |
| `[x]` | Provider selection per project (`permissions.providers`) | `projects.py` `Permissions`; `test_permissions_and_intent` |
| `[x]` | Project-specific orchestration (team, instructions, preferences) | `context.py`, `projects.py` `team`; `test_preferences_cannot_expand_team_or_permissions` |
| `[x]` | Markdown knowledge indexing (per-project FTS5, operator-approved files, secret filter) | `knowledge.py` |
| `[x]` | Context retrieval with stable source IDs and carried-forward citations | `context.py`; `test_context_is_bounded_and_escaped` |
| `[x]` | Structured development plans (strict schema, team checks, DAG) | `plans.py`; `test_untrusted_plan`, `test_ask_intent_ignores_plans_and_invalid_assignments_rejected` |
| `[x]` | Conversational revisions as patches | `plans.apply_patch`; `test_acceptance_workflow` |
| `[x]` | Approval invalidation by dependency-aware fingerprints | `plans.fingerprints`; `test_plan_fingerprints_propagate_downstream` |
| `[x]` | Hybrid routing (`/help`, `/agents`, `/plan`, `/search`, `@role`, else one orchestrator call) | `orchestration.route`; `test_deterministic_routing` |
| `[~]` | Context and model-call budgets | 46,000-character prompt cap, section and history caps, `VF_MODEL_CALL_BUDGET` call count. No token budget. 2026-12-19: usage is now aggregated per project (the earlier note that chat usage was not aggregated is obsolete): `analytics.py` collects chat messages, analysis jobs, task executions, agent sessions, review runs and manual reviews (`analytics.py:84-118`), sums the provider's own metrics including `cli_cost_usd` where the CLI reports one (`analytics.py:26`; unreported metrics stay None, never estimated, `analytics.py:7-8`) and serves them read-only at `GET /api/projects/{pid}/analytics/usage` (`analytics.py:163`); agent sessions aggregate token telemetry (`telemetry.py`, C). Missing: any token budget (only the prompt character caps and the call-count `VF_MODEL_CALL_BUDGET`) and enforcement of cost. Evidence: mock/synthetic data only |
| `[D]` | Conversation summarization | Deferred to F (OD5). History is trimmed oldest-first today |
| `[x]` | Persistent knowledge index and freshness flags | Moved to B.5 and done there: persistent FTS, analyzed section hashes, stale citations |

Verification: mock walkthrough in the browser and 5 operator-approved real Claude Code calls ([IMPLEMENTATION.md](../IMPLEMENTATION.md) B2). Codex chat is mock-verified only.

## Technical requirements
The planning chat's CLI runs in an empty disposable scratch repository with no tools ([ORCHESTRATION.md](../ORCHESTRATION.md) Permissions). Conversation continuity comes from Void Foundry history, not CLI sessions. This stays true for the planning orchestrator: it is the cheap, safe way to ask questions and plan. Hands-on work with tools happens in agent sessions (Milestones C and C.5, [AGENT_RUNTIME.md](../AGENT_RUNTIME.md)), which sit next to planning conversations in Main Chat.

## Security requirements
Chat cannot dispatch or change configuration. Header and origin checks on every chat route. Project text is escaped into envelopes it cannot close. Raw provider errors are never stored.

## Backend deliverables
`chat.py`, `orchestration.py`, `context.py`, `plans.py`, `knowledge.py`; migrations `b210_conversations`, `c320_orchestration`.

## Frontend deliverables
`Chat.tsx`, `Markdown.tsx` (no HTML injection), `chat.css`; project picker in `App.tsx`.

## Database requirements
Conversations, messages (with usage metadata), plans, plan versions with diffs, plan approvals bound to fingerprints.

## Agent responsibilities
Orchestrator only. It proposes plans; specialists are assigned from their registered missions and never called during planning.

## Provider requirements
Claude Code and Codex chat flags as documented. Call counted after sign-in check. Fixed user-facing error codes.

## Token efficiency considerations
Deterministic routing for known commands and direct assignments; ranked sections not files; roster with short missions only; plan revisions as patches so unchanged tasks are not regenerated; measured prompts 9.5k–18k characters.

## Automated testing requirements
All listed tests with scripted providers and no model calls. `test_acceptance_workflow` must leave the project tree byte-identical.

## Acceptance scenarios
Select project → ask grounded question → request plan → revise one aspect → only affected tasks change and lose approval → restart → history, plan versions and approvals persist.

## Definition of done
All non-deferred rows `[x]`, full test suite green, B2 acceptance re-run green.

## Dependencies on other milestones
A.

## Current implementation status
Functionally complete. The 2026-12-15 reconciliation run showed `test_acceptance_workflow` failing because C work added `write_scope` and `read_hints` to `PlanTask`. C0 fixed the comparison (fields compared without the two defaulted ones, which must be empty); the full suite passes (208).

## Remaining work
- ~~Update the acceptance fixture and re-run the suite.~~ Done in C0.
- Aggregate per-call usage for analytics (B.5 records, F reports).

## Known blockers
None from the acceptance test (fixed in C0).
