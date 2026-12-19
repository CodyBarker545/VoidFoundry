# Milestone C.5 — Agent workbench

Status: `[~]` first interactive slice implemented with mock coverage. [Master roadmap](../MILESTONE.md). Design: [AGENT_RUNTIME.md](../AGENT_RUNTIME.md) (§7 is the feature list).

## Purpose
Give Void Foundry a general, project-independent UI for working directly with a coding agent, with the features developers rely on in Claude Code and Codex: a real agent loop, pasted images, live tool activity and diffs, interrupt and steer, plan mode, approvals, resumable sessions and checkpoints. Every session runs on its own branch in its own Git worktree (or, in isolated mode, in the C worker), so the main branch changes only when the user merges.

## Expected user experience
1. The user picks a project and opens **New session** in Main Chat (next to the tool-less planning conversation). They choose a provider (Claude Code or Codex), model, effort and mode (Plan, Ask or Auto in sandbox).
2. They type a request, paste a screenshot or drag in a mockup, and @-mention files.
3. The answer streams. The timeline shows each tool call: commands and their output, files read, searches, edits with inline diffs, and the agent's todo list. Approval requests appear inline with Allow once, Allow for session and Deny.
4. They can press Esc to interrupt, add a message mid-turn to steer, switch mode, run `/compact`, or rewind to an earlier turn.
5. A side panel shows all changes on the session's branch as a diff. When done, they choose Discard (worktree and branch deleted), Keep working, or Propose changes, which shows the branch on the Changes page with review-gate findings; they merge it with one click (and, from D, after independent validation and review).
6. Sessions are listed per project, can be resumed after a restart, renamed, forked and archived. Several sessions can run in parallel.

Nothing about this is game-specific. The same view works for a Python service, a web app or a Godot project.

## Prerequisites
C runtime (C4–C9). Read [AGENT_RUNTIME.md](../AGENT_RUNTIME.md) and [SECURITY.md](../SECURITY.md).

## Functional requirements
| Status | Requirement |
|---|---|
| `[x]` mock | Session creation per project with provider, model, effort and mode, within the operator ceiling. Main Chat opens the workbench picker. |
| `[x]` mock | Streaming assistant text and collapsed reasoning summaries from the existing incremental events feed. |
| `[~]` mock | Tool timeline displays reported call kind, output, exit code and inline file diffs. Shell, edit and diff rendering are covered by mocks. 2026-12-16: session, usage, attachment and checkpoint markers and collapsed provider/CLI events covered by mock tests; full provider-specific event parity remains open. |
| `[ ]` | Image input: paste, drag-and-drop and file picker; preview thumbnails; validation, metadata stripping and size limits ([AGENT_RUNTIME.md §9](../AGENT_RUNTIME.md#9-attachments)) |
| `[~]` mock | Committed-file and folder mentions support autocomplete. Text attachments remain open. |
| `[~]` mock | Interrupt the current turn. One turn per session is accepted at a time. Queued steering is later work. |
| `[ ]` | Mode switch (Plan, Ask, Auto in sandbox); agent requests to change mode shown as approvals |
| `[x]` mock | Inline Allow once, Allow for session and Deny controls use the runtime approval store. Future requests covered by a session grant are recorded by the runtime. |
| `[x]` mock | Agent todo list rendered from `plan.updated`. |
| `[~]` mock | Per-project session list and event replay after browser refresh. 2026-12-16: state, provider and text filters covered by mock tests. Backend restart resume, rename, archive and fork remain open. |
| `[ ]` | Checkpoints per turn and rewind (workspace and conversation) |
| `[~]` mock | Context meter and compaction. 2026-12-19: the context meter is built (`frontend/src/workbench/ContextMeter.tsx`, rendered at `Workbench.tsx:571`) and counts provider-reported compactions (`ContextMeter.tsx:24`; the Claude adapter maps `compact_boundary` to `context.usage` with `compacted=True`, `adapters/claude.py:214-215`). Missing: there is no `/compact` command (the help lists /help, /diff, /review, /cost and /clear only, `Workbench.tsx:604`) and compaction is not offered near the limit. |
| `[~]` mock | The workbench supports /help, /diff, /cost and view-only /clear. 2026-12-16: help lists these supported commands only; other commands remain open. |
| `[~]` mock | 2026-12-16: the session diff panel shows review attempts, findings, change approval and text-only per-file committed diffs with counts; approval uses the displayed patch hash. Keep branch and Discard remain available. |
| `[~]` mock | `/review [claude|codex]`: a read-only review session over the kept branch's committed diff (2026-12-18, T-BE-33). Reuses the manual review; optional reviewer provider; workbench sessions get a synthesized read-only contract (acceptance and validation "not available (workbench session)"); panel shows queued, running, passed, failed (findings) or error. Mock adapters only; no real browser render. |
| `[ ]` | Terminal panel for operator-allowed commands run by the platform in the workspace |
| `[~]` mock | Open session tabs keep separate drafts and panels. Runtime tests verify independent turns on separate worktrees. |
| `[~]` mock | Opt-in notifications for new approvals and turn completion in the selected session while the browser document is hidden. |
| `[ ]` | Web search and fetch toggle per session (off by default; through the proxy; results marked untrusted) |
| `[x]` mock | Usage per turn and per session from normalized telemetry. Missing metrics display as unavailable. |
| `[~]` mock | 2026-12-19 (T-UI-6, decided by the human): Enter sends and Shift+Enter inserts a new line (no send during IME composition; `Workbench.tsx:619`, help text `Workbench.tsx:604`, key test `workbench.test.tsx:87`). Escape interrupts, and A or D on a focused approval allows once or denies. The operator's message is recorded once as a `message.sent` event after every refusal check and before the turn starts (`sessions.py:471-473`, human-driven sessions only), shown once in the timeline after reload (`test_workbench.py:99-106`, `workbench.test.tsx:492`). Mock only. |
| `[x]` mock | The existing plan card opens a read-only task timeline through the session events feed. |

## Technical requirements
- Uses the C session manager and event model; no provider-specific code in the frontend.
- Events stream over NDJSON or WebSocket with replay from the stored event log, like Main Chat today.
- Virtualized timeline so long sessions stay responsive; large tool outputs collapsed and fetched on demand.
- Diff rendering with an in-house or vetted component; no HTML injection (as `Markdown.tsx`).
- Attachments uploaded through a dedicated endpoint behind the origin and header guard.

## Security requirements
- Same as C: own worktree and branch per session, review gate, operator ceiling, no pushes, full access only where the project allows it (isolated mode: worker boundary and exit gate).
- Only the human in the UI changes mode, grants approvals or enables web access. Approval routes never accept provider output.
- Attachments are scanned and stored in platform storage, never in the project. The UI says that attachments and workspace content are sent to the provider.
- Terminal panel runs commands in the session's worktree (local mode) or allowlisted templates in the worker (isolated mode).
- Real projects become available through G's short local-mode checklist.

## Backend deliverables
Session routes (create, send, interrupt, mode, approve, rewind, fork, end), attachment upload and storage, slash-command router extension, checkpoint store, terminal command runner.

## Frontend deliverables
`Session.tsx` (composer with paste and drop, mentions, slash commands, mode and model pickers), `Timeline.tsx`, `ToolCall.tsx`, `DiffView.tsx`, `ApprovalCard.tsx`, `TodoPanel.tsx`, `SessionList.tsx`, terminal panel; session entry points in Main Chat and the Tasks page.

## Database requirements
`attachments`, `checkpoints`; session tables from C extended with title, archived and parent (fork) fields.

## Agent responsibilities
The agent the user picks for the session, with its instructions from the project team when B.5 exists (catalog team before that). No orchestrator involvement.

## Provider requirements
Both adapters must support every feature row that the provider supports. Where a provider lacks one (for example reasoning summaries), the UI hides it rather than faking it.

## Token efficiency considerations
Plan mode as the default for questions; context meter visible; compaction offered near the limit; turn and time caps per session; usage shown per turn.

## Automated testing requirements
Frontend: composer paste and drop, mention resolution, timeline rendering of every event type, approval flows, interrupt, reattach, rewind. Backend: attachment validation (type spoofing, oversize, metadata), session route permissions, mode ceiling enforcement, fork and rewind integrity. End to end with the mock adapter.

## Acceptance scenarios
On a synthetic web project and a synthetic Godot-like project: paste a UI screenshot and ask for a change; watch the agent read, edit and run tests; deny one command and allow another; interrupt and steer; rewind one turn; switch to Plan mode and back; resume the session after a backend restart; propose changes and see the patch on the Changes page. Repeat with the other provider.

## Definition of done
All rows `[x]` with mock verification and one approved real session per provider; IMPLEMENTATION.md updated.

## Dependencies on other milestones
C (runtime, local mode). D adds validation and review before merge. F adds analytics. G's checklist enables it for real projects.

## Current implementation status
The initial `c5-ui` slice uses the existing SessionManager for human sessions and polls its shared event feed. Main Chat links to the workbench. Live provider verification remains open.

## Remaining work
Complete the unchecked and partial rows, including attachments, steering, restart resume, checkpoints, full diffs and provider acceptance.

## Known blockers
Provider acceptance requires separate, operator-approved real sessions. Runtime replay reports only the tool output, file diffs and metrics supplied by the adapter.
