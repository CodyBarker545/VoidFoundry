"""Operator-owned runtime agents. Chat providers and specialist profiles use separate contracts."""
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StringConstraints, model_validator

from .local_models import LocalModelRoute, LocalModelServer, Model, ModelServerBinding
from .planning import Key, Label, Strict
from .plans import digest
from .policy import ROOT, checked
from .secretscan import find_secret


REGISTRY_PATH = ROOT / "backend/worker_agents.json"
BUILTINS = frozenset({"claude", "codex"})
MAX_REGISTRY_BYTES = 128 * 1024
Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Mode = Literal["plan", "ask", "auto"]
Feature = Literal["images", "interrupt", "plan_mode", "approvals", "reasoning", "todo", "sessions"]
Endpoint = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{0,252}:[1-9][0-9]{0,4}$")]
Arg = Annotated[str, StringConstraints(max_length=4096)]


class RegistryError(ValueError):
    """Fixed diagnostics only. Registry input may contain mistakenly pasted private data."""


class Launch(Strict):
    command: tuple[Arg, ...] = Field(min_length=1, max_length=64)
    version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,160}$")]

    @model_validator(mode="after")
    def safe_args(self):
        if any("\0" in arg or find_secret(arg) for arg in (*self.command, self.version)):
            raise ValueError("invalid launch metadata")
        return self


class LocalLaunch(Launch):
    sha256: Sha256

    @model_validator(mode="after")
    def native_executable(self):
        exe = PureWindowsPath(self.command[0])
        if (not exe.is_absolute() or len(exe.drive) != 2 or exe.suffix.lower() != ".exe"
                or ".." in exe.parts):
            raise ValueError("a local command needs an absolute Windows executable")
        return self


class IsolatedLaunch(Launch):
    @model_validator(mode="after")
    def installed_program(self):
        exe = PurePosixPath(self.command[0])
        if (not exe.is_relative_to("/opt/vf/agents") or exe == PurePosixPath("/opt/vf/agents")
                or ".." in exe.parts):
            raise ValueError("an isolated command needs a program installed under /opt/vf/agents")
        return self


class Verification(Strict):
    fingerprint: Sha256
    help_reviewed: StrictBool
    fixtures_passed: StrictBool
    smoke_passed: StrictBool

    @model_validator(mode="after")
    def complete(self):
        if not (self.help_reviewed and self.fixtures_passed and self.smoke_passed):
            raise ValueError("verification is incomplete")
        return self


class AgentBinding(Strict):
    """A project pins the verified registry configuration and chooses one allowed model."""
    agent: Key
    fingerprint: Sha256
    model: Model


class WorkerAgent(Strict):
    id: Key
    name: Label
    adapter: Literal["claude", "codex", "acp"]
    enabled: StrictBool = False
    sandbox: StrictBool
    models: tuple[Model, ...] = Field(default=(), max_length=32)
    features: tuple[Feature, ...] = ()
    mode_ids: dict[Mode, Label] = Field(default_factory=dict)
    local: LocalLaunch | None = None
    isolated: IsolatedLaunch | None = None
    egress: tuple[Endpoint, ...] = Field(default=(), max_length=32)
    model_server: ModelServerBinding | None = None
    verification: Verification | None = None

    @property
    def fingerprint(self) -> str:
        exclude = {"enabled", "verification"}
        if self.model_server is None:
            exclude.add("model_server")
        return digest(self.model_dump(mode="json", exclude=exclude))

    @model_validator(mode="after")
    def deployment(self):
        if self.id == "mock" or any(len(set(seq)) != len(seq) for seq in (
            self.features, self.egress, self.models, self.mode_ids.values()
        )):
            raise ValueError("reserved ID or duplicate capabilities")
        if any(int(endpoint.rsplit(":", 1)[1]) > 65535 for endpoint in self.egress):
            raise ValueError("invalid egress port")
        if self.adapter in BUILTINS:
            if (self.id != self.adapter or self.local or self.isolated or self.mode_ids or self.models
                    or self.egress or self.model_server or self.verification):
                raise ValueError("built-in launch and model settings belong to the native adapter")
            return self
        if self.id in BUILTINS or not (self.local or self.isolated) or not self.models:
            raise ValueError("ACP needs a unique ID, a launch target and an allowlist of models")
        if (self.local and "plan" not in self.mode_ids) or (self.isolated and not self.sandbox):
            raise ValueError("local smoke requires Plan mode and isolated launch requires a sandbox")
        if any(find_secret(value) or not value.isascii() or not all(c.isalnum() or c in "_.:-" for c in value)
               for value in self.mode_ids.values()):
            raise ValueError("invalid ACP mode ID")
        if self.egress and self.isolated is None:
            raise ValueError("egress is an isolated-worker setting")
        if any(find_secret(value) for value in (self.name, *self.models)):
            raise ValueError("invalid agent metadata")
        if self.model_server is not None and self.local is None:
            raise ValueError("loopback model routes require a local launch")
        if self.enabled and (not self.local or self.verification is None or (
            self.model_server is None and self.verification.fingerprint != self.fingerprint
        )):
            raise ValueError("enablement requires matching verification for the local command")
        if self.enabled and ("plan_mode" not in self.features
                             or (set(self.mode_ids) & {"ask", "auto"} and "approvals" not in self.features)):
            raise ValueError("enabled modes need verified planning and approval support")
        return self


class WorkerAgents(Strict):
    agents: tuple[WorkerAgent, ...] = Field(max_length=32)
    model_servers: tuple[LocalModelServer, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def unique(self):
        ids = {agent.id for agent in self.agents}
        commands = [agent.local.command for agent in self.agents if agent.local]
        if len(ids) != len(self.agents) or len(set(commands)) != len(commands):
            raise ValueError("duplicate agent ID or local command")
        if len({server.id for server in self.model_servers}) != len(self.model_servers):
            raise ValueError("duplicate model server ID")
        for agent in self.agents:
            if agent.model_server is not None:
                server = self.server_for(agent)
                if not set(agent.models) <= set(server.models):
                    raise ValueError("agent models must be allowed by their server")
                if agent.enabled and (agent.verification is None
                                      or agent.verification.fingerprint != self.fingerprint(agent)):
                    raise ValueError("enablement requires verification of the current model route")
        return self

    def get(self, name: str) -> WorkerAgent | None:
        return next((agent for agent in self.agents if agent.id == name), None)

    def server_for(self, agent: WorkerAgent) -> LocalModelServer:
        route = agent.model_server
        server = next((entry for entry in self.model_servers if route and entry.id == route.server), None)
        if server is None:
            raise RegistryError("runtime agent references an unknown model server")
        return server

    def fingerprint(self, agent: WorkerAgent) -> str:
        if agent.model_server is None:
            return agent.fingerprint
        return digest({"agent": agent.fingerprint, "server": self.server_for(agent).model_dump(mode="json")})

    def route_for(self, agent: WorkerAgent) -> LocalModelRoute | None:
        binding = agent.model_server
        if binding is None:
            return None
        return LocalModelRoute(endpoint_env=binding.endpoint_env, base_url=self.server_for(agent).base_url)

    def authorize(self, binding: AgentBinding, mode: str, *, local: bool,
                  local_models_only: bool = False) -> WorkerAgent:
        agent = self.get(binding.agent)
        if not agent or not agent.enabled or agent.adapter != "acp":
            raise RegistryError("runtime agent is not enabled")
        if not local or agent.local is None:
            raise RegistryError("additional agents require a verified local launch")
        if local_models_only and agent.model_server is None:
            raise RegistryError("this project requires a registered local model server")
        if (self.fingerprint(agent) != binding.fingerprint or binding.model not in agent.models
                or mode not in agent.mode_ids):
            raise RegistryError("runtime agent binding, model or mode is not verified")
        return agent

    def local_commands(self) -> dict[tuple[str, ...], str]:
        return {agent.local.command: agent.local.sha256 for agent in self.agents
                if agent.enabled and agent.local is not None}

    def local_model_routes(self) -> dict[tuple[str, ...], LocalModelRoute]:
        routes = {}
        for agent in self.agents:
            if agent.enabled and agent.local is not None:
                route = self.route_for(agent)
                if route is not None:
                    routes[agent.local.command] = route
        return routes


def unique_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise RegistryError("duplicate registry key")
    return value


def load_registry(path: Path = REGISTRY_PATH) -> WorkerAgents:
    try:
        with checked(path.parent, path.name).open("rb") as handle:
            raw = handle.read(MAX_REGISTRY_BYTES + 1)
        if len(raw) > MAX_REGISTRY_BYTES:
            raise RegistryError("registry size limit")
        return WorkerAgents.model_validate(json.loads(raw, object_pairs_hook=unique_pairs))
    except (OSError, ValueError, RecursionError):
        raise RegistryError("invalid runtime agent registry") from None
