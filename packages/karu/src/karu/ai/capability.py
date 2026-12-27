"""The Pydantic AI capability that connects an agent to the running Karu App."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability, CombinedCapability, Instrumentation

from karu._internal.scope import current_app, current_tx, require_app
from karu.ai._support import AIError
from karu.tracing.context import active_tracer

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.agent import AgentRunResult
    from pydantic_ai.models import (
        Model,
        ModelRequestContext,
        ModelResolutionContext,
        ModelSelectionContext,
    )

__all__ = ["Karu"]

# Pydantic AI prints a banner on the first run and looks for updates online once a day. Neither
# belongs in an app's own output, and it offers only these variables to turn them off.
for _setting in ("PYDANTIC_AI_NO_BANNER", "PYDANTIC_AI_NO_VERSION_CHECK"):
    os.environ.setdefault(_setting, "1")


async def _select_model(ctx: ModelSelectionContext[Any]) -> Model:
    app = require_app("ai.Karu()")
    if ctx.model is None and app.options.ai_model is None:
        await app.settings.get("ai.model")
    return app.ai.select_model(ctx.model)


def _has_own_timeout(model: Model) -> bool:
    """Whether the model sets ``request_timeout`` itself; for a FallbackModel, all of its models.

    Request settings beat a model's own, so there is none that could bound only the models of a
    FallbackModel that lack one. A mix is refused instead of overriding the ones that are set.
    """
    models = getattr(model, "models", None)
    if not models:
        return "request_timeout" in (model.settings or {})
    own = [_has_own_timeout(each) for each in models]
    if any(own) and not all(own):
        raise AIError(
            "Some models of this FallbackModel set `request_timeout` and some don't. Set it on "
            "every one or on none, or set it in the agent's model_settings."
        )
    return all(own)


class Karu(AbstractCapability[Any]):
    """Run an agent with the running App's model, API keys, tracer and test fake.

    ``Agent(name="support", capabilities=[ai.Karu()])`` can live at module level: nothing is
    looked up until a run starts, so two Apps in one process can share the agent.
    """

    def get_model(self) -> Any:
        return _select_model

    async def resolve_model_id(
        self, ctx: ModelResolutionContext[Any], *, model_id: str
    ) -> Model | None:
        """Build a model the agent names as a string with the App's own API keys."""
        del ctx
        app = current_app()
        return None if app is None else app.ai.resolve_model(model_id)

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        app = require_app("ai.Karu()")
        await app.settings.get("ai.model")
        trace_content = bool(await app.settings.get("ai.trace_content"))
        settings = app.ai.instrumentation_for(trace_content)
        if settings is None:
            return self
        tracing = await Instrumentation(settings).for_run(ctx)
        return CombinedCapability([tracing, self])

    async def wrap_run(self, ctx: RunContext[Any], *, handler: Any) -> AgentRunResult[Any]:
        """Trace the run, and keep tools from sharing an open transaction's connection."""
        app = require_app("ai.Karu()")
        if app.ai.instrumentation is not None:
            return await self._run_tools_safely(app, ctx, handler)
        name = (ctx.agent.name if ctx.agent is not None else None) or "agent"
        async with active_tracer().start_span("ai.run", {"karu.ai.agent": name}) as span:
            # A continued conversation starts from what it used before.
            input_before, output_before = ctx.usage.input_tokens, ctx.usage.output_tokens
            result = await self._run_tools_safely(app, ctx, handler)
            span.set_attribute("karu.ai.input_tokens", result.usage.input_tokens - input_before)
            span.set_attribute("karu.ai.output_tokens", result.usage.output_tokens - output_before)
            return result

    async def _run_tools_safely(self, app: Any, ctx: RunContext[Any], handler: Any) -> Any:
        if ctx.agent is None or current_tx() is None:
            return await handler()
        with ctx.agent.parallel_tool_call_execution_mode("sequential"):
            return await handler()

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """Bound how long the request may take, and send it to the test fake while one is active."""
        app = require_app("ai.Karu()")
        timeout = float(await app.settings.get("ai.timeout"))
        settings = request_context.model_settings or {}
        if (
            timeout > 0
            and "request_timeout" not in settings
            and not _has_own_timeout(request_context.model)
        ):
            settings = {**settings, "request_timeout": timeout}
            request_context = replace(request_context, model_settings=settings)
        fake = app.ai.intercept(ctx, request_context.messages)
        return request_context if fake is None else replace(request_context, model=fake)
