# vf-worker

Setup files for the isolated agent worker (docs/AGENT_RUNTIME.md §3, Milestone C4).
`setup.ps1` imports an operator-supplied root filesystem as the WSL2 distribution
`vf-worker`, installs these scripts root-owned under `/opt/vf`, and prints the `vf-check`
isolation report. `backend/app/worker.py` launches only these scripts and the allowed CLIs,
always through `wsl.exe --exec` without a shell.

| Script | Runs as | Purpose |
|---|---|---|
| `vf-check` | root | Isolation report (JSON) |
| `vf-workspace-in` | root | Workspace clone (as the project user) and root-only gate repository from a bundle on stdin |
| `vf-workspace-apply` | root | Upstream patch into workspace and gate index |
| `vf-workspace-tree` | root | Start tree of the gate index |
| `vf-workspace-diff` | root | Raw, numstat and binary diff against the gate repository |
| `vf-workspace-discard`, `vf-workspace-list` | root | Cleanup and orphan listing |
| `vf-run`, `vf-kill` | project user, root | Start an allowed program in its own process session; kill that session |
| `vf-mock-write` | project user | Mock adapter's edit tool |

Status: written, **not yet executed**. No distribution exists until the operator runs `setup.ps1`.
The egress proxy is not built; `nftables.conf` denies all egress, so only the mock adapter can run.
CLI installation (pinned Claude Code and Codex versions) and per-project sign-in come with the adapters.
