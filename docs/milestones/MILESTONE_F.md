# Milestone F — Operational completion and optimization

Status: `[~]` partially implemented: read-only and first slices of project configuration, resources, usage analytics, audit, recovery, workflows and templates exist (mock or synthetic evidence only); everything else pending. [Master roadmap](../MILESTONE.md). Design input: `agent-design/AGENT_EVALUATION.md`.

## Purpose
Finish the application for daily studio use and prove, with measurements, which orchestration strategies are worth their cost.

## Expected user experience
Every navigation page works. The operator manages agents, projects, providers and settings, sees token usage and agent performance, runs benchmarks, reviews the audit log, and starts the app with one command.

## Prerequisites
D for evaluation of verified tasks; E for tool management pages. Read `agent-design/AGENT_EVALUATION.md` §1–4.

## Functional requirements
| Status | Requirement |
|---|---|
| `[ ]` | Complete remaining pages (Knowledge, Analytics, Settings and any still disabled) 2026-12-16: Knowledge search, read-only Settings and first-slice Analytics are in place (mock-tested); Overview-level and management pages remain open. |
| `[ ]` | Agent management (registry, revisions, proposals, team versions; read-only for authority fields) 2026-12-17: read-only first slice built (T-BE-15): `GET /api/agents`, `GET /api/agents/{role}/revisions`, `GET /api/projects/{id}/team/versions` and an Agents page (authority fields locked, revision change summaries without prompt text, team versions with current/proposed/superseded/rejected status). Not done: editing, proposing or activating agent or profile revisions, revision authorship (the tables record none; revisions are operator-seeded), per-project agent overrides. Row stays open pending review. |
| `[~]` mock | Project configuration management (operator workflow; permission changes separately gated) 2026-12-17: Projects page Configuration panel (T-BE-19), now the only configuration UI: part versions and history, pending changes with impact and confirm before approve or reject, team, item and advanced JSON edits through the edit route; the provider allowlist is shown locked. Not done: decision time and approver are not in the overview, no permission-change workflow, not checked against a running backend. 2026-12-19: partial. Evidence: `frontend/src/projects/ConfigPanel.tsx`, mounted at `Projects.tsx:178` (T-BE-19, `cc3d082`); mock only. |
| `[ ]` | Settings 2026-12-16: read-only first slice (workspace, providers, project execution policy, secret-like fields shown as hidden). The tasks policy does not report validation profile, correction rounds or review policy, so those rows appear only if a backend adds them; no editing exists by design. |
| `[ ]` | Provider management, including Codex real streaming verification 2026-12-17: read-only overview built (T-BE-16): status, CLI fixture verification, allowlists, 7-day failure reasons, budget, in Settings. Not done: provider configuration controls, real Codex streaming verification. |
| `[~]` mock | Resource monitoring (disk use of workspaces, running processes) 2026-12-17: read-only slice built (T-BE-13): `GET /api/resources` sizes the worktree and workspace folders (bounded), links them to sessions, marks orphans, lists the platform's tracked processes, and Settings shows it with a Refresh button. Not done: cleanup (manual for now), pid and start times for adapter processes, WSL worker workspaces, history. 2026-12-19: partial (read-only monitoring built, cleanup and history missing, as listed). Evidence: `backend/app/resources.py:236` (`GET /api/resources`), `Settings.tsx:81`, `test_resources.py`; mock only. |
| `[~]` mock | Token usage analytics per call, task, project, provider and role 2026-12-16: first frontend slice only (sessions per project, provider and model from the existing listing, mock-tested); per call, task and role analytics and the backend `analytics.py` remain open. 2026-12-17: `analytics.py` and `GET /api/projects/{pid}/analytics/usage` (group by provider, model, role, task, kind, day; since/until; chat, analysis, task, session, review and manual review calls) and a "Token usage" section in `Analytics.tsx` built and tested on synthetic data. Open: per-call listing, cross-project view, role from non-task sessions, and a real-provider check; the row stays `[~]` until then. 2026-12-19: partial (per-project aggregation built; real-provider check, per-call listing and cross-project view missing). Evidence: `backend/app/analytics.py:163`, `test_analytics.py`; synthetic data only. |
| `[ ]` | Agent performance evaluation 2026-12-17: foundation only (T-BE-20): `evaluation_runs` and `benchmark_results`, a suite format with a two-task synthetic smoke suite, an operator command that runs one single-agent session per task and repetition and runs the suite's verification commands, and read-only `GET /api/evaluation/runs[/{id}]`. Mock adapter only; no benchmark results exist yet and no real provider has run. Read-only Benchmarks section on the Analytics page (T-BE-21): runs table with paging, run detail, same-suite comparison (mocked-fetch tests only; not seen against a live backend). |
| `[ ]` | Workflow performance evaluation |
| `[ ]` | Single-agent versus multi-agent benchmarking, starting from D's single-agent baseline; decides whether B.5's deferred team features return 2026-12-17: the runner records strategy `single-agent` (T-BE-20, mock-tested); no multi-agent strategy, no real run and no comparison yet. |
| `[ ]` | Tool loop versus legacy tool-less mode: cost and quality per verified task |
| `[ ]` | Agent and model comparison: cloud agents, ACP agents and local models on the same benchmark tasks (verified-task rate, time, tokens); decides defaults per task type and whether direct adapters can be retired for ACP. 2026-12-17: the comparison view exists for runs of one suite (T-BE-21); no cloud, ACP or local-model runs exist yet. |
| `[ ]` | Context efficiency evaluation (including summarization vs trimming, OD5, and provider compaction in agent sessions) |
| `[ ]` | Agent assignment accuracy (task-level selector vs human judgment) |
| `[~]` mock | Security auditing (tamper-evident audit log) 2026-12-17: hash-chained append-only audit log of operator actions with list and verify routes (T-BE-17). Settings now has an Audit log section (list, action filter, Older paging, Verify chain; T-BE-18). T-BE-27: revert (human and automatic), manual review request and run create, cancel, resume, reexecute are audited too. Not done: external anchoring of the chain head, auditing configuration and permission changes. 2026-12-19: partial. Evidence: hash chain and `verify` (`backend/app/audit.py:110`, route `audit.py:171`), `frontend/src/settings/AuditLog.tsx`, `test_audit.py`, `test_audit_coverage.py`; mock only. Missing: external anchoring, configuration and permission audit (as listed). |
| `[~]` mock | Recovery procedures (documented and tested) 2026-12-17: [RECOVERY.md](../RECOVERY.md) written (T-BE-22): restart mid-run, orphan worktrees and workspaces, failed integrations, database backup and restore, audit verify, provider failures, call budget, accidental deletion of VoidFoundryWorkspaces. `test_recovery.py` (6 tests) covers startup reconciliation, orphan cleanup, manual Git cleanup, file-copy restore with migration and audit verify; other claims cite existing tests. Open: gaps listed in the runbook (locked workspace file during `recover()`, no merge-versus-record reconciliation, migration atomicity untested, call budget resets on restart); nothing run against a real `var/foundry.db`. 2026-12-19: partial. Evidence: `docs/RECOVERY.md` and `backend/tests/test_recovery.py`; mock only, never run against a real `var/foundry.db`; runbook gaps remain open. |
| `[ ]` | Controlled concurrency beyond 1 only when measured safe |
| `[~]` mock | Reusable workflow management (templates of plan shapes) 2026-12-17: three built-in templates (fix-with-test, feature-with-review, refactor-safe) in backend/workflows, `GET /api/workflows`, `POST .../plan/from-workflow` storing an unapproved plan version (approval unchanged, 409 if the conversation has a plan) and a Start from workflow picker in chat (T-BE-30). Not done: user-defined or editable templates, saving a plan as a template, CSS polish, `vite build` and existing chat tests unrun in this worktree (missing `three`). 2026-12-19: partial. Evidence: `backend/workflows/` (3 templates), `GET /api/workflows` (`backend/app/workflows.py:151`), `test_workflows.py`; mock only. |
| `[~]` mock | Reusable project templates (onboarding presets) 2026-12-17: three built-in presets (python-library, web-frontend, godot-game) in backend/templates, GET /api/projects/templates, optional `template` on register, and a template select with preview on the registration form (T-BE-23). Templates set only marker, description, technologies, specialties, sections and execution limits; any authority field is rejected at load. Not done: the template origin is returned by register but not stored (the catalog model forbids extra fields and the project table has no column, so it needs a migration); templates carry no validation commands (they need absolute local program paths). 2026-12-19: partial. Evidence: `backend/templates/` (3 presets), `GET /api/projects/templates` (`backend/app/intelligence.py:70`), `test_templates.py`; mock only. |
| `[ ]` | Documentation maintenance |
| `[ ]` | Packaging and startup improvements 2026-12-17: `scripts/start.ps1` (preflight, migrate, backend and frontend with logs in var/logs, Ctrl+C stops exactly those; `-Production` serves the built frontend from the backend on port 8000 behind `VF_SERVE_FRONTEND=1`) and the read-only `python -m backend.app.doctor` (T-BE-29). Not done: installer or packaged executable, start.ps1 not run end to end by tests. |

## Technical requirements
Benchmarks run by an operator command with fixed budgets and repetitions, never by an agent. Results keyed by profile revision, provider, model and configuration version.

## Security requirements
Permission changes stay in a distinct operator workflow. Audit log is append-only and hash-chained. Analytics never show prompt text or credentials.

## Backend deliverables
`evaluation.py`, `analytics.py`, `audit.py`, settings and management routes.

## Frontend deliverables
Analytics, Knowledge, Settings and management pages.

Sprint 1 verified that Analytics displays session tool calls and denials in totals, provider and model breakdowns, and individual rows when the listing includes them. Live counter display awaits the backend addition.

## Database requirements
`evaluation_runs`, `benchmark_results`, `human_ratings`, `audit_log`, usage aggregation views. 2026-12-17: `evaluation_runs` and `benchmark_results` exist (migration `s650`); `human_ratings` is not created yet (no feature uses it).

## Agent responsibilities
None new. Measured as subjects.

## Provider requirements
Usage normalization across providers; missing usage stays absent, never estimated as fact.

## Token efficiency considerations
This milestone measures the rules in [PLATFORM_WORKFLOWS.md §12](../PLATFORM_WORKFLOWS.md#12-token-efficiency-rules): tokens per verified task, single vs multi-agent quality and cost, context size vs answer quality. Additional complexity becomes default only with measured benefit.

## Automated testing requirements
Analytics aggregation, audit chain verification, settings validation, benchmark runner budget stop.

## Acceptance scenarios
Run a small benchmark suite on synthetic projects with mock and (if approved) real providers; produce a comparison of single- vs multi-agent and of two context strategies; verify audit chain after a restart.

## Definition of done
All rows `[x]`; benchmark report recorded in IMPLEMENTATION.md with no unsupported quality claims.

## Dependencies on other milestones
D, E. Required by G.

## Current implementation status
Usage is stored per chat message and per execution; nothing aggregates it. Pages are disabled.

## Remaining work
All.

## Known blockers
Needs D for verified-task metrics.
