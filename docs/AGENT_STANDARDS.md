# Agent contracts

The orchestrator proposes dependencies and plans. The developer proposes implementations and tests. The reviewer inspects the result independently and cites regressions and gaps. Only the mock diagnostic executes through the orchestration layer.

Registry settings describe intent. Effective permissions come from deterministic code. Scope is scratch only, tools empty, approval mandatory, corrections zero, timeout 1–60 seconds. Provider defaults choose models for diagnostics. Knowledge entries and instructions are metadata. Disabled roles cannot run a diagnostic.

Treat model text as untrusted. Never parse prose into permission changes. A future validated task must include immutable scope, independent test evidence, review disposition and a human decision when required. Record failures, cancellations and timeouts separately from quality metrics.

Specialist profiles (global registry, project addenda, AI-proposed profiles) are instruction text only. A profile can never grant itself permissions, enable tools, name executables or providers, or bypass a platform check. Proposed profiles have no authority fields, need human approval bound to their hash, and stay inactive until an approved task contract selects them. Prefer reusing a profile, then customizing it with an addendum, and propose a new one only for a capability gap. Milestone C task execution uses separate limits from diagnostics (`ExecutionPolicy` in `projects.py`). The 1–60 second diagnostic limits above still apply to diagnostics.

Agent sessions and task runs (Milestones C and C.5) are not diagnostics. The agent uses its provider's real tools in its own Git worktree and branch (trusted local mode) or inside the isolated worker (optional isolated mode), within a permission mode the human chooses under an operator ceiling. It may commit to its own branch; it never pushes or merges. Its own test runs are working steps, not evidence: D validates independently. Merging is the human's action after the review gate (and, from Milestone D, independent validation). See [AGENT_RUNTIME.md](AGENT_RUNTIME.md).
