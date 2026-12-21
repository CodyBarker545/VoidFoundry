# Open work and verification gaps

See [MILESTONE](MILESTONE.md) for priorities and [IMPLEMENTATION](IMPLEMENTATION.md) for merged evidence.

| Work | Current state | Remaining work |
|---|---|---|
| T-CODEX-BOARD | Merged with a supervised positive control at `ce37514`; independent verdict Fix Needed | Establish exact board approval and completion provenance and correct warning redaction. See `review-ce37514-codex.md`. |
| T-CODEX-IMAGES | Merged; one supervised image turn succeeded at `ce37514` | Check full serialized input limits and cleanup on early failures from the same review. |
| T-PLAN-APPROVE | Merged in `1ec21fa` under the operator's transitional instruction to “get all the working parts onto main.” A supervised positive control passed at `d26a258`. The independent verdict was Fix Needed. | Resolve the delivery-failure and mode-state mismatch. The operator deferred this until Claude is available for verification. See `review-d26a258-codex.md`. |
| Board file overlap | Merged and verified on `6e7e7ad` | Original Claude finding unavailable. Record any future review separately from the successful browser recheck. |
| T-SUITE-9 | Known push-prevention gaps recorded by strict expected failures | Decide the structural guard. See [Security](SECURITY.md#trusted-local-execution). |
| T-DIR-7 and T-DIR-8 | Deferred product work | Project setup through chat and game screenshots remain optional follow-ups. |

[Prior tickets, execution records, failed gates and review exceptions](evidence/2026-12-20-tickets.md).
