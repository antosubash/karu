"""Tests for durable workflow agents (``karu.ai.workflow.run_in_workflow``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from karu import App, Options, Routes, ai
from karu.ai.workflow import (
    WorkflowAgentResult,
    WorkflowApprovalRequest,
    approval_signal_name,
    approve_tool_payload,
    run_in_workflow,
)
from karu.config.env import read_testing_env
from karu.queue import MemoryDriver, Worker
from karu.testing import TestClient
from karu.workflow import MemoryWorkflowStore, Workflow, WorkflowContext, resume_routes


def _make_app(
    workflows: tuple[type[Any], ...],
    *,
    routes: Routes | None = None,
) -> App:
    mem_driver = MemoryDriver()
    return App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "memory", "WORKFLOW_STORE": "memory"}),
            workflows=workflows,
            queue_connections={"memory": mem_driver},
            routes=routes if routes is not None else Routes(),
        )
    )


async def _drain_worker(app: App) -> int:
    worker = Worker(app.queue, queues=("default",), stop_when_empty=True, log_jobs=False)
    return await worker.run()


class _Summary(BaseModel):
    status: str
    amount: int


async def test_single_turn_workflow_agent_completes() -> None:
    agent = Agent(capabilities=[ai.Karu()], output_type=_Summary)
    model_calls = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal model_calls
        model_calls += 1
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="final_result",
                    args={"status": "ok", "amount": 42},
                    tool_call_id="final-1",
                )
            ]
        )

    class SingleTurnWorkflow(Workflow):
        name = "ai.single_turn"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            result: WorkflowAgentResult = await run_in_workflow(
                ctx,
                agent,
                payload["prompt"],
                scope="user:ada",
            )
            return {
                "output": result.output,
                "turns": result.turns,
                "has_history": bool(result.message_history_json),
            }

    app = _make_app((SingleTurnWorkflow,))
    assert isinstance(app.workflows._store, MemoryWorkflowStore)

    async with TestClient(app) as client:
        with client.fake_ai(FunctionModel(model_fn)):
            async with client.scope():
                run_id = await app.workflows.start(
                    SingleTurnWorkflow, {"prompt": "summarize invoice"}
                )
            await _drain_worker(app)
            async with client.scope():
                run = await app.workflows.status(run_id)

    assert run is not None
    assert run.status == "completed"
    assert run.result == {"output": {"status": "ok", "amount": 42}, "turns": 1, "has_history": True}
    assert model_calls == 1


async def test_human_in_the_loop_approval_and_replay_idempotency() -> None:
    agent = Agent(capabilities=[ai.Karu()], output_type=[str, DeferredToolRequests])
    paid_amounts: list[int] = []
    model_calls = 0
    notifications: list[tuple[WorkflowApprovalRequest, ...]] = []

    @agent.tool_plain(requires_approval=True)
    async def pay_invoice(amount: int) -> str:
        paid_amounts.append(amount)
        return f"paid:{amount}"

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal model_calls
        model_calls += 1
        tool_returns = [
            part for msg in messages for part in msg.parts if isinstance(part, ToolReturnPart)
        ]
        if not tool_returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="pay_invoice",
                        args={"amount": 250},
                        tool_call_id="tc-pay-1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content=f"completed:{tool_returns[-1].content}")])

    async def notify(requests: Sequence[WorkflowApprovalRequest]) -> None:
        notifications.append(tuple(requests))

    class ApprovalWorkflow(Workflow):
        name = "ai.approval_flow"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            result = await run_in_workflow(
                ctx,
                agent,
                payload["prompt"],
                scope="tenant:acme",
                on_approval_required=notify,
                include_resume_urls=True,
            )
            return {"output": result.output, "turns": result.turns}

    app = _make_app((ApprovalWorkflow,), routes=Routes(bare=resume_routes))

    async with TestClient(app) as client:
        with client.fake_ai(FunctionModel(model_fn)):
            async with client.scope():
                run_id = await app.workflows.start(ApprovalWorkflow, {"prompt": "pay invoice 250"})
            await _drain_worker(app)

            async with client.scope():
                waiting = await app.workflows.status(run_id)
            assert waiting is not None
            assert waiting.status == "waiting"
            assert model_calls == 1
            assert paid_amounts == []
            assert len(notifications) == 1
            assert len(notifications[0]) == 1

            req = notifications[0][0]
            assert req.run_id == run_id
            assert req.step_id == "ai_turn:1"
            assert req.scope == "tenant:acme"
            assert req.tool_call_id == "tc-pay-1"
            assert req.tool_name == "pay_invoice"
            assert req.args == {"amount": 250}
            assert req.signal_name == approval_signal_name("ai_turn:1", "tc-pay-1")
            assert req.approve_url is not None and "/workflows/resume?token=" in req.approve_url
            assert req.deny_url is not None and "/workflows/resume?token=" in req.deny_url
            assert req.approve_url != req.deny_url

            async with client.scope():
                await app.workflows.signal(
                    run_id,
                    req.signal_name,
                    approve_tool_payload(scope="tenant:acme", approved=True),
                )
            await _drain_worker(app)

            async with client.scope():
                finished = await app.workflows.status(run_id)

    assert finished is not None
    assert finished.status == "completed"
    assert finished.result == {"output": "completed:paid:250", "turns": 2}
    # Replay idempotency: turn 1 and notification did NOT re-execute on resume.
    assert model_calls == 2
    assert len(notifications) == 1
    assert paid_amounts == [250]


async def test_denied_tool_approval_does_not_execute_tool() -> None:
    agent = Agent(capabilities=[ai.Karu()], output_type=[str, DeferredToolRequests])
    executed = 0

    @agent.tool_plain(requires_approval=True)
    async def delete_account(account_id: str) -> str:
        nonlocal executed
        executed += 1
        return f"deleted:{account_id}"

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool_returns = [
            part for msg in messages for part in msg.parts if isinstance(part, ToolReturnPart)
        ]
        if not tool_returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="delete_account",
                        args={"account_id": "acc-9"},
                        tool_call_id="tc-del-1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content=f"denied:{tool_returns[-1].content}")])

    class DenyWorkflow(Workflow):
        name = "ai.deny_flow"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> dict[str, Any]:
            result = await run_in_workflow(
                ctx,
                agent,
                "delete acc-9",
                scope="user:bob",
            )
            return {"output": result.output, "turns": result.turns}

    app = _make_app((DenyWorkflow,))

    async with TestClient(app) as client:
        with client.fake_ai(FunctionModel(model_fn)):
            async with client.scope():
                run_id = await app.workflows.start(DenyWorkflow, {})
            await _drain_worker(app)

            async with client.scope():
                waiting = await app.workflows.status(run_id)
            assert waiting is not None
            assert waiting.status == "waiting"

            sig = approval_signal_name("ai_turn:1", "tc-del-1")
            async with client.scope():
                await app.workflows.signal(
                    run_id,
                    sig,
                    approve_tool_payload(
                        scope="user:bob",
                        approved=False,
                        message="Manager rejected deletion",
                    ),
                )
            await _drain_worker(app)

            async with client.scope():
                finished = await app.workflows.status(run_id)

    assert finished is not None
    assert finished.status == "completed"
    assert finished.result == {"output": "denied:Manager rejected deletion", "turns": 2}
    assert executed == 0


async def test_scope_mismatch_fails_closed_without_running_tool() -> None:
    agent = Agent(capabilities=[ai.Karu()], output_type=[str, DeferredToolRequests])
    executed = 0

    @agent.tool_plain(requires_approval=True)
    async def wire_funds(amount: int) -> str:
        nonlocal executed
        executed += 1
        return f"wired:{amount}"

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="wire_funds",
                    args={"amount": 9999},
                    tool_call_id="tc-wire-1",
                )
            ]
        )

    class ScopeWorkflow(Workflow):
        name = "ai.scope_mismatch"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await run_in_workflow(
                ctx,
                agent,
                "wire 9999",
                scope="tenant:alice",
            )

    app = _make_app((ScopeWorkflow,))

    async with TestClient(app) as client:
        with client.fake_ai(FunctionModel(model_fn)):
            async with client.scope():
                run_id = await app.workflows.start(ScopeWorkflow, {})
            await _drain_worker(app)

            sig = approval_signal_name("ai_turn:1", "tc-wire-1")
            async with client.scope():
                await app.workflows.signal(
                    run_id,
                    sig,
                    approve_tool_payload(scope="tenant:mallory", approved=True),
                )
            await _drain_worker(app)

            async with client.scope():
                failed = await app.workflows.status(run_id)

    assert failed is not None
    assert failed.status == "failed"
    assert failed.error is not None
    assert "AIError" in failed.error
    assert "scope mismatch" in failed.error
    assert executed == 0


async def test_max_turns_exceeded_raises_ai_error() -> None:
    agent = Agent(capabilities=[ai.Karu()], output_type=[str, DeferredToolRequests])
    call_index = 0

    @agent.tool_plain(requires_approval=True)
    async def step_action(n: int) -> str:
        return f"did:{n}"

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_index
        call_index += 1
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="step_action",
                    args={"n": call_index},
                    tool_call_id=f"tc-loop-{call_index}",
                )
            ]
        )

    class MaxTurnsWorkflow(Workflow):
        name = "ai.max_turns"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await run_in_workflow(
                ctx,
                agent,
                "keep going",
                scope="user:loop",
                max_turns=2,
            )

    app = _make_app((MaxTurnsWorkflow,))

    async with TestClient(app) as client:
        with client.fake_ai(FunctionModel(model_fn)):
            async with client.scope():
                run_id = await app.workflows.start(MaxTurnsWorkflow, {})
            await _drain_worker(app)

            async with client.scope():
                waiting = await app.workflows.status(run_id)
            assert waiting is not None
            assert waiting.status == "waiting"

            sig = approval_signal_name("ai_turn:1", "tc-loop-1")
            async with client.scope():
                await app.workflows.signal(
                    run_id,
                    sig,
                    approve_tool_payload(scope="user:loop", approved=True),
                )
            await _drain_worker(app)

            async with client.scope():
                failed = await app.workflows.status(run_id)

    assert failed is not None
    assert failed.status == "failed"
    assert failed.error is not None
    assert "AIError" in failed.error
    assert "max_turns=2" in failed.error


async def test_validation_errors() -> None:
    agent = Agent(capabilities=[ai.Karu()], output_type=str)

    with pytest.raises(ValueError, match="step_id"):
        approval_signal_name("   ", "tc-1")
    with pytest.raises(ValueError, match="tool_call_id"):
        approval_signal_name("ai_turn:1", "")
    with pytest.raises(ValueError, match="scope"):
        approve_tool_payload(scope=" ", approved=True)

    class BadArgsWorkflow(Workflow):
        name = "ai.bad_args"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await run_in_workflow(
                ctx,
                agent,
                "hi",
                scope=payload["scope"],
                max_turns=payload["max_turns"],
            )

    app = _make_app((BadArgsWorkflow,))
    async with TestClient(app) as client:
        async with client.scope():
            r1 = await app.workflows.start(BadArgsWorkflow, {"scope": "", "max_turns": 1})
            r2 = await app.workflows.start(BadArgsWorkflow, {"scope": "u", "max_turns": 0})
        await _drain_worker(app)
        async with client.scope():
            run1 = await app.workflows.status(r1)
            run2 = await app.workflows.status(r2)

    assert run1 is not None and run1.status == "failed"
    assert run1.error is not None and "scope" in run1.error
    assert run2 is not None and run2.status == "failed"
    assert run2.error is not None and "max_turns" in run2.error


def test_missing_scope_and_bare_bool_approval_fail_closed() -> None:
    from karu.ai.workflow import _parse_approval_decision

    with pytest.raises(ai.AIError, match="must be a mapping"):
        _parse_approval_decision(
            True,
            expected_scope="tenant:alice",
            expected_run_id="r1",
            expected_step_id="ai_turn:1",
            expected_tool_call_id="tc-1",
        )
    with pytest.raises(ai.AIError, match="scope mismatch"):
        _parse_approval_decision(
            {"approved": True},
            expected_scope="tenant:alice",
            expected_run_id="r1",
            expected_step_id="ai_turn:1",
            expected_tool_call_id="tc-1",
        )
