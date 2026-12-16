"""Operator-defined endpoints for trusted Windows runtime agents."""
import re
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, StringConstraints, field_validator, model_validator

from .planning import Key, Strict
from .secretscan import find_secret


Model = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")]
BaseURL = Annotated[str, StringConstraints(max_length=512)]
EndpointVariable = Annotated[str, StringConstraints(
    max_length=64, pattern=r"^[A-Z][A-Z0-9_]*_(BASE_URL|API_BASE|URL|HOST|ENDPOINT)$",
)]
LOOPBACK_URL = re.compile(r"https?://(?:127\.0\.0\.1|\[::1\]):[1-9][0-9]{0,4}(?:/[A-Za-z0-9._~-]+)*/?")


def loopback_url(url: str) -> str:
    if not LOOPBACK_URL.fullmatch(url):
        raise ValueError("a literal loopback URL and explicit port are required")
    parts = urlsplit(url)
    if parts.port is None or any(part in {".", ".."} for part in parts.path.split("/")):
        raise ValueError("invalid loopback port or path")
    return url


class LocalModelServer(Strict):
    id: Key
    base_url: BaseURL
    models: tuple[Model, ...] = Field(min_length=1, max_length=32)

    _loopback = field_validator("base_url")(loopback_url)

    @model_validator(mode="after")
    def allowed_models(self):
        if len(set(self.models)) != len(self.models) or any(find_secret(model) for model in self.models):
            raise ValueError("invalid model server allowlist")
        return self


class ModelServerBinding(Strict):
    server: Key
    endpoint_env: EndpointVariable


class LocalModelRoute(Strict):
    endpoint_env: EndpointVariable
    base_url: BaseURL

    _loopback = field_validator("base_url")(loopback_url)
