"""Local stdio MCP. No model-provided URL, command, file name or arbitrary memory text."""

import os
from collections import OrderedDict

from mcp.server.fastmcp import FastMCP
from pydantic import StrictInt

from .checkout import DEFAULT_TTL, Variant
from .engine import Mode, run_suite, verify
from .memory import CardStore


def create_server(namespace: str) -> FastMCP:
    mcp = FastMCP("FlowProof", log_level="ERROR")
    store = CardStore(namespace)
    runs = OrderedDict()
    verified = set()

    @mcp.tool()
    def run_e2e_suite(
        mode: Mode, variant: Variant, offsets: list[StrictInt], ttl_ms: StrictInt = DEFAULT_TTL
    ) -> dict[str, object]:
        """Run Harbor's price contract through postman-g. Supply -1, 0 and 1 once each."""
        suite = run_suite(mode, variant, ttl_ms, offsets)
        runs[suite["run_id"]] = suite
        if len(runs) > 128:
            expired, _ = runs.popitem(last=False)
            verified.discard(expired)
        return suite

    @mcp.tool()
    def verify_coverage(run_id: str, mutations: bool = True) -> dict[str, object]:
        """Check stored case receipts by ID. Optionally test both mutants and a healthy control."""
        if run_id not in runs:
            raise ValueError("No such run in this MCP session")
        suite = runs[run_id]
        result = verify(suite, mutations)
        if result["complete"] and result.get("mutation_verified") and suite["mode"] == "after":
            verified.add(run_id)
        return result

    @mcp.tool()
    def recall_qa_memory() -> dict[str, object]:
        """Read the isolated, typed Harbor Checkout regression card."""
        return {"records": store.recall()}

    @mcp.tool()
    def record_qa_memory(run_id: str) -> dict[str, object]:
        """Upsert a fixed contract card with evidence from a mutation-verified run."""
        if run_id not in verified:
            raise ValueError("Only a complete, verified after run can supply evidence")
        return {"records": [store.save(run_id)]}

    return mcp


if __name__ == "__main__":
    create_server(os.getenv("FLOWPROOF_MEMORY_NAMESPACE", "harbor")).run(transport="stdio")
