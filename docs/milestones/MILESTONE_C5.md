# Milestone C.5 — Agent workbench

Status: `[ ]` pending. [Master roadmap](../MILESTONE.md). Design: [AGENT_RUNTIME.md](../AGENT_RUNTIME.md) (§7 is the feature list).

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
| `[~]` | Session creation per project with provider, model, effort and mode, within the operator ceiling | Runtime (2026-12-16): `SessionManager.start(effort=...)` with `low`, `medium`, `high` or `xhigh` (Claude Code `--effort`, Codex `turn/start` `effort`), stored on the session (migration `g530`); providers without an effort setting (ACP) are refused. Routes and UI open |
| `[ ]` | Streaming assistant text and collapsed reasoning summaries |
| `[ ]` | Tool timeline: shell commands with bounded output and exit code, file reads, searches, edits and writes with inline diffs, web and subagent calls |
| `[ ]` | Image input: paste, drag-and-drop and file picker; preview thumbnails; validation, metadata stripping and size limits ([AGENT_RUNTIME.md §9](../AGENT_RUNTIME.md#9-attachments)) |
| `[ ]` | Text file attachments and @-mentions of workspace files and folders with autocomplete |
| `[ ]` | Interrupt current turn; queue a steering message during a turn |
| `[ ]` | Mode switch (Plan, Ask, Auto in sandbox); agent requests to change mode shown as approvals |
| `[~]` | Inline approvals with once, session-scoped and deny; decisions stored | Runtime (2026-12-16): `resolve` accepts `allow`, `allow_session` and `deny`; a session grant auto-allows later requests of the same kind with the same command text, within the granted file paths, or with identical details, until the session ends (in memory, recorded as `operator-session-grant`); push is still always denied. Routes and UI open |
| `[ ]` | Agent todo list panel from `plan.updated` |
| `[ ]` | Session list: resume, rename, archive, fork; reattach after browser refresh |
| `[ ]` | Checkpoints per turn and rewind (workspace and conversation) |
| `[ ]` | Context meter and compaction |
| `[ ]` | Slash commands: `/help`, `/model`, `/mode`, `/compact`, `/clear`, `/review`, `/diff`, `/cost`, plus approved project commands and skills |
| `[ ]` | Session diff panel; Discard, Keep working, Propose changes |
| `[ ]` | `/review`: a read-only review session over the current diff |
| `[ ]` | Terminal panel for operator-allowed commands run by the platform in the workspace |
| `[ ]` | Parallel sessions, each with its own workspace and lease |
| `[ ]` | Browser notifications on turn completion and on approval requests |
| `[ ]` | Web search and fetch toggle per session (off by default; through the proxy; results marked untrusted) |
| `[ ]` | Usage per turn and per session |
| `[ ]` | Keyboard shortcuts for send, interrupt, mode switch and approvals |
| `[ ]` | Read-only view of a C task session, opened from the plan card or Tasks page |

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
Not started. Main Chat streaming, Markdown rendering and reattach (B) are reusable.

## Remaining work
All.

## Known blockers
C runtime.
