# Open work and verification gaps

See [MILESTONE](MILESTONE.md) for priorities and [IMPLEMENTATION](IMPLEMENTATION.md) for merged evidence.

| Work | Current state | Remaining work |
|---|---|---|
| T-CODEX-BOARD | Merged at `ce37514` with Fix Needed review. The follow-up uses client-owned dynamic tools on Codex CLI 0.178.0. Approved live note and resumed comparison turns passed. | Final cross-provider re-review pending. On 2026-12-21, after the review gap was presented, the operator authorized proceeding to main with “its okay push to main.” Generic MCP elicitation remains refused. |
| T-CODEX-IMAGES | Merged with a successful supervised image turn at `ce37514`. Local follow-up checks the encoded request before spending a model call and clears queued images on early failure. | Independently review the follow-up. |
| T-PLAN-APPROVE | Merged in `1ec21fa` under the operator's transitional instruction to “get all the working parts onto main.” A supervised positive control passed at `d26a258`. The independent verdict was Fix Needed. | Resolve the delivery-failure and mode-state mismatch. The operator deferred this until Claude is available for verification. See `review-d26a258-codex.md`. |
| Board file overlap | Merged and verified on `6e7e7ad` | Original Claude finding unavailable. Record any future review separately from the successful browser recheck. |
| T-SUITE-9 | Known push-prevention gaps recorded by strict expected failures | Decide the structural guard. See [Security](SECURITY.md#trusted-local-execution). |
| T-DIR-7 and T-DIR-8 | Deferred product work | Project setup through chat and game screenshots remain optional follow-ups. |

[Prior tickets, execution records, failed gates and review exceptions](evidence/2026-12-20-tickets.md).
