"""Capture SDK 3.1 envelopes in memory. No invention of model responses or token counts."""

import asyncio
import json
import os
from uuid import uuid4

import httpx
import pytest
import sentry_sdk as sdk
from sentry_sdk.transport import Transport

from flowproof.agent import run_agent
from flowproof.client import connect
from flowproof.engine import EvidenceError
from flowproof.model import Model, Settings
from flowproof.telemetry import USER, init_sentry, instrumented_call, invocation


class Capture(Transport):
    def __init__(self):
        super().__init__()
        self.spans = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "span":
                self.spans.extend(item.payload.json["items"])

    def decoded(self):
        sdk.flush(timeout=5)
        return [(s, {k: v["value"] for k, v in s["attributes"].items()}) for s in self.spans]


@pytest.fixture
def capture(monkeypatch):
    cap = Capture()
    monkeypatch.setattr("sys.argv", ["test-process", "private-argument-sentinel"])
    monkeypatch.setenv("SENTRY_AGENT_HINTS", "0")
    init_sentry(transport=cap)
    yield cap
    sdk.get_client().close()
    sdk.init(dsn="", default_integrations=False, auto_enabling_integrations=False)


def test_real_mcp_hierarchy_memory_and_safety(capture):
    run_id = uuid4().hex
    trial = {
        "variant": "boundary_bug",
        "ttl_ms": 90000,
        "mode": "after",
        "run_id": run_id,
        "conversation_id": "harbor-" + run_id,
    }

    async def operation():
        async with connect("span-check") as c:
            with invocation(trial, "Check the synthetic checkout boundary"):
                result = await instrumented_call(
                    c,
                    "run_e2e_suite",
                    mode="after",
                    variant="boundary_bug",
                    offsets=[-1, 0, 1],
                    ttl_ms=90000,
                )
                rid = result["run_id"]
                await instrumented_call(c, "verify_coverage", run_id=rid)
                await instrumented_call(c, "record_qa_memory", run_id=rid)
                await instrumented_call(c, "recall_qa_memory")
                with pytest.raises(EvidenceError):
                    await instrumented_call(c, "verify_coverage", run_id="unknown")

    asyncio.run(operation())
    items = capture.decoded()
    assert {s["trace_id"] for s, _ in items} == {trial["trace_id"]}
    root, attrs = next((s, a) for s, a in items if a["sentry.op"] == "gen_ai.invoke_agent")
    assert json.loads(attrs["gen_ai.input.messages"])[0]["role"] == "user"
    ai = [a for _, a in items if a["sentry.op"].startswith("gen_ai.")]
    assert all(a["gen_ai.conversation.id"] == trial["conversation_id"] for a in ai)
    assert all(a["user.id"] == USER for a in ai)
    tools = [s for s, a in items if a["sentry.op"] == "gen_ai.execute_tool"]
    assert len(tools) == 5 and all(t["parent_span_id"] == root["span_id"] for t in tools)
    assert sum(t["status"] == "error" for t in tools) == 1
    memory = [(s, a) for s, a in items if a["sentry.op"] == "gen_ai.memory.client"]
    assert {a["gen_ai.operation.name"] for s, a in memory} == {"search_memory", "upsert_memory"}
    assert all(a["gen_ai.memory.record.count"] == 1 for s, a in memory)
    cases = [(s, a) for s, a in items if a["sentry.op"] == "qa.case"]
    assert len(cases) == 12
    assert all(s["end_timestamp"] >= s["start_timestamp"] for s, _ in cases)
    assert all(s["parent_span_id"] in {t["span_id"] for t in tools} for s, _ in cases)
    assert any(
        a["qa.elapsed_ms"] == 90000
        and a["qa.observed_result"] == "HIT"
        and a["qa.expected_result"] == "MISS"
        for s, a in cases
    )
    raw = json.dumps(capture.spans)
    for forbidden in (
        "private-argument-sentinel",
        "server.address",
        "process.command_args",
        "http://",
        "https://",
        "/home/",
        "/workspace/",
        "Authorization",
    ):
        assert forbidden not in raw


@pytest.mark.skipif(
    os.getenv("FLOWPROOF_LIVE_TEST") != "1", reason="Opt in to a real model via FLOWPROOF_LIVE_TEST"
)
def test_real_provider_chat_and_conversation(capture):
    async def exercise():
        async with (
            connect("live-test") as c,
            httpx.AsyncClient(trust_env=False, timeout=60) as http,
        ):
            return await run_agent(c, Model(Settings.load(), http), "after", "boundary_bug")

    row = asyncio.run(exercise())
    assert "error" not in row and row["verdict"] == "HOLD"
    assert len(row["calls"]) == 2
    spans = capture.decoded()
    chats = {a["qa.stage"]: a for s, a in spans if a["sentry.op"] == "gen_ai.chat"}
    for usage in row["calls"]:
        attrs = chats[usage["stage"]]
        for key in ("input_tokens", "output_tokens"):
            assert attrs["gen_ai.usage." + key] == usage[key] > 0
        assert attrs["gen_ai.conversation.id"] == row["conversation_id"]
        for direction, role in (("input", "user"), ("output", "assistant")):
            msg = json.loads(attrs[f"gen_ai.{direction}.messages"])[0]
            assert msg["role"] == role and msg["parts"][0]["type"] == "text"
    raw = json.dumps(capture.spans)
    assert Settings.load().endpoint not in raw
    assert not Settings.load().key or Settings.load().key not in raw
