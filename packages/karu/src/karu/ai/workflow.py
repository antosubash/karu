"""Turn-level durable execution of unwrapped Pydantic AI agents inside Karu workflows."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, TypeAdapter
from pydantic_ai import (
    Agent,
    DeferredToolRequests,
    DeferredToolResults,
    ToolApproved,
    ToolDenied,
)
from pydantic_ai.messages import ModelMessage, ToolCallPart

from karu.ai._support import AIError

if TYPE_CHECKING:
    from karu.workflow.engine import WorkflowContext

__all__ = [
    "WorkflowAgentResult",
    "WorkflowApprovalRequest",
    "approval_signal_name",
    "approve_tool_payload",
    "run_in_workflow",
]

# Messages and arbitrary tool outputs can carry bytes, which JSON holds as base64.
_BYTES_AS_BASE64 = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")
_MESSAGE_LIST: TypeAdapter[list[ModelMessage]] = TypeAdapter(
    list[ModelMessage], config=_BYTES_AS_BASE64
)
_ANY_JSON: TypeAdapter[Any] = TypeAdapter(Any, config=_BYTES_AS_BASE64)


@dataclass(frozen=True, slots=True)
class WorkflowApprovalRequest:
    """A pending tool-call approval emitted by an agent running inside a workflow."""

    run_id: str
    step_id: str
    scope: str
    tool_call_id: str
    tool_name: str
    args: Any
    signal_name: str
    approve_url: str | None = None
    deny_url: str | None = None


@dataclass(frozen=True, slots=True)
class WorkflowAgentResult:
    """Final JSON-normalized output and serialized message history from ``run_in_workflow()``."""

    output: Any
    turns: int
    message_history_json: str


def approval_signal_name(step_id: str, tool_call_id: str) -> str:
    """Return the deterministic workflow signal name for a pending tool approval."""
    clean_step = step_id.strip()
    clean_call = tool_call_id.strip()
    if not clean_step:
        raise ValueError("step_id must be a non-empty string.")
    if not clean_call:
        raise ValueError("tool_call_id must be a non-empty string.")
    return f"ai_approval:{clean_step}:{clean_call}"


def approve_tool_payload(
    *,
    scope: str,
    approved: bool,
    message: str | None = None,
) -> dict[str, Any]:
    """Build a scope-bound signal payload for approving or denying a workflow tool call."""
    if not isinstance(scope, str) or not scope.strip():
        raise ValueError("scope must be a non-empty string.")
    if not isinstance(approved, bool):
        raise TypeError(f"approved must be a bool (got {type(approved).__name__}).")
    payload: dict[str, Any] = {"approved": approved, "scope": scope}
    if message is not None:
        payload["message"] = message
    return payload


def _serialize_tool_args(part: ToolCallPart) -> Any:
    try:
        raw_args: Any = part.args_as_dict()
    except ValueError:
        raw_args = part.args
    return _ANY_JSON.dump_python(raw_args, mode="json")


def _parse_approval_decision(
    decision: Any,
    *,
    expected_scope: str,
    expected_run_id: str,
    expected_step_id: str,
    expected_tool_call_id: str,
) -> ToolApproved | ToolDenied:
    if not isinstance(decision, Mapping):
        raise AIError(
            f"Tool approval payload for {expected_tool_call_id!r} must be a mapping "
            "containing a matching 'scope'."
        )
    if "scope" not in decision or decision["scope"] != expected_scope:
        raise AIError(
            f"Tool approval scope mismatch for {expected_tool_call_id!r}: "
            f"expected {expected_scope!r}, got {decision.get('scope')!r}."
        )
    if "run_id" in decision and decision["run_id"] != expected_run_id:
        raise AIError(f"Tool approval run_id mismatch for {expected_tool_call_id!r}.")
    if "step_id" in decision and decision["step_id"] != expected_step_id:
        raise AIError(f"Tool approval step_id mismatch for {expected_tool_call_id!r}.")
    if "tool_call_id" in decision and decision["tool_call_id"] != expected_tool_call_id:
        raise AIError(f"Tool approval tool_call_id mismatch for {expected_tool_call_id!r}.")

    if decision.get("approved") is True:
        return ToolApproved()

    raw_message = decision.get("message")
    message = (
        raw_message
        if isinstance(raw_message, str) and raw_message.strip()
        else "The tool call was denied."
    )
    return ToolDenied(message)


async def run_in_workflow(
    ctx: WorkflowContext,
    agent: Agent[Any, Any],
    prompt: str,
    *,
    scope: str,
    step_prefix: str = "ai_turn",
    max_turns: int = 10,
    on_approval_required: Callable[[Sequence[WorkflowApprovalRequest]], Awaitable[None]]
    | None = None,
    approval_timeout: timedelta | float | None = None,
    include_resume_urls: bool = False,
    approval_ttl: timedelta | float = timedelta(hours=24),
    deps: Any = None,
    message_history: Sequence[ModelMessage] | None = None,
    **run_kwargs: Any,
) -> WorkflowAgentResult:
    """Run an unwrapped ``pydantic_ai.Agent`` durably inside a Karu workflow.

    Each agent turn executes inside ``ctx.step(f"{step_prefix}:{turn}", ...)`` with
    sequential tool execution so replays never re-invoke completed model turns or tools.
    When the agent returns ``DeferredToolRequests``, the workflow optionally notifies via a
    deduplicated ``ctx.step(f"{step_id}:notify", ...)``, suspends on ``ctx.wait_for_signal()``
    for each pending approval, validates the scope-bound decision fail-closed, and resumes on
    the next turn with ``DeferredToolResults``. The final ``output`` is JSON-normalized so it
    can be stored and returned from ``Workflow.run()``.
    """
    if not isinstance(scope, str) or not scope.strip():
        raise ValueError("scope must be a non-empty string.")
    if not isinstance(step_prefix, str) or not step_prefix.strip():
        raise ValueError("step_prefix must be a non-empty string.")
    clean_prefix = step_prefix.strip()
    if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1:
        raise ValueError(f"max_turns must be an integer >= 1 (got {max_turns!r}).")
    if "deferred_tool_results" in run_kwargs:
        raise ValueError("run_in_workflow manages deferred_tool_results internally.")

    prior_messages_json: str | None = (
        None
        if message_history is None
        else _MESSAGE_LIST.dump_json(list(message_history)).decode("utf-8")
    )
    deferred_results: DeferredToolResults | None = None

    for turn in range(1, max_turns + 1):
        step_id = f"{clean_prefix}:{turn}"

        async def _run_turn(
            _turn: int = turn,
            _messages_json: str | None = prior_messages_json,
            _deferred: DeferredToolResults | None = deferred_results,
        ) -> dict[str, Any]:
            history = (
                None if _messages_json is None else _MESSAGE_LIST.validate_json(_messages_json)
            )
            user_prompt = prompt if _turn == 1 else None
            with agent.parallel_tool_call_execution_mode("sequential"):
                result = await agent.run(
                    user_prompt,
                    deps=deps,
                    message_history=history,
                    deferred_tool_results=_deferred,
                    **run_kwargs,
                )
            next_messages_json = _MESSAGE_LIST.dump_json(result.all_messages()).decode("utf-8")
            if isinstance(result.output, DeferredToolRequests):
                if result.output.calls:
                    raise AIError(
                        "run_in_workflow only supports deferred tool approvals, "
                        "not external deferred tool calls."
                    )
                if not result.output.approvals:
                    raise AIError("Agent returned DeferredToolRequests with no tool approvals.")
                approvals_payload = [
                    {
                        "tool_call_id": part.tool_call_id,
                        "tool_name": part.tool_name,
                        "args": _serialize_tool_args(part),
                    }
                    for part in result.output.approvals
                ]
                return {
                    "kind": "deferred",
                    "approvals": approvals_payload,
                    "messages_json": next_messages_json,
                }
            return {
                "kind": "output",
                "output": _ANY_JSON.dump_python(result.output, mode="json"),
                "messages_json": next_messages_json,
            }

        turn_result: dict[str, Any] = await ctx.step(step_id, _run_turn)
        kind = turn_result.get("kind")
        prior_messages_json = turn_result["messages_json"]

        if kind == "output":
            return WorkflowAgentResult(
                output=turn_result["output"],
                turns=turn,
                message_history_json=prior_messages_json,
            )

        if kind != "deferred":
            raise AIError(
                f"Unexpected workflow agent turn result kind {kind!r} at step {step_id!r}."
            )

        if turn == max_turns:
            break

        requests: list[WorkflowApprovalRequest] = []
        for item in turn_result["approvals"]:
            tc_id = str(item["tool_call_id"])
            tool_name = str(item["tool_name"])
            sig = approval_signal_name(step_id, tc_id)
            approve_url: str | None = None
            deny_url: str | None = None
            if include_resume_urls:
                approve_url = await ctx.resume_url(
                    sig,
                    {
                        "approved": True,
                        "scope": scope,
                        "run_id": ctx.run_id,
                        "step_id": step_id,
                        "tool_call_id": tc_id,
                    },
                    label=f"Approve {tool_name}",
                    ttl=approval_ttl,
                    key=f"{step_id}:{tc_id}:approve",
                )
                deny_url = await ctx.resume_url(
                    sig,
                    {
                        "approved": False,
                        "scope": scope,
                        "run_id": ctx.run_id,
                        "step_id": step_id,
                        "tool_call_id": tc_id,
                    },
                    label=f"Deny {tool_name}",
                    ttl=approval_ttl,
                    key=f"{step_id}:{tc_id}:deny",
                )
            requests.append(
                WorkflowApprovalRequest(
                    run_id=ctx.run_id,
                    step_id=step_id,
                    scope=scope,
                    tool_call_id=tc_id,
                    tool_name=tool_name,
                    args=item["args"],
                    signal_name=sig,
                    approve_url=approve_url,
                    deny_url=deny_url,
                )
            )

        if on_approval_required is not None:
            batch = tuple(requests)

            async def _notify(_batch: tuple[WorkflowApprovalRequest, ...] = batch) -> None:
                await on_approval_required(_batch)

            await ctx.step(f"{step_id}:notify", _notify)

        decisions: dict[str, Any] = {}
        for req in requests:
            decision = await ctx.wait_for_signal(
                req.signal_name,
                timeout=approval_timeout,
                key=f"{step_id}:{req.tool_call_id}:wait",
            )
            decisions[req.tool_call_id] = _parse_approval_decision(
                decision,
                expected_scope=scope,
                expected_run_id=ctx.run_id,
                expected_step_id=step_id,
                expected_tool_call_id=req.tool_call_id,
            )

        deferred_results = DeferredToolResults(approvals=decisions)

    raise AIError(f"Agent exceeded max_turns={max_turns} in workflow {ctx.workflow_name!r}.")
