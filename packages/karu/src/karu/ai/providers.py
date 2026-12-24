"""Build Pydantic AI models whose API keys come from the app's own environment."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

from karu.ai._support import AIError, require_ai_extra

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from karu.config.env import Env

__all__ = ["build_model"]


def build_model(name: str, env: Env) -> Model:
    """Build the model called ``name`` (``provider:model``) with keys read from ``env``.

    Pydantic AI reads ``os.environ``, which never holds what is only in ``.env``, so the provider's
    key and base URL are passed explicitly. A provider that needs more than those (Azure, Bedrock,
    Vertex AI) still reads the process environment.
    """
    require_ai_extra()
    from pydantic_ai.models import infer_model

    try:
        return infer_model(name, provider_factory=lambda provider: _build_provider(provider, env))
    except ValueError as exc:
        raise AIError(f"Unknown AI model {name!r}; use `provider:model`.") from exc


def _build_provider(name: str, env: Env) -> Any:
    from pydantic_ai.providers import infer_provider, infer_provider_class

    if name.startswith("gateway/"):
        return _build_gateway_provider(name.removeprefix("gateway/"), env)
    if name == "google-cloud":
        # An explicit key would win over the service account that this provider prefers.
        return infer_provider(name)
    provider_cls = infer_provider_class(name)
    accepted = inspect.signature(provider_cls).parameters
    key_names: tuple[str, ...] = provider_cls.credential_env_vars
    fallback = f"{name.split('-', 1)[0].upper()}_API_KEY"
    key_name = next((k for k in (*key_names, fallback) if env.string(k).strip()), None)
    prefix = (key_names[0] if key_names else fallback).removesuffix("_API_KEY")
    options: dict[str, str] = {}
    if key_name is not None and "api_key" in accepted:
        options["api_key"] = env.string(key_name).strip()
    base_url = env.string(f"{prefix}_BASE_URL").strip()
    if base_url and "base_url" in accepted:
        options["base_url"] = base_url
    return provider_cls(**options) if options else infer_provider(name)


def _build_gateway_provider(upstream: str, env: Env) -> Any:
    from pydantic_ai.providers.gateway import gateway_provider

    def read(setting: str) -> str | None:
        names = (f"PYDANTIC_AI_GATEWAY_{setting}", f"PAIG_{setting}")
        return next((value for name in names if (value := env.string(name).strip())), None)

    return gateway_provider(upstream, api_key=read("API_KEY"), base_url=read("BASE_URL"))
