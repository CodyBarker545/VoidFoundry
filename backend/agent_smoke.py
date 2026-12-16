"""Operator-approved, single-turn ACP smoke for a disabled local registry entry."""
import argparse
import os
import time
import uuid

from .app.adapters.acp import AcpAdapter
from .app.adapters.base import SessionContext
from .app.local import LOCAL_USER, LocalWorker
from .app.orchestration import Budget, discard, scratch
from .app.policy import approve_scratch
from .app.worker import WorkspaceRef
from .app.worker_agents import RegistryError, WorkerAgent, WorkerAgents, load_registry


def smoke(agent: WorkerAgent, model: str, budget: Budget, *, registry: WorkerAgents | None = None) -> None:
    launch = agent.local
    if agent.enabled or agent.adapter != "acp" or launch is None or model not in agent.models:
        raise RegistryError("smoke needs a disabled local ACP entry and an allowed model")
    route = None
    if agent.model_server is not None:
        if registry is None or registry.get(agent.id) != agent:
            raise RegistryError("smoke needs the registered model route")
        route = registry.route_for(agent)
    if not budget.take():
        raise RegistryError("smoke needs one explicitly budgeted model call")
    adapter = AcpAdapter.for_agent(agent)
    worker = LocalWorker(registered_commands={launch.command: launch.sha256},
                         model_routes={launch.command: route} if route else None)
    path = scratch()
    try:
        ref = WorkspaceRef(project_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()), user=LOCAL_USER,
                           path=str(path), base_revision="0" * 40)
        permission_requested = False

        def deny(_kind, _details):
            nonlocal permission_requested
            permission_requested = True
            return "deny"

        ctx = SessionContext(worker, ref, "plan", time.monotonic() + 30, deny, model=model,
                             mode_ceiling="plan", allowed_models=agent.models, local=True)
        try:
            started = False
            for ev in adapter.start(ctx):
                if ev.kind == "session.started":
                    started = True
            if not started:
                raise RegistryError("smoke did not establish an ACP session")
            answer, terminal, tool_used = None, None, False
            for ev in adapter.turn(ctx, "Respond only with OK. Do not use tools."):
                if ev.kind == "message.completed":
                    answer = ev.data.get("text")
                elif ev.kind.startswith("turn."):
                    terminal = ev.kind
                elif ev.kind.startswith("tool.") or ev.kind == "file.changed":
                    tool_used = True
            if (terminal != "turn.completed" or not isinstance(answer, str) or answer.strip() != "OK"
                    or tool_used or permission_requested):
                raise RegistryError("smoke did not finish with the expected tool-free response")
        finally:
            adapter.close(ctx)
        approve_scratch(path)
    finally:
        discard(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent")
    parser.add_argument("model")
    parser.add_argument("--approve-model-use", action="store_true", required=True)
    args = parser.parse_args()
    try:
        registry = load_registry()
        agent = registry.get(args.agent)
        if agent is None:
            raise RegistryError("agent is missing from the registry")
        smoke(agent, args.model, Budget(int(os.environ.get("VF_MODEL_CALL_BUDGET", "0") or 0)), registry=registry)
    except RegistryError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("ACP smoke failed during startup, protocol exchange or cleanup") from None
    print(f"ACP smoke passed. Registry fingerprint {registry.fingerprint(agent)}")


if __name__ == "__main__":
    main()
