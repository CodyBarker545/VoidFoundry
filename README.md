# Void Foundry

Void Foundry is a local Windows app for running Claude Code and Codex sessions. Open **Sessions** to select a project, follow the provider's conversation and approval requests, and inspect session outputs on a whiteboard. The board can show notes, images, 3D models, code, diffs, PDF and Word documents.

[Start a session and use the board](docs/guides/session-and-board.md) · [Documentation index](docs/README.md) · [Verification and known gaps](docs/IMPLEMENTATION.md)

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

Run `.\scripts\start.ps1` from the repository root and open the URL it prints (normally http://127.0.0.1:5173). The script checks the installation, migrates the database and starts both servers. Press Ctrl+C to stop them. Use `.\scripts\start.ps1 -Production` to build the frontend and serve it through the backend on port 8000.

Use **Projects** to link a checkout or create a project, then open **Sessions** and choose **New session**. Provider sign-in and a positive `VF_MODEL_CALL_BUDGET` are needed for real turns. Follow the [project setup guide](docs/MULTI_PROJECT.md) before enabling agent work, and keep the app on loopback. [Security boundaries](docs/SECURITY.md)
