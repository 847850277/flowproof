"""The QA supervisor and tests both use the real MCP stdio wire protocol."""

import os
import sys
from contextlib import asynccontextmanager

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .engine import EvidenceError, runner_path

TOOLS = {"run_e2e_suite", "verify_coverage", "recall_qa_memory", "record_qa_memory"}


@asynccontextmanager
async def connect(namespace: str):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "flowproof.mcp_server"],
        env={
            "FLOWPROOF_MEMORY_NAMESPACE": namespace,
            "FLOWPROOF_POSTMAN_BIN": runner_path(),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONNOUSERSITE": "1",
        },
    )
    with open(os.devnull, "w") as errors:  # noqa: ASYNC230 - stdio_client needs a file descriptor
        async with (
            stdio_client(params, errlog=errors) as (reader, writer),
            ClientSession(reader, writer) as client,
        ):
            await client.initialize()
            if {tool.name for tool in (await client.list_tools()).tools} != TOOLS:
                raise EvidenceError("Unexpected MCP tool set")
            yield client


async def call(client: ClientSession, name: str, **arguments) -> dict:
    if name not in TOOLS:
        raise EvidenceError("Unsupported tool")
    result = await client.call_tool(name, arguments)
    if result.isError or not isinstance(result.structuredContent, dict):
        raise EvidenceError("MCP tool failed or returned no structured evidence")
    return result.structuredContent
