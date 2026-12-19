# Void Foundry
Nullspace Studios · Windows · local-first AI development studio

Open D:\SoftwareEng\VoidFoundry as its own Git workspace. Use D:\SoftwareEng\VoidFoundryWorkspaces for disposable runs and evidence. See [project registration and isolation](docs/MULTI_PROJECT.md).

## What is built
Per-project Main Chat with an orchestrator that proposes structured plans; approval of plans and tasks; execution of approved tasks by Claude Code or Codex in trusted local mode, each in its own Git worktree and branch; an interactive agent workbench (sessions, live tool timeline, approvals, diffs, `/review`); platform validation, independent review, bounded correction, change approval bound to the patch hash, conflict-safe merge and rollback; read-only settings, analytics, resources and audit pages. Almost all of this is mock-verified; real provider evidence is limited to a few supervised runs on disposable repositories. Agents never push or merge, and real projects stay execution-disabled until the operator completes the activation checklist. Status per milestone is in [docs/MILESTONE.md](docs/MILESTONE.md); evidence is in [docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md).

## Setup
Use Windows x64, Python 3.13, Node 20.17 or newer, npm and Git. Run from this folder in PowerShell. Skip installation if using the verified local installation.

~~~powershell
New-Item -ItemType Directory -Force ..\VoidFoundryWorkspaces | Out-Null
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
npm ci --prefix frontend
npm ci --prefix tools
.\.venv\Scripts\python.exe -m alembic upgrade head
~~~

The tools lock installs the native Claude CLI under tools. Codex uses the installed Windows x64 npm distribution. For other native Codex locations set VF_CODEX_EXE in the launching shell as shown in .env.example. No secrets belong here. See [provider setup](docs/PROVIDER_INTEGRATION.md) for manual login.

## Start
One command: `.\scripts\start.ps1`. It runs the preflight check, runs `alembic upgrade head`, starts the backend and the frontend dev server as two child processes with logs in var/logs, and prints the URL (http://127.0.0.1:5173). Ctrl+C stops exactly those two process trees. `.\scripts\start.ps1 -Production` builds the frontend once (`npm run build`) and the backend serves it at http://127.0.0.1:8000 (`VF_SERVE_FRONTEND=1`, off by default), so only one process runs.

The preflight can also run alone: `.\.venv\Scripts\python.exe -m backend.app.doctor [--json] [--production]`. It is read-only and never calls a model. Each check is ok, warn or fail with a one-line fix, and the exit code is 1 on any fail. It checks the Python version and packages, the database (path and migration state, never upgraded), node, npm, frontend/node_modules and frontend/dist, the claude and codex CLIs (`--version` only, against the adapters' verified versions), the workspaces folder (writable) and free disk space, ports 8000 and 5173, the VF_MODEL_CALL_BUDGET value, and each catalog project's execution setting.

The manual way:

After migration setup, run .\.venv\Scripts\python.exe scripts/verify.py --serve to start both servers with health checks. Press Ctrl+C to stop them.

Alternatively, in two PowerShell terminals from this directory run these commands separately.

~~~powershell
.\scripts\backend.ps1
.\scripts\frontend.ps1
~~~

Open http://127.0.0.1:5173 and use Refresh after signing in. Expand an agent to inspect limits. Ctrl+C stops each server. The backend script upgrades the local schema before serving at http://127.0.0.1:8000/api/health. If script execution is restricted, run the migration above, then use the commands below in separate terminals.

~~~powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
npm run dev --prefix frontend
~~~

The UI never writes to a managed project's tree: agent work happens on `vf/<session>` branches in worktrees under VoidFoundryWorkspaces, and only the operator's merge click changes a target branch (and only for projects the operator has activated). There is no autonomous scheduling, playtesting or game streaming. Status and open work: [roadmap and milestone status](docs/MILESTONE.md). See [testing](docs/TESTING.md), [architecture](docs/ARCHITECTURE.md), [security](docs/SECURITY.md), [game inventory](docs/PAWNS.md), [decisions](docs/DECISIONS.md) and [roadmap](docs/MILESTONE.md).
