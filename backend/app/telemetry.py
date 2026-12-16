"""Token telemetry in one shape for every provider (docs/BENCHMARKS.md).

Providers report different things. Claude Code reports uncached input, cache writes and cache
reads separately, and an estimated cost from the CLI. Codex reports total input with the cached
part included, no cache writes and no cost. A metric a provider does not report is None and
listed under `unavailable`; nothing is estimated here.
"""
NUMERIC = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
           "cached_input_tokens", "reasoning_output_tokens", "total_tokens", "requests", "usage_updates")
FIELDS = ("uncached_input", "cache_write", "cache_read", "output", "reasoning_output", "requests",
          "turns", "cli_cost_usd")


def accumulate(total: dict | None, turn: dict) -> dict:
    """Session usage: the sum of each turn's usage. CLI cost estimates are kept per turn,
    because whether a CLI reports them per turn or per process is not established."""
    out = dict(total or {})
    for key in NUMERIC:
        if type(turn.get(key)) is int:
            out[key] = out.get(key, 0) + turn[key]
    cost = turn.get("cli_cost_usd")
    cost = cost if isinstance(cost, float) else None
    if cost is not None or "cli_cost_usd_by_turn" in out:  # only for providers that report a cost
        earlier = out.get("cli_cost_usd_by_turn") or [None] * out.get("turns", 0)
        out["cli_cost_usd_by_turn"] = [*earlier, cost]
    out["turns"] = out.get("turns", 0) + 1
    return out


def normalize(provider: str | None, usage: dict | None) -> dict:
    u = usage or {}
    get = lambda k: u.get(k) if type(u.get(k)) is int else None  # noqa: E731
    t = dict.fromkeys(FIELDS)
    t.update(output=get("output_tokens"), reasoning_output=get("reasoning_output_tokens"), turns=get("turns"))
    if provider == "claude":
        t.update(uncached_input=get("input_tokens"), cache_write=get("cache_creation_input_tokens"),
                 cache_read=get("cache_read_input_tokens"), requests=get("requests"))
        costs = u.get("cli_cost_usd_by_turn") or []
        if len(costs) == 1 and isinstance(costs[0], float):
            t["cli_cost_usd"] = costs[0]
    elif provider == "codex":
        total, cached = get("input_tokens"), get("cached_input_tokens")
        t.update(cache_read=cached, uncached_input=total - cached if total is not None and cached is not None else None)
    else:
        t.update(uncached_input=get("input_tokens"))
    t["unavailable"] = [k for k in FIELDS if t[k] is None]
    return t
