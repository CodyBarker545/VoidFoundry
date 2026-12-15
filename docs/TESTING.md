# Verification

Run from VoidFoundry after setup. Stop existing dev servers before verify.py.

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe -m alembic check
npm test --prefix frontend
npm run build --prefix frontend
.\.venv\Scripts\python.exe scripts/verify.py
git rev-parse --show-toplevel
git fsck --full
git -C ../Game ls-files VoidFoundry
~~~

The last command should print nothing. The startup check uses ports 5173 and 8000, tests the HTML, transformed module and proxied health, registry, project and real provider probes, then terminates the servers. Automated tests use temporary SQLite databases, fixtures and local Python child processes. If Windows denies junction creation the test examines an existing profile junction with lstat only. Vitest renders the app against mocked responses.

## Optional model use
Only after the operator reviews credentials, permissions and possible charges, choose one command. Never run these in CI.

~~~powershell
.\.venv\Scripts\python.exe -m backend.smoke codex --approve-model-use
.\.venv\Scripts\python.exe -m backend.smoke claude --approve-model-use
~~~

Each uses a single fixed prompt, no retries, a 30-second execution deadline, and a disposable Git repository inside D:/SoftwareEng/VoidFoundryWorkspaces/scratch. The expected answer is OK. The smoke tool checks task and execution status, approval, event order, session UUID, final answer and text redaction against a fresh SQLite database inside the disposable Git metadata. It prints event kinds, status, fixed error codes, session verification, event count and available token counts. It deletes the database with the repository. Codex smoke mode uses --ephemeral. CLI-owned histories can persist. A successful run would verify one interaction, not continuation, project permissions or implementation quality.

