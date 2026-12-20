# Project setup and activation

Keep Void Foundry, managed repositories and `VoidFoundryWorkspaces` in separate, non-overlapping directories. Use a disposable clone for first-time verification. Trusted local sessions use Git worktrees under `VoidFoundryWorkspaces`.

## Link or create a project

1. Open **Projects** and select **Link folder** for an existing folder or **New project** to create one. A linked folder must be a valid independent path. The app refuses reserved locations, links and overlapping roots.
2. Review the work switch and provider selection. Link/New defaults the work switch on. Disable it for a project you only want to register. Enabling it grants conversation, planning and agent execution for the selected providers at registration.
3. Choose **Preview**. It reports Git status and any setup problems without writing. Review any first-commit file list and confirm the settings. If the preview becomes stale, preview again.
4. Confirm and choose **Add project**. New projects receive a README. When you authorize Git setup for a folder without Git, Foundry initializes `main`, creates a minimal ignore file if needed and makes the first commit. It refuses setup when eligible files are too large or have credential-looking names. Review the intended contents yourself.

## Existing projects

The operator owns `backend/projects.json`. To change access for an existing project, edit its catalog settings and restart the backend. Readiness reports checks and risks. Use **Projects** to inspect the registration and **Sessions** to begin work. The older create/register flow under `VF_PROJECTS_PARENT` can create an empty concept root and registers it with execution disabled.

If registration is interrupted, inspect the folder and catalog before retrying. SQLite IDs follow the canonical registered root. Removing a catalog entry hides its records without erasing them. Protect database, knowledge caches and backups as local project data.

Agent edits happen in a session worktree. Confirmed initialization and merges can write to the managed checkout. Asset link mode can expose shared assets to writes. Review the [authority and isolation boundaries](SECURITY.md) before enabling execution.
