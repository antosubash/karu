# karu-ml

Model serving spine for Karu applications — zero third-party ML runtime dependencies.

`karu-ml` provides the async serving infrastructure needed to load, verify, batch, and serve
machine-learning models safely inside a Karu app, leaving the choice of inference runtime
(ONNX Runtime, PyTorch, scikit-learn, llama.cpp, or custom Python) to your application.

## Features

- **`InferencePool`** — Bounded `ThreadPoolExecutor` pool with unified admission backpressure
  (`max_workers + max_queued` returning HTTP 503 `ModelOverloadedError`), per-call timeouts,
  non-blocking shutdown, and tracing spans via `karu.tracing`.
- **`MicroBatcher[In, Out]`** — Dynamic request coalescing with pre-dispatch eviction of
  cancelled/expired callers, post-dispatch shielding so one caller's cancellation never aborts
  a shared batch, per-item exception isolation, output length verification, and clean app-level
  context isolation.
- **`ModelRegistry` & `MLPackage`** — Explicit `background`, `eager`, and `lazy` load modes,
  process-role scoping via `groups` (`app.serving` / `KARU_ML_GROUPS`), readiness reporting
  (`"ok"` / `"loading"` / `"error"`), and reference-counted `ModelLease` draining on shutdown.
- **`stage_artifact` & `verify_onnx_external_data_paths`** — Safe artifact staging from Karu
  storage disks into private `0o600` temp files using `O_NOFOLLOW`, streaming SHA-256
  verification on the exact staged bytes, size caps, and disk allowlists.
- **`fake_ml` & `MLFake`** — Instance-scoped test double for recording and stubbing model
  predictions in Karu tests.

## Quick Start

```python
import karu
from karu_ml import MLPackage, ModelRegistry, ModelSpec

app = karu.App(
    karu.Options(
        packages=(
            MLPackage(
                models=(
                    ModelSpec(
                        name="sentiment",
                        loader=lambda: lambda text: {"label": "positive", "len": len(text)},
                        load_mode="eager",
                    ),
                ),
            ),
        ),
    )
)
```

Inside a request handler:

```python
registry = karu.services_of(ModelRegistry)
result = await registry.predict("sentiment", "Karu is fast")
```
