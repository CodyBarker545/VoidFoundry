# Product direction: session mirror and board

**Status: direction approved by the human on 2026-12-19** (answers to the open questions, recorded under "Decisions" below). MILESTONE.md (Vision) and AGENTS.md now point here. Each ticket below still needs its own brief, the dispatch shown to the human, and the human's yes before it starts.

## What the human asked for (2026-12-19)

In the human's words:

- "the main chat should just be a mirror of the codex chat or claude code chat"
- "It should be running a session and so i see the same thing as this chat."
- "foundry is just a middle man so i can see claude code chat, and say viewing 3d model the agent produced, instead of having to open up blender and viewing, instead of opening up vscode and viewing, instead of opening up 10 docs they are there i can move them around the board click on them enlarge them, do the things you can do with whiteboard."
- "a place where I can see changes, i can add assets to the board, we can see what prompts generated what, how something was interacted over time, and we can go to differetn projects and different sessions to see what was worked on"
- "talking to it should help me set up my agents in the correct folder i work in"
- Reference: the Meshy agent screen (projects on the left, the conversation in the middle, a canvas of results on the right).
- "instead of all this code we are fucking around with": use existing open-source building blocks rather than hand-built UI.

## The product in one paragraph

Void Foundry is a viewer and control surface around real Claude Code and Codex sessions. You pick a project and a session; the middle of the screen is that session's conversation, shown exactly as Claude Code or Codex shows it; the right of the screen is a whiteboard holding everything the session produced or changed (3D models, images, screenshots, code, diffs, documents), which you can move, enlarge, group and annotate. Every session is kept, so you can go back to any project and any session and see what was worked on, which prompt produced what, and how each item changed over time. Foundry does not generate assets or plan work itself: the agent (and the tools it runs, such as Blender scripts or Meshy) does the work; Foundry shows it and keeps it safe.

## Layout

Revised 2026-12-19 on the human's Meshy screenshot: "the board is like underneath the chat so we can move the board around and the chat stays in the same place so we do not need to worry about board space".

- **The board fills the whole work area**, edge to edge, underneath everything else: an infinite whiteboard of the session's items that can be panned, zoomed, moved, resized, grouped, enlarged and annotated. It has no width of its own to manage: no splitter, no collapse.
- **On top of it, docked on the left, two docked panels:**
  - **Sessions:** projects and each project's sessions (newest first), search, New session. It can be hidden with one button, leaving more board.
  - **Chat:** the session's chat, a straight mirror of the Claude Code or Codex session (messages, tool calls, outputs, approvals), with the composer at the bottom. The chat panel can be resized and stays in place while the board moves behind it.
- **The app menu** becomes a narrow icon rail on this screen so the board gets the space.
- Board controls (zoom, fit, full screen) sit in the board's bottom-right corner, never under the panels.

## The chat: a mirror, not a new chat

- Foundry runs the actual Claude Code or Codex session (as the workbench adapters do today) and shows its stream as that tool shows it: assistant messages, tool calls (collapsible, with their input and output), file edits with diffs, command output, approval prompts, errors.
- No orchestrator, no plan-with-specialist-assignments, no summary cards replacing the transcript. Planning is whatever Claude Code or Codex does in the session (including their own plan modes).
- Provider and model are chosen per session. Images can be attached (T-WB-2/T-WB-3 already built this).
- Past sessions open read-only with their full transcript; a resumable session can be continued.

## The board

Each item is a card on the whiteboard showing a viewer suited to its type:

| Item | Viewer |
|---|---|
| 3D model (.glb, .gltf) | orbit, zoom, play animations |
| Image, texture, screenshot | image; before and after side by side when there is an earlier version |
| Code file | read-only code view with highlighting |
| Diff | side-by-side or unified diff |
| Document (Markdown, text, PDF) | rendered document |
| Note | text the human or the agent wrote |

Every item records where it came from: the session, the turn, the prompt of that turn, and the file path and revision. Clicking an item shows its history: earlier versions and the turns that changed them.

### How items get onto the board

1. **Automatically, from what the agent changes (the main source).** When a session's events show the agent created or changed a file, the item appears on its own. This does not depend on the agent remembering to post anything, so the board always matches what really changed.
2. **The agent posts on purpose.** A small "show on board" tool (MCP for Claude Code and a client-owned tool for Codex) for things that are not just a changed file: a captured game screenshot, a before-and-after pair, a note.
3. **The human adds their own.** Drag and drop reference images, documents or concept art; pin, move or remove anything.

To keep a busy session readable, automatic items are grouped by turn ("Turn 12: 4 files"), filterable by type, and small until opened.

## Project setup through chat

Setting up a project (which folder, which agents and providers, what they may touch) should be possible by talking to Foundry, which checks the folder and proposes the catalog entry and permissions for the human to confirm, instead of hand-editing `projects.json`. The human still confirms every switch.

## What stays (unchanged)

The backend that already does the hard and safety-critical work:

- The Claude Code and Codex adapters (`backend/app/adapters/claude.py` stream-json, `codex.py` app-server), which already receive every message, tool call and file change.
- Session storage (`agent_sessions`, `session_events`): the full event stream per session, per project.
- One throwaway Git worktree per session; agents never write the project's real tree ("apply changes" stays off by design).
- Approvals, protected paths, path containment, reserved locations, execution switches, audit log, validation and review before anything merges.
- The safety rules in SECURITY.md and the open security work (T-SEC-PUSH).

## What is archived (never deleted)

The human's rule (2026-12-19): "do not delete but archive the old code and things we no longer will need, same with the tests." Archived features are first hidden from the menu, then, once the new screen works, archived as described under "Archiving":

- Main Chat's orchestrator conversation, plan generation with specialist assignments, plan approval and plan runs.
- Project team / specialist profiles, roadmaps and requirement sets as primary screens.
- Pages that the board replaces (Changes as a separate page, the Assets placeholder) once the board shows the same information.

Validation, review, approvals, analytics, settings and the audit log stay reachable (they may move into the session view later).

## Archiving

- **Frontend:** retired pages and components move to `frontend/src/archive/<feature>/`, excluded from the build and the menu. Their tests move to `frontend/tests/archive/` and are excluded from the Vitest run.
- **Backend:** retired routes are unregistered; their modules move to `backend/app/archive/<feature>/` only when nothing live imports them. Their tests move to `backend/tests/archive/` and are excluded from the pytest run (`--ignore`/`norecursedirs`), so the gate gets faster without losing them.
- **Database:** tables and Alembic migrations are never removed or rewritten; old data stays readable.
- **Docs:** retired milestone specs and docs move to `docs/archive/` with a note saying what replaced them.
- Every archive folder has a README listing what is there, why, the date, and what replaced it. Restoring a feature is a normal ticket.
- Archiving is a ticket of its own (T-DIR-9) after the new screen works, so nothing is moved while it is still the only way to do something.

## Tests for this work

The human's rule (2026-12-19): unit tests and integration tests load everything they need once, run all their tests, then close everything, so the suite runs faster. In practice (docs/TESTING.md, "Load once, run all, close"):

- Unit tests by default (docs/TESTING.md "Unit or integration?"): event-to-board-item mapping, item history, chat rendering of each event kind, path checks for file serving.
- Each integration test file builds its expensive setup once (a module- or session-scoped fixture: one Git repository, one app, one database, one fake session), runs all its cases against it, and tears it all down at the end.
- A test that must change shared state uses its own copy or restores it, instead of rebuilding the whole setup.

## Building blocks (open source)

| Need | Choice | Licence | How it comes in |
|---|---|---|---|
| Board | **Excalidraw** (the most widely used free and open-source whiteboard; `renderEmbeddable` lets our own React viewers render inside board items, as the Obsidian Excalidraw plugin does) | MIT | npm package. Fallback if embedding rich viewers proves awkward: React Flow (MIT). tldraw was rejected: source-available, not open source, licence key in production. |
| 3D viewer | Google `<model-viewer>` | Apache-2.0 | npm package |
| Diffs | `@git-diff-view/react` with Shiki | MIT | npm package |
| Code files | Read-only highlighted source | | Shipped viewer |
| Chat rendering | own components; borrow small pieces from **Threadlines** / T3 Code if useful | MIT (to confirm from their LICENSE files) | copy individual components with their copyright notice |
| Ideas only | CloudCLI (claudecodeui), opcode | GPL-3.0 / AGPL | look, never copy |

Not forking Threadlines or T3 Code: Foundry's backend already provides sessions, worktrees, approvals and storage; forking would mean rebuilding those in another app.

## Original direction tickets (2026-12-19)

This table records the initial work breakdown. See [TICKETS](TICKETS.md) for current status and [IMPLEMENTATION](IMPLEMENTATION.md) for verified results.

Order and dependencies. Two builders can run in parallel from step 2.

| ID | Ticket | Depends on | Review |
|---|---|---|---|
| T-DIR-0 | **Board prototype** (throwaway branch): Excalidraw on localhost with three item types rendered through `renderEmbeddable` (3D model with `<model-viewer>`, diff, image), loaded with a real .glb, a real diff and a screenshot from the self clone; check move, resize, enlarge and that the viewers take pointer input without fighting the canvas. Screenshots for the human. | - | none (throwaway) |
| T-DIR-1 | **New layout**: projects and sessions left, chat middle, board right; hide the retired pages from the menu. | T-DIR-0 approved | styling only |
| T-DIR-2 | **Chat mirror**: render a session's saved and live events the way Claude Code / Codex show them (messages, collapsible tool calls, inline diffs, approvals); past sessions read-only. | T-DIR-1 | Claude review |
| T-DIR-3 | **Board and its storage**: Excalidraw board per session with the item types above; a table for items (position, size, type, source session/turn/prompt/path/revision). | T-DIR-1 | **cross-provider review (migration)** |
| T-DIR-4 | **Automatic board items**: turn file-change events into items; a read-only endpoint that serves a file from the session's worktree at a revision, inside the existing path rules. | T-DIR-3 | **cross-provider review (file serving is a path boundary)** |
| T-DIR-5 | **"Show on board" tool** for agents (MCP), plus human drag and drop. | T-DIR-3 | **cross-provider review (new agent action)** |
| T-DIR-6 | **Item history**: versions of an item across turns and sessions, with the prompt that changed each. | T-DIR-4 | Claude review |
| T-DIR-7 | **Project setup through chat**: propose catalog entry and switches from a conversation; the human confirms. | T-DIR-2 | **cross-provider review (configuration and permissions)** |
| T-DIR-9 | **Archive the retired features** as described under "Archiving", with their tests; the gate must stay green. | T-DIR-2, T-DIR-3 | Claude review |
| T-DIR-8 | **Game before/after screenshots**: run the game headless (Godot for Pawns of Divinity) on the base and on the session's worktree, capture the same scenes, post the pair to the board. Largest piece; after the board works. | T-DIR-5 | cross-provider review (runs project code) |

Cross-provider reviews need Codex usage, which is exhausted at the time of writing; T-DIR-0 to T-DIR-2 do not need it.

## Decisions (the human, 2026-12-19)

1. **One screen:** the session mirror replaces the Workbench and Main Chat.
2. **One board per session.** Past work is found through the project's session list; a project-wide view comes later only if that is not enough.
3. **Whiteboard:** "As long as its free and open source best whiteboard": Excalidraw (MIT), React Flow as the fallback.
4. **Old code and tests are archived, never deleted** (see "Archiving").
5. **Tests load once, run all, then close** (see "Tests for this work").
