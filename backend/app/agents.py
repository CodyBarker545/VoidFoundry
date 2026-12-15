from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Agent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    role: Literal["orchestrator", "developer", "reviewer"]
    description: str
    provider: Literal["codex", "claude", "mock"]
    instructions: str
    model: str | None = None
    tools: tuple[()] = ()
    scope: Literal["scratch"] = "scratch"
    timeout: int = Field(default=30, ge=1, le=60)
    corrections: Literal[0] = 0
    approval: Literal[True] = True
    knowledge: tuple[str, ...] = ()
    enabled: bool = True
    access: Literal["read-only"] = "read-only"


def registry(configs):
    result = {}
    for config in configs:
        agent = Agent.model_validate(config)
        if agent.role in result:
            raise ValueError("duplicate role")
        result[agent.role] = agent
    return result
