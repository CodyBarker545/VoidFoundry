# Platform workflows and agent model

> Historical record. See [the documentation index](README.md) for current guidance.

Target architecture for Void Foundry as a general, local-first development studio. This is reusable architecture, not a progress report. Status lives in [IMPLEMENTATION.md](IMPLEMENTATION.md) and the [master roadmap](MILESTONE.md). Security rules in [SECURITY.md](SECURITY.md) and [AGENT_STANDARDS.md](AGENT_STANDARDS.md) take precedence over anything here.

Read only the section you need. Each section names the milestone that builds it.

| Section | Built in |
|---|---|
| [1. Roles of the human and the platform](#1-roles-of-the-human-and-the-platform) | All |
| [2. Three-level agent model](#2-three-level-agent-model) | B.5, C |
| [3. Specialist profile lifecycle](#3-specialist-profile-lifecycle) | B.5 |
| [4. Project onboarding](#4-project-onboarding) | B.5 |
| [5. Design document analysis](#5-design-document-analysis) | B.5 |
| [6. Dynamic team composition](#6-dynamic-team-composition) | B.5 |
| [7. Managed project roadmaps](#7-managed-project-roadmaps) | B.5 |
| [8. Task-level agent selection](#8-task-level-agent-selection) | C |
| [9. Execution and validation workflow](#9-execution-and-validation-workflow) | C, D |
| [10. Context retrieval](#10-context-retrieval) | B, B.5 |
| [11. Human approval boundaries](#11-human-approval-boundaries) | All |
| [12. Token efficiency rules](#12-token-efficiency-rules) | All |
| [13. Agent runtime and workbench](#13-agent-runtime-and-workbench) | C, C.5 |

## 1. Roles of the human and the platform

The user is the **studio director**. They supply the creative vision, design documents, requirements, priorities and every approval decision. Void Foundry proposes how authorized work is organized: analysis, team, roadmap, tasks, execution, validation and reports. It never decides game rules, product requirements, art direction or approvals.

The platform serves games and general software alike. No core module may assume a game engine, a specific project or a specific role set. Project-specific facts live in operator-owned project configuration ([MULTI_PROJECT.md](MULTI_PROJECT.md)).

End-to-end flow, by milestone:

| Step | Activity | Milestone |
|---|---|---|
| 1 | Register an existing project or create a new one | B.5 |
| 2 | Provide design documents, requirements or a written concept | B.5 |
| 3–5 | Analyze docs and repository; extract requirements; find gaps, contradictions and open decisions | B.5 |
| 6–9 | Determine disciplines; assemble the project team; propose missing specialists; recommend tools and validation | B.5 |
| 10–12 | Generate the project roadmap; decompose into tasks with dependencies and acceptance criteria | B.5 (roadmap), B (plans) |
| 13 | Obtain human approvals | B, B.5, C, D |
| 14 | Execute authorized tasks through the selected specialists, or work interactively with an agent in the workbench | C, C.5 |
| 15 | Validate, review and correct | D |
| 16 | Present completed work and proposed changes | C (patches), D (approval) |
| 17 | Maintain project knowledge and history | B, B.5, F |

## 2. Three-level agent model

```mermaid
flowchart TB
  subgraph G[Global Agent Registry - operator-owned]
    P1[Profile revision<br/>id + sha256 + core instructions<br/>+ capability tags]
  end
  subgraph T[Project Agent Team - versioned, human-approved]
    A1[Assignment<br/>profile id@sha + project addendum<br/>+ responsibilities + requested tools<br/>+ validation duties]
  end
  subgraph S[Task-level selection - per task, deterministic first]
    X1[Selected specialist for one task<br/>+ reviewer if required]
  end
  P1 -->|referenced by hash| A1
  A1 -->|candidate pool| X1
  Policy[Operator policy<br/>platform ceiling] -.->|intersects| X1
```

| Level | What it is | Who changes it | Storage |
|---|---|---|---|
| **Global Agent Registry** | Reusable, provider-independent specialist profiles. Each revision is immutable and hashed. The 13 profiles in `backend/profiles.json` are the initial set, not a maximum. | Operator, or a human-approved proposal | `backend/profiles.json` today; a `profile_revisions` table plus proposal queue from B.5 |
| **Project Agent Team** | Selection of registry profiles for one project, with project addenda, responsibilities, requested tools, validation duties and provider preferences. Derived from project analysis. | Proposed by analysis; activated only by human approval | `projects.json` `profiles`/`excluded_roles`/`preferences` today; versioned `project_team_versions` from B.5 |
| **Task-level selection** | The smallest set of team members needed for one request or task. | Deterministic selector; orchestrator model only for genuinely ambiguous requests | Recorded on the task contract (C) |

Rules:

1. **Reuse, then customize, then propose.** The orchestrator reuses an existing profile when its capability tags cover the need, customizes it with a project addendum when only project knowledge differs, and proposes a new profile only for a genuine capability gap that it must state as evidence (requirement IDs that no current profile covers).
2. **Profiles are inactive by default.** A profile in a team is still inert until an approved task contract assigns it. Nothing runs because a profile exists.
3. **Providers and roles are independent.** A profile never names an executable or a provider. Provider binding is a project preference or operator default ([PROVIDER_INTEGRATION.md](PROVIDER_INTEGRATION.md)).
4. **Profiles never carry authority.** Effective permission is the intersection of platform ceiling, operator project policy (`permissions`, `execution`), the approved team assignment and the approved task. A profile's requested tools are requests, displayed for approval, and have no effect until the operator grants them through a separate workflow (E). Denials win. See [AGENT_STANDARDS.md](AGENT_STANDARDS.md).

## 3. Specialist profile lifecycle

```mermaid
stateDiagram-v2
  [*] --> Proposed: gap analysis (model or operator)
  Proposed --> Rejected: human
  Proposed --> Screened: deterministic checks<br/>schema, size, secret scan,<br/>injection markers, no executables,<br/>no permission fields
  Screened --> Approved: human reviews text + diff vs nearest profile
  Approved --> Assigned: included in an approved project team version
  Assigned --> Active: an approved task contract selects it
  Active --> Assigned: task ends
  Approved --> Superseded: new revision approved
  Assigned --> Retired: removed from team version
  Rejected --> [*]
```

- A proposal stores the full text, the requirement IDs that justify it and the nearest existing profile with a similarity note. The UI shows the diff.
- Approval binds to the proposal's sha256. Any edit makes a new proposal.
- AI-generated text can never set `tools`, `permissions`, `execution`, provider, model, timeouts, budgets or write classes. The schema for a proposal has no such fields; unknown fields are rejected.
- Profile text is instruction data sent to providers. It is never parsed into configuration.

## 4. Project onboarding

```mermaid
flowchart LR
  Start{New or existing?} -->|existing checkout| Reg[Validate root:<br/>Git, marker, overlap,<br/>reserved paths]
  Start -->|new project| Create[Create empty root<br/>outside platform + workspaces<br/>after human confirmation]
  Reg --> Inv[Metadata inventory<br/>no content reads beyond<br/>approved docs]
  Create --> Concept[Concept / design docs<br/>uploaded as project docs]
  Inv --> Approve1[Human approves<br/>knowledge sources]
  Concept --> Approve1
  Approve1 --> Analyze[Project analysis - see 5]
  Analyze --> Config[Proposed project configuration:<br/>team, tools, validation, roadmap]
  Config --> Approve2[Human review<br/>accept / edit / reject parts]
  Approve2 --> Active[Registered, conversation + planning<br/>per operator permissions;<br/>execution still off]
```

Onboarding never enables execution. It writes only platform storage, plus, for a new project, an empty root the user confirmed. Existing onboarding is `python -m backend.onboard` (heuristic, metadata-only, [IMPLEMENTATION.md](IMPLEMENTATION.md)).

## 5. Design document analysis

```mermaid
flowchart TB
  Docs[Approved docs / concept text] --> Sect[Deterministic sectioning + hashing<br/>unchanged sections skipped]
  Repo[Repository metadata:<br/>manifests, languages, frameworks, tests] --> Stack[Deterministic stack detection]
  Sect --> Extract[Model call per changed section batch:<br/>requirement candidates + citations]
  Extract --> Validate[Schema validation<br/>citation must resolve to section hash]
  Stack --> Merge
  Validate --> Merge[Requirement set vN]
  Merge --> Classify[Classify: functional / nonfunctional /<br/>creative / technical / constraint]
  Merge --> Gaps[Gaps, contradictions, ambiguities,<br/>open decisions]
  Classify --> Complexity[Complexity assessment]
  Gaps --> Questions[Questions for the studio director]
```

- Requirements carry stable IDs (`R-<slug>`), a source citation (`source#anchor@hash`), a classification, a status (`confirmed`, `proposed`, `unresolved`, `superseded`) and an owner. Only the human can mark a requirement confirmed.
- Contradictions are surfaced, never resolved by the model. Authority tiers follow `agent-design/PROJECT_KNOWLEDGE.md` §5.
- Re-analysis is incremental: only sections whose hash changed are sent to a model.

## 6. Dynamic team composition

```mermaid
flowchart LR
  Req[Requirement set vN<br/>+ stack + complexity] --> Need[Required capabilities<br/>deterministic map from<br/>classification + stack tags]
  Reg[(Global registry<br/>capability tags)] --> Match[Match capabilities to profiles]
  Need --> Match
  Match -->|covered| Reuse[Reuse profile]
  Match -->|covered, project knowledge differs| Custom[Project addendum]
  Match -->|uncovered| Gap[Capability gap<br/>with requirement IDs]
  Gap --> Propose[Profile proposal - see 3]
  Reuse --> Team[Proposed team version]
  Custom --> Team
  Propose --> Team
  Team --> Human[Human approval]
```

The capability map (classification and stack tags to capability tags) is deterministic data. A model call is used only to draft addenda or new profile text. A smaller team is preferred: a capability already covered by an assigned profile never adds another.

## 7. Managed project roadmaps

Void Foundry's own milestones A–G ([MILESTONE.md](MILESTONE.md)) describe building the platform. Every managed project gets its **own** roadmap, generated from its requirements and unrelated to A–G. A tactical game might get *core mechanics, characters, combat, environments, multiplayer, optimization, release*. An analytics app might get *data ingestion, metrics model, API, dashboards, auth, deployment*.

```mermaid
flowchart LR
  Req[Requirement set vN] --> Gen[Roadmap generation<br/>one model call + validation]
  Gen --> RM[Roadmap vK<br/>milestones -> features -><br/>acceptance criteria -> requirement IDs]
  RM --> Human[Human approval]
  Human --> Plans[Main Chat development plans<br/>tasks cite roadmap items]
  Change[Requirement change<br/>in chat or docs] --> Impact[Deterministic impact analysis:<br/>trace links + fingerprints]
  Impact --> Patch[Roadmap patch vK+1<br/>only affected items revised]
  Patch --> Human
```

- Roadmaps reuse the plan machinery in `backend/app/plans.py`: strict schema, patches, fingerprints that include upstream items, and approvals that a change invalidates.
- Traceability chain: requirement → roadmap milestone/feature → plan task → execution → patch → validation. Each link is an ID stored by deterministic code.
- A requirement change marks only dependent items as affected. The model is asked to revise those items only.

## 8. Task-level agent selection

```mermaid
flowchart TB
  Task[Approved plan task] --> Role{Task already names<br/>a team role?}
  Role -->|yes| Check[Role in approved team<br/>and execution.roles?]
  Role -->|no| Rules[Deterministic selector:<br/>path classes, task kind,<br/>capability tags]
  Rules -->|single match| Check
  Rules -->|ambiguous| Orch[One orchestrator call<br/>choose among candidates only]
  Orch --> Check
  Check -->|no| Block[Blocked: needs team or<br/>policy change by human]
  Check -->|yes| Contract[Task contract:<br/>one implementer<br/>+ reviewer only if policy requires]
```

Default is one specialist per task. Additional reviewers or leads join only when the validation profile or a protected path class requires them, or when F's measurements show they pay for themselves.

## 9. Execution and validation workflow

```mermaid
flowchart LR
  Contract[Task contract<br/>version-bound approval] --> Lease[Write-scope lease]
  Session[Workbench session - C.5] --> Lease
  Lease --> WS[Own worktree and branch<br/>or isolated worker]
  WS --> Spec[Agent tool loop<br/>read, edit, run tests, iterate]
  Spec --> Gate[Exit gate<br/>platform diff, scope, protection,<br/>size, secrets, hash]
  Gate --> Val[Independent validation - D<br/>fresh workspace]
  Val --> Rev[Independent review - D]
  Rev -->|evidence, rounds left| Fix[Back into the same session - D<br/>2 rounds synthetic, 0 managed]
  Fix --> Spec
  Rev --> Human[Human change approval - D]
  Human --> Apply[Conflict-safe apply<br/>+ post-integration validation - D]
```

C ends at the hashed patch. The agent's own test runs inside its loop improve the patch but are not evidence; D re-runs validation independently. Applying to a real tree is D and stays disabled (`apply_changes: Literal[False]`) until D is verified and G activates a project.

## 10. Context retrieval

```mermaid
flowchart LR
  Msg[Request] --> Terms[Term extraction]
  Terms --> FTS[(Per-project FTS<br/>approved sources only)]
  FTS --> Rank[Rank + caps:<br/>sections, chars, decisions]
  Carry[Sections cited by last answers<br/>or current plan] --> Rank
  Struct[Structured knowledge:<br/>requirements, roadmap items,<br/>team roster summaries] --> Rank
  Rank --> Env[Escaped envelopes<br/>stable source IDs]
  Hist[Recent turns<br/>or summary] --> Env
  Env --> Prompt[Prompt within budget]
```

Implemented today for Markdown and history ([ORCHESTRATION.md](ORCHESTRATION.md) Context). B.5 adds structured requirement and roadmap records and freshness flags so prompts reference IDs instead of re-sending documents.

## 11. Human approval boundaries

```mermaid
flowchart TB
  subgraph Human-only decisions
    H1[Knowledge sources]
    H2[Requirement confirmation<br/>and open decisions]
    H3[New profile approval]
    H4[Project team version]
    H5[Project roadmap version]
    H6[Plan version, each task,<br/>activation]
    H7[Change approval - D]
    H8[Tool / MCP grants - E]
    H9[Managed project activation - G]
    H10[Model-call budget]
  end
  Model[Model output] -->|can only propose| H2 & H3 & H4 & H5 & H6
  Model -. never .-> H1 & H7 & H8 & H9 & H10
```

Approvals record intent and bind to a content hash. Any change to the bound content invalidates them. No approval route accepts provider output. Permission switches stay in the operator catalog and environment, never in the UI or in model output.

## 12. Token efficiency rules

These apply to every milestone. Each milestone spec lists its own measures.

1. **Deterministic first.** Routing, selection, validation, diffs, impact analysis and status are application code. Known commands never call a model (implemented: `/help`, `/agents`, `/plan`, `/search`, `@role`).
2. **One agent when one suffices.** No orchestrator call for direct assignments. No multi-agent fan-out without a validation or policy reason.
3. **Send references, not documents.** Prompts carry ranked sections, structured records and IDs. Never whole design documents, repositories, registries or full histories. Team rosters send IDs, names and short missions only.
4. **Incremental work.** Analysis, indexing and roadmap revision process only changed sections or affected items, keyed by hash and fingerprint.
5. **Compact handoffs.** Task contracts and upstream patch summaries are structured and capped; specialists do not receive the conversation.
6. **Budgets everywhere.** Prompt character caps, per-process call budget (`VF_MODEL_CALL_BUDGET`), per-task attempt and timeout limits. Token budgets are added once usage is recorded per call (B.5, F).
7. **Measure.** Record provider-reported usage per call. F compares single- versus multi-agent and context strategies before any added complexity becomes default.

## 13. Agent runtime and workbench

Full design: [AGENT_RUNTIME.md](AGENT_RUNTIME.md). Summary:

* Agents (Claude Code, Codex) run with their own tool loop. Default trusted local mode: each agent in its own Git worktree and branch on Windows, with the operator's own CLI and MCP setup; the human merges. Optional isolated mode: the WSL2 worker with no Windows drives, no interop and allowlisted egress.
* One runtime serves two drivers: the **workbench**, a general UI where a person works with an agent (image paste, live tool timeline and diffs, interrupt and steer, plan mode, approvals, sessions, checkpoints), and the **task runner**, which runs approved plan tasks from contracts.
* Every session or task ends at the exit gate, which turns the workspace diff into a checked, hashed patch. Nothing reaches a real tree without D's validation and a human decision, and G's activation for managed projects.
* The planning orchestrator in Main Chat stays tool-less: it is the cheap path for questions and plans.
