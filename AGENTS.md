# Repository standards

Work in the independent D:\SoftwareEng\VoidFoundry Git root. Verify the root before writing or staging. Use the sibling VoidFoundryWorkspaces for temporary runs. Managed projects are separate repositories. Do not change them without explicit authorization.

Use typed contracts, small reviewable modules and migration revisions. Keep CLI specifics inside providers. Changes to capabilities require installed help evidence and failure tests. No provider output may select executables, approve work, extend scope or skip validation. Read docs/SECURITY.md and docs/AGENT_STANDARDS.md.

Run docs/TESTING.md checks. Use synthetic fixtures and disposable repositories. Never invoke a model, upload files, add API billing, publish, commit or merge without explicit authorization. Never print credentials, raw CLI streams or environments. Document decisions, behavior changes and verification gaps.

For milestone work read docs/MILESTONE.md, then only the relevant docs/milestones/MILESTONE_*.md and the documents it lists as prerequisites. Record verification in docs/IMPLEMENTATION.md.
