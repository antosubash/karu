"""Build Pydantic AI models whose API keys come from the app's own environment."""

from __future__ import annotations

import inspect
from collections.abc import Iterable
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from karu.ai._support import AIError, require_ai_extra

if TYPE_CHECKING:
    from pydantic_ai.embeddings import EmbeddingModel
    from pydantic_ai.models import Model

    from karu.config.env import Env

__all__ = [
    "build_embedding_model",
    "build_model",
    "check_embedding_model_name",
    "check_model_name",
]

#: Base URL variables not named after the provider or its key.
_BASE_URL_NAMES = MappingProxyType(
    {"heroku": ("HEROKU_INFERENCE_URL",), "github-copilot": ("COPILOT_API_URL",)}
)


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


def build_embedding_model(name: str, env: Env) -> EmbeddingModel:
    """Build the embedding model called ``name`` (``provider:model``) with keys from ``env``."""
    require_ai_extra()
    from pydantic_ai.embeddings import TestEmbeddingModel, infer_embedding_model
    from pydantic_ai.exceptions import UserError

    if name == "test":
        return TestEmbeddingModel()
    try:
        return infer_embedding_model(
            name, provider_factory=lambda provider: _build_provider(provider, env)
        )
    except (ValueError, UserError) as exc:
        raise AIError(f"Unknown AI embedding model {name!r}; use `provider:model`.") from exc


def check_model_name(name: str) -> str | None:
    """Say what is wrong with a ``provider:model`` name, as far as can be told without a key.

    The provider has to be one Pydantic AI knows, with its package installed. Whether the provider
    offers the model is only known by asking it, and a missing API key is not looked for here.
    """
    provider, _, model = name.partition(":")
    if not provider or not model:
        return f"must look like `provider:model`, got {name!r}."
    from pydantic_ai.providers import infer_provider_class

    try:
        infer_provider_class(provider)
    except ValueError:
        return f"names an unknown provider: {name!r}."
    except ImportError as exc:
        return f"is {name!r}, whose provider is not installed: {exc}"
    return None


def check_embedding_model_name(name: str) -> str | None:
    """Say what is wrong with a ``provider:model`` embedding model name, without a key."""
    if problem := check_model_name(name):
        return problem
    from typing import get_args

    from pydantic_ai.embeddings import (
        OpenAIChatCompatibleProvider,
        OpenAIResponsesCompatibleProvider,
    )

    provider = name.partition(":")[0]
    if provider.startswith("gateway/"):
        from pydantic_ai.providers.gateway import normalize_gateway_provider

        provider = normalize_gateway_provider(provider)
    supported = {
        "bedrock",
        "cloudflare",
        "cohere",
        "google",
        "google-cloud",
        "openai",
        "sentence-transformers",
        "voyageai",
        *get_args(OpenAIChatCompatibleProvider.__value__),
        *get_args(OpenAIResponsesCompatibleProvider.__value__),
    }
    if provider not in supported:
        return f"names a provider that does not support embeddings: {name!r}."
    return None


def _build_provider(name: str, env: Env) -> Any:
    from pydantic_ai.providers import infer_provider, infer_provider_class

    if name.startswith("gateway/"):
        return _build_gateway_provider(name.removeprefix("gateway/"), env)
    if name == "google-cloud":
        # An explicit key would win over the service account that this provider prefers.
        return infer_provider(name)
    provider_cls = infer_provider_class(name)
    own_prefix = name.upper().replace("-", "_")
    key_names: tuple[str, ...] = (*provider_cls.credential_env_vars, f"{own_prefix}_API_KEY")
    url_names = (
        *(_BASE_URL_NAMES.get(name, ())),
        *(f"{key.removesuffix('_API_KEY')}_BASE_URL" for key in key_names),
    )
    found = {"api_key": _first_set(env, key_names), "base_url": _first_set(env, url_names)}
    accepted = inspect.signature(provider_cls).parameters
    if "api_base" in accepted:  # LiteLLM's name for it
        found["api_base"] = found.pop("base_url")
    options = {key: value for key, value in found.items() if value and key in accepted}
    return provider_cls(**options) if options else infer_provider(name)


def _first_set(env: Env, names: Iterable[str]) -> str | None:
    return next((value for name in names if (value := env.string(name).strip())), None)


def _build_gateway_provider(upstream: str, env: Env) -> Any:
    from pydantic_ai.providers.gateway import gateway_provider

    prefixes = ("PYDANTIC_AI_GATEWAY", "PAIG")
    return gateway_provider(
        upstream,
        api_key=_first_set(env, [f"{prefix}_API_KEY" for prefix in prefixes]),
        base_url=_first_set(env, [f"{prefix}_BASE_URL" for prefix in prefixes]),
    )
