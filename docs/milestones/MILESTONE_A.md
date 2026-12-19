# Milestone A — Foundation and architecture

Status: `[x]` completed, with open items carried to later milestones. [Master roadmap](../MILESTONE.md).

## Purpose
Give Void Foundry an independent, secure, testable base that can manage several projects and talk to AI providers without granting them authority.

## Expected user experience
The operator opens the dashboard on loopback, sees registered projects, provider availability and sign-in state, and the agent registry. Nothing in the dashboard can change a project or run an agent.

## Prerequisites
None. Read [AGENTS.md](../../AGENTS.md), [SECURITY.md](../SECURITY.md), [MULTI_PROJECT.md](../MULTI_PROJECT.md), [DECISIONS.md](../DECISIONS.md).

## Functional requirements
| Status | Requirement | Evidence |
|---|---|---|
| `[x]` | Independent repository at `D:\SoftwareEng\VoidFoundry`, sibling `VoidFoundryWorkspaces`, managed projects as separate siblings | [IMPLEMENTATION.md](../IMPLEMENTATION.md) A; `git rev-parse --show-toplevel` |
| `[x]` | Multi-project catalog with stable IDs, overlap and reserved-root rejection | `backend/projects.json`, `backend/app/projects.py`; `test_registry_and_project`, `test_catalog_limits` |
| `[x]` | Provider integrations (Claude Code, Codex, labelled mock) with status probes | `backend/app/providers.py`; `test_claude_status`, `test_stream`, `test_contract` (mock) |
| `[~]` | Real provider verification | Claude: real smoke passed. Codex: real smoke timed out, then failed with a protocol error ([PROVIDER_INTEGRATION.md](../PROVIDER_INTEGRATION.md)) |
| `[x]` | Persistence in SQLite with Alembic migrations | `backend/app/database.py`, `backend/migrations/versions/` |
| `[x]` | Security foundations: loopback, trusted hosts, origin and header checks, path checks, job objects, scrubbed environments | `backend/app/main.py:79`, `policy.py`, `process.py`; `test_junction`, `test_job_terminates_descendants`, `test_bad_payload_and_env` |
| `[x]` | Agent architecture | 13 profile snapshots with SHA-256 in `backend/profiles.json`; design package in `docs/agent-design/`; three legacy diagnostic roles in `backend/agents.json`. Dynamic registry moved to B.5 and done there (profile revisions, versioned project teams) |
| `[x]` | Typed contracts | Strict Pydantic models (`planning.py:10`, `projects.py`, `agents.py`) |
| `[x]` | Testing infrastructure | pytest, Vitest, `scripts/verify.py`, [TESTING.md](../TESTING.md) |
| `[x]` | Documentation-driven development | `docs/`, decisions log, this roadmap |

## Technical requirements
FastAPI, SQLAlchemy, Alembic, LangGraph (deterministic transitions only), Pydantic v2, pywin32; React, TanStack Query, Vite 6, Vitest 4. Windows x64, Python 3.13, Node ≥ 20.17. CLI providers, not API SDK billing ([DECISIONS.md](../DECISIONS.md)).

## Security requirements
All in [SECURITY.md](../SECURITY.md). Key invariants: no HTTP execution or configuration endpoints; provider output never selects executables, approves, extends scope or skips validation; managed projects metadata-only.

## Backend deliverables
`main.py`, `projects.py`, `providers.py`, `process.py`, `policy.py`, `agents.py`, `profiles.py`, `orchestrator.py` (diagnostic transition), `database.py`, `onboard.py`, `smoke.py`, migration `1b5a676bc9a9_foundation`.

## Frontend deliverables
Overview, Projects and Agents views in `frontend/src/App.tsx`; future pages shown disabled.

## Database requirements
Foundation tables: projects, agents, configuration versions, tasks, executions, execution events, validations, reviews, approvals.

## Agent responsibilities
Diagnostic roles only. Profiles are inert data.

## Provider requirements
Version and sign-in probes. Fixed smoke harness with `--approve-model-use`, disposable repository, 30-second deadline, no retries.

## Token efficiency considerations
No model calls in normal operation. Smoke uses a single fixed prompt.

## Automated testing requirements
Provider protocol parsing and failure categories, process cleanup, path checks, catalog validation, API boundaries. All with mock or local child processes.

## Acceptance scenarios
1. Fresh install, migrate, `verify.py` passes on default and alternate ports.
2. Invalid catalog entries block startup.
3. Game index never descends into VoidFoundry or dependencies.

## Definition of done
All `[x]` rows above with tests passing and docs current. Met on 2026-12-15 ([IMPLEMENTATION.md](../IMPLEMENTATION.md)).

## Dependencies on other milestones
None.

## Current implementation status
Complete for its scope. Re-verified 2026-12-15: provider, process and database tests pass.

## Remaining work
- Codex real streaming verification: record allowlisted frame types and parse-failure reasons, add fixtures, then one approved call (carried to F provider management, or earlier if Codex is needed as a chat provider).
- Decide when the three legacy diagnostic roles in `agents.json` are retired in favour of the registry (B.5).
- Done (2026-12-19 check): the stray UTF-16 line in `README.md` was removed in `3a9b7e9` (T-BE-31); the file is valid UTF-8 with 0 NUL bytes (3,297 bytes, checked by script).

## Known blockers
None.
