"""Reconcile a FlowProof JSONL run against three read-only Sentry CLI views."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path


def query(command, project, *args, period):
    result = subprocess.run(
        ["sentry", *command, project, "--json", "--fresh", "--period", period, *args],
        capture_output=True,
        timeout=60,
        check=False,
        env={**os.environ, "SENTRY_NO_TELEMETRY": "1", "SENTRY_DISABLE_UPDATE_CHECK": "1"},
    )
    if result.returncode:
        raise SystemExit(
            f"Sentry {command[0]} failed (exit {result.returncode}). Check CLI access and period."
        )
    payload = json.loads(result.stdout)
    return payload["data"] if isinstance(payload, dict) else payload


def compare(row, traces, convos, spans):
    cid = row["conversation_id"]
    conv = convos.get(cid, {})
    n_model = len(row["calls"])
    n_tools = len(row["tools"])
    n_memory = sum(t in {"recall_qa_memory", "record_qa_memory"} for t in row["tools"])
    inp = sum(c["input_tokens"] for c in row["calls"])
    out = sum(c["output_tokens"] for c in row["calls"])
    chat = spans.get((cid, "gen_ai.chat"), {})
    return {
        "trace": row.get("trace_id") in traces,
        "conversation": conv.get("traceCount") == 1
        and conv.get("toolCalls") == n_tools
        and conv.get("llmCalls") == n_model
        and conv.get("totalTokens") == inp + out,
        "usage": chat.get("sum(gen_ai.usage.input_tokens)") == inp
        and chat.get("sum(gen_ai.usage.output_tokens)") == out,
        "spans": all(
            spans.get((cid, "gen_ai." + op), {}).get("count()") == expected
            for op, expected in (
                ("invoke_agent", 1),
                ("chat", n_model),
                ("execute_tool", n_tools),
                ("memory.client", n_memory),
            )
        ),
    }


def span_counts(rows, fetch, filter_expr):
    """Avoid duplicate or missing groups across tied Explore result pages."""
    spans = {}
    # Four operations per trial. Keep every request below the 100-row page.
    for start in range(0, len(rows), 20):
        ids = [row["trace_id"] for row in rows[start : start + 20]]
        if not all(re.fullmatch("[a-f0-9]{32}", tid) for tid in ids):
            raise SystemExit("Invalid trace ID.")
        data = fetch(
            ["explore"],
            "--dataset",
            "spans",
            "-F",
            "gen_ai.conversation.id",
            "-F",
            "span.op",
            "-F",
            "count()",
            "-F",
            "sum(gen_ai.usage.input_tokens)",
            "-F",
            "sum(gen_ai.usage.output_tokens)",
            "--limit",
            "100",
            "-q",
            f"{filter_expr} trace:[{','.join(ids)}]",
        )
        for item in data:
            key = item["gen_ai.conversation.id"], item["span.op"]
            if key in spans:
                raise SystemExit("Duplicate group returned by Explore. Cannot certify counts.")
            spans[key] = item
    return spans


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", help="Explicit org/project")
    p.add_argument("runs", type=Path, help="Path to a demo or eval runs.jsonl")
    p.add_argument("--period", default="1h", help="Use a narrow window around the run")
    args = p.parse_args()
    if args.project.startswith("-") or args.project.count("/") != 1:
        p.error("Pass an explicit organization/project")
    rows = [json.loads(line) for line in args.runs.read_text().splitlines()]
    if not rows or any("error" in row or not row.get("trace_id") for row in rows):
        raise SystemExit("Cannot certify failed, empty or unsampled runs.")
    n = len(rows)
    if any(len({r[key] for r in rows}) != n for key in ("trace_id", "conversation_id", "run_id")):
        raise SystemExit("Expected one unique trace, conversation and invocation per run.")

    def fetch(command, *flags):
        return query(command, args.project, *flags, period=args.period)

    traces = {
        item["trace"] for item in fetch(["trace", "list"], "--fields", "trace", "--limit", "1000")
    }
    filter_expr = 'gen_ai.agent.name:"FlowProof QA Agent"'
    convos = {
        item["conversationId"]: item
        for item in fetch(
            ["agent-conversation", "list"],
            "--fields",
            "conversationId,llmCalls,toolCalls,totalTokens,traceCount",
            "--limit",
            "100",
            "-q",
            filter_expr,
        )
    }
    spans = span_counts(rows, fetch, filter_expr)
    matches = [compare(row, traces, convos, spans) for row in rows]
    print(" | ".join(f"{key} {sum(m[key] for m in matches)}/{n}" for key in matches[0]))
    if not all(all(m.values()) for m in matches):
        raise SystemExit(
            "Incomplete match. Allow time for indexing and select a narrow time window."
        )
    tokens = sum(c["input_tokens"] + c["output_tokens"] for row in rows for c in row["calls"])
    print(f"Verified {tokens} tokens across {n} independent conversations.")


if __name__ == "__main__":
    main()
