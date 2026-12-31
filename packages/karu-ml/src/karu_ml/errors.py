"""Exception hierarchy for karu-ml model serving and artifact verification."""

from __future__ import annotations

from karu.errors import KaruError, NotFoundError, ServiceUnavailableError

__all__ = [
    "ArtifactVerificationError",
    "InferenceOutputMismatchError",
    "MLError",
    "ModelNotFoundError",
    "ModelNotReadyError",
    "ModelOverloadedError",
]


class MLError(KaruError):
    """Base exception for all karu-ml serving errors."""


class ModelNotFoundError(MLError, NotFoundError):
    """Raised when a requested model name is not registered."""

    reason = "model-not-found"
    status_code = 404
    default_detail = "Model not found."


class ModelNotReadyError(MLError, ServiceUnavailableError):
    """Raised when a model is still loading, failed to load, or skipped in this process role."""

    reason = "model-not-ready"
    status_code = 503
    default_detail = "Model is not ready to serve predictions."


class ModelOverloadedError(MLError, ServiceUnavailableError):
    """Raised when an inference pool or micro-batcher exceeds its bounded admission limit."""

    reason = "model-overloaded"
    status_code = 503
    default_detail = "Model inference capacity is overloaded."


class ArtifactVerificationError(MLError):
    """Raised when a model artifact fails path, allowlist, size, or SHA-256 verification."""


class InferenceOutputMismatchError(MLError):
    """Raised when a batch inference call returns a different number of outputs than inputs."""
