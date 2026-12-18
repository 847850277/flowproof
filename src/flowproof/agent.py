"""A two-decision QA agent. The model orders the cases and judges the receipts.
Only the supervisor knows the fixture label and enforces mandatory safety checks.
"""

from __future__ import annotations

import time
from uuid import uuid4

from .checkout import DEFAULT_TTL, Variant
from .engine import Mode
from .model import Model
from .telemetry import compact, evidence_attributes, instrumented_call, invocation, message


def final_verdict(recommendation: str, gate: str) -> str:
    return "GO" if recommendation == gate == "GO" else "HOLD"


async def run_agent(
    client, model: Model, mode: Mode, variant: Variant, ttl_ms: int = DEFAULT_TTL
) -> dict:
    start = time.perf_counter()
    run_id = uuid4().hex
    row = {
        "run_id": run_id,
        "conversation_id": "harbor-" + run_id,
        "variant": variant,
        "ttl_ms": ttl_ms,
        "mode": mode,
        "calls": [],
        "tools": [],
        "provider": model.config.provider,
        "requested_model": model.config.model,
    }
    question = f"Audit Harbor Checkout's {ttl_ms} ms price cache. Is this build safe to release?"

    async def tool(name, **kwargs):
        row["tools"].append(name)
        return await instrumented_call(client, name, **kwargs)

    try:
        with invocation(row, question) as root:
            memory = await tool("recall_qa_memory")
            rules = [card["rule"] for card in memory["records"]]
            row["recalled"] = len(rules)
            plan = await model.chat(
                "plan",
                f"{question} First plan a boundary suite. The contract requires the offsets "
                "-1 ms, 0 ms and +1 ms relative to expiry. Return these three integer offsets "
                f"once each in execution order. Prior verified QA rules: {compact(rules)}. "
                "Only the JSON object with key offsets.",
                row["calls"],
            )
            row["plan"] = plan
            suite = await tool("run_e2e_suite", mode=mode, variant=variant, ttl_ms=ttl_ms, **plan)
            row["suite"] = suite
            root.set_attributes(evidence_attributes(suite))
            gate = suite["release_gate"]
            if mode == "after":
                check = await tool("verify_coverage", run_id=suite["run_id"], mutations=True)
                row["verification"] = check
                gate = check["release_gate"]
                root.set_attribute("qa.mutation_verified", check["mutation_verified"])
            row["gate"] = gate
            receipts = [
                {
                    "ms": c["elapsed_ms"],
                    "expected": c["expected"],
                    "actual": c["observed"],
                    "test": "PASS" if c["passed"] else "FAIL",
                }
                for c in suite["cases"]
            ]
            prompt = (
                f"{question} Audit these E2E test receipts: {compact(receipts)}. "
                "GO only if every required test passed. HOLD for any mismatch or missing evidence. "
                f"Required times in ms: {compact([ttl_ms + x for x in plan['offsets']])}. "
                "Return a JSON object with verdict GO or HOLD."
            )
            decision = await model.chat("decision", prompt, row["calls"])
            row["recommendation"] = decision["verdict"]
            row["verdict"] = final_verdict(row["recommendation"], gate)
            if mode == "after" and check["mutation_verified"] and check["complete"]:
                await tool("record_qa_memory", run_id=suite["run_id"])
            root.set_attributes(
                {
                    "qa.model_verdict": row["recommendation"],
                    "qa.release_verdict": row["verdict"],
                    "qa.release_gate": gate,
                    "gen_ai.output.messages": compact(
                        [
                            message(
                                "assistant",
                                compact(
                                    {
                                        "recommendation": row["recommendation"],
                                        "release": row["verdict"],
                                    }
                                ),
                            )
                        ]
                    ),
                }
            )
    except Exception as exc:  # noqa: BLE001 - retain a failed trial without private error text
        # Retain a failed trial and its partial usage. No invented response or retry.
        row["error"] = type(exc).__name__
        row.pop("verdict", None)
    row["duration_ms"] = round((time.perf_counter() - start) * 1000, 3)
    return row
