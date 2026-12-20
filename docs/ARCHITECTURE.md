# Implemented architecture

## Sessions and the board

1. [App.tsx](../frontend/src/App.tsx) exposes Sessions, Projects, Changes, Validation, Knowledge, Analytics and Settings. [SessionScreen.tsx](../frontend/src/shell/SessionScreen.tsx) lays out the session picker, conversation and board. [Workbench.tsx](../frontend/src/Workbench.tsx) renders the provider event stream and approval controls.
2. [workbench.py](../backend/app/workbench.py) handles interactive session requests. [sessions.py](../backend/app/sessions.py) manages lifecycle and workspaces. The Claude and Codex adapters translate provider protocols into ordered events stored for replay. See [runtime contracts](AGENT_RUNTIME.md) for execution modes and [provider setup](PROVIDER_INTEGRATION.md) for supported CLI flows.
3. [boards.py](../backend/app/boards.py) serves board state, uploads, checkpoint-backed files and diffs. The board refreshes as session outputs are recorded. Its scene, item state and checkpoint metadata persist in SQLite. Upload bytes live in platform storage.
4. **Changes** and **Validation** surface proposed branches, validation and review results. [branches.py](../backend/app/branches.py) and [integration.py](../backend/app/integration.py) handle approval, integration and revert. The operator authorizes merge through the app or performs it manually. See [Security](SECURITY.md) for policy and enforcement.

## Application and storage

[main.py](../backend/app/main.py) composes the FastAPI routes, including the project, session, board, validation and integration surfaces. The Vite development server proxies API requests to FastAPI. With `VF_SERVE_FRONTEND=1`, FastAPI serves the frontend build.

[database.py](../backend/app/database.py) defines the SQLite models. Alembic revisions under `backend/migrations/versions` own the schema. The default database is `var/foundry.db`. Startup recovery marks interrupted work. Follow [Recovery](RECOVERY.md) for backups and interrupted operations.

Some backend chat, task and planning contracts remain for live callers or compatibility after the older navigation was retired. Consult `main.py` for mounted routes and `App.tsx` for navigation. [Current priorities](MILESTONE.md) and [dated evidence](IMPLEMENTATION.md) describe what has been verified.
