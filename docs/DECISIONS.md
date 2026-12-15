# Decisions

- Use separate sibling roots for the platform, workspaces and projects. This removes parent Git and build exclusions and makes project boundaries explicit. See MULTI_PROJECT.md.
- Use CLI processes instead of API SDK billing. This matches the installed accounts and exposes JSON event streams. Flags vary by release, so verify installed help on upgrades.
- Use Windows Job Objects through pywin32. Killing only the wrapper could orphan descendants. Failure to assign the job prevents provider startup.
- Use SQLite with explicit migrations for local ownership and simple backup. A server database and queue would add unnecessary operations. Multiple writers and crash recovery are deferred.
- Use LangGraph only for deterministic transitions. Model loops would expand authority before isolation and validation are proven.
- Retain Vite 6 for installed Node 20.17 and use Vitest 4.1.12 after audit findings in the older test runner. No change to the requested stack. Avoid empty future modules and CI assumptions.
