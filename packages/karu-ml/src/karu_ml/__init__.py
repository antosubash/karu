"""karu-ml: bounded model serving, micro-batching, and safe artifact staging for Karu."""

from __future__ import annotations

from karu_ml.artifacts import (
    DEFAULT_MAX_ARTIFACT_BYTES,
    StagedArtifact,
    stage_artifact,
    verify_onnx_external_data_paths,
)
from karu_ml.batcher import MicroBatcher
from karu_ml.errors import (
    ArtifactVerificationError,
    InferenceOutputMismatchError,
    MLError,
    ModelNotFoundError,
    ModelNotReadyError,
    ModelOverloadedError,
)
from karu_ml.package import MLPackage
from karu_ml.pool import InferencePool
from karu_ml.registry import (
    LoadMode,
    MLModels,
    ModelLease,
    ModelRegistry,
    ModelSpec,
    ModelStatus,
    ReadinessStatus,
)
from karu_ml.testing import MLFake, RecordedPrediction, fake_ml

__version__ = "0.0.11"

__all__ = [
    "DEFAULT_MAX_ARTIFACT_BYTES",
    "ArtifactVerificationError",
    "InferenceOutputMismatchError",
    "InferencePool",
    "LoadMode",
    "MLError",
    "MLFake",
    "MLModels",
    "MLPackage",
    "MicroBatcher",
    "ModelLease",
    "ModelNotFoundError",
    "ModelNotReadyError",
    "ModelOverloadedError",
    "ModelRegistry",
    "ModelSpec",
    "ModelStatus",
    "ReadinessStatus",
    "RecordedPrediction",
    "StagedArtifact",
    "__version__",
    "fake_ml",
    "stage_artifact",
    "verify_onnx_external_data_paths",
]
