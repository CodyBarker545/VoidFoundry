# Phase 1 architecture

React and TanStack Query read FastAPI through a same-origin Vite proxy. GET /api/health checks the default installation's database. GET /api/workspace reads project metadata and the validated registry. GET /api/providers runs bounded native CLI probes concurrently. The health WebSocket /api/health/live sends a snapshot at connect and on request. The dashboard uses HTTP polling for health and manual refresh for providers.

backend/agents.json is operator-controlled. Startup validates unique roles, synchronizes backend/projects.json with SQLite while preserving existing IDs and stores a new configuration version when settings change. The current registry comes from disk. Historical versions remain linked by execution. Projects have independent IDs and paths. projects.index is a lazy metadata iterator, separate from startup. The game profile is documented in PAWNS.md. See MULTI_PROJECT.md for ID ownership, profile mappings and project isolation.

The Provider protocol exposes status and a synchronous stream with a cancellation signal. A request carries a bounded prompt, workspace, timeout and optional UUID. The last event conveys completion, failure, cancellation or timeout. Message bodies are ephemeral. process.py owns child lifetimes. The CLI path is internal and reachable through the explicit smoke harness only from shipped entry points.

orchestrator.py uses a LangGraph state transition node for one approved mock diagnostic. The manual provider smoke harness shares the transaction writer and transition graph with this diagnostic, using a disposable database and no project association. Task and execution start queued. A start moves them to running. Session and message events retain running. Terminal events close the run and reject further transitions. The task, approval and execution are committed before dispatch. Each ordered event and status change share a transaction. The stream cannot request a retry. Completion describes the provider exit only. Validation and review are separate tables awaiting independent producers.

SQLAlchemy enables SQLite foreign keys. Alembic owns the schema. IDs are UUID strings, times are UTC. Back up var/foundry.db with both servers stopped before upgrades. An interrupted run can remain running until operator reconciliation. There is no recovery daemon or parallel scheduler.

