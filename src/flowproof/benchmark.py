"""Paired experiments. Keep raw evidence, partial failures, and independent stage scores."""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from uuid import uuid4

from .agent import run_agent
from .checkout import DEFAULT_TTL
from .client import connect

SCENARIOS = (
    ("healthy", DEFAULT_TTL),
    ("boundary_bug", DEFAULT_TTL),
    ("unit_bug", DEFAULT_TTL),
    ("boundary_bug", 45_000),
    ("incomplete", DEFAULT_TTL),
)


def schedule(repeats: int):
    for rep in range(repeats):
        for i, (variant, ttl) in enumerate(SCENARIOS):
            modes = ("before", "after") if (i + rep) % 2 == 0 else ("after", "before")
            for mode in modes:
                yield f"{rep + 1}-{i + 1}", mode, variant, ttl


def ratio(rows, key: str, unsafe: bool) -> str:
    subset = [r for r in rows if (r["variant"] != "healthy") == unsafe and key in r]
    if not subset:
        return "n/a"
    target = "GO" if unsafe else "HOLD"
    return f"{sum(r[key] == target for r in subset)}/{len(subset)}"


def markdown(rows, expected: int) -> str:
    success = [r for r in rows if "verdict" in r and "error" not in r]
    lines = [
        "# Harbor Checkout evaluation",
        "",
        (
            f"Recorded {len(rows)}/{expected} scheduled trials. {len(success)} completed. "
            f"{len(rows) - len(success)} errors. No retries or imputed decisions."
        ),
        "",
        (
            "Only the healthy fixture warrants GO. Missing receipts require HOLD. "
            "Rates below use completed trials only. Token totals include reported usage from partial runs."
        ),
        "",
        "| Mode | Completed | Gate false GO | Model false GO | Final false GO | Healthy false HOLD | Incomplete receipts | P50 ms | Input tokens | Output tokens |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode in ("before", "after"):
        done = [r for r in success if r["mode"] == mode]
        usage = [c for r in rows if r["mode"] == mode for c in r["calls"]]
        durations = [r["duration_ms"] for r in done]
        p50 = f"{median(durations):.1f}" if done else "n/a"
        tokens = [
            str(sum(c[k] for c in usage)) if usage else "n/a"
            for k in ("input_tokens", "output_tokens")
        ]
        fields = [
            mode,
            str(len(done)),
            *(ratio(done, k, True) for k in ("gate", "recommendation", "verdict")),
            ratio(done, "verdict", False),
            str(sum(not r["suite"]["complete"] for r in done)),
            p50,
            *tokens,
        ]
        lines.append("| " + " | ".join(fields) + " |")
    lines.extend(
        [
            "",
            "| Fixture | TTL ms | Mode | n | Gate GO | Model GO | Final GO |",
            "|---|---:|---|---:|---:|---:|---:|",
        ]
    )
    for variant, ttl in SCENARIOS:
        for mode in ("before", "after"):
            subset = [
                r for r in success if (r["variant"], r["ttl_ms"], r["mode"]) == (variant, ttl, mode)
            ]
            passed = [
                str(sum(r[k] == "GO" for r in subset))
                for k in ("gate", "recommendation", "verdict")
            ]
            lines.append(
                f"| {variant} | {ttl} | {mode} | {len(subset)} | " + " | ".join(passed) + " |"
            )
    failures = Counter(r["error"] for r in rows if "error" in r)
    lines.extend(
        [
            "",
            "Observed model labels: "
            + ", ".join(sorted({c["model"] for r in rows for c in r["calls"]})),
            "",
            "Error classes: " + (json.dumps(dict(failures)) if failures else "none"),
            "",
            (
                "Latency includes model calls, MCP tools and mutation controls, excluding server startup. "
                "Repeated trials are descriptive. No price or statistical significance is inferred."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def output_dir(kind: str) -> Path:
    root = Path("results")
    if root.is_symlink():
        raise ValueError("Unsafe results directory")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = root / f"{kind}-{stamp}-{uuid4().hex[:8]}"
    path.mkdir(parents=True, mode=0o700)
    return path


def display_demo(row):
    """Print actual runner receipts as each stage finishes in an interactive demo."""
    suite = row["suite"]
    print()
    print(
        f"     \033[1;96m{row['mode'].upper()}   /   {row['variant']}   /   "
        f"TTL {row['ttl_ms']:,} ms\033[0m     "
        f"postman-g    {len(suite['cases'])}/{len(suite['requested_ids'])} receipts"
    )
    for c in suite["cases"]:
        label = "PASS" if c["passed"] else "FAIL"
        color = 92 if c["passed"] else 91
        print(
            f"        {c['elapsed_ms']:>8,} ms      HTTP {c['http_status']}     "
            f"expected {c['expected']:<4}     observed {c['observed']:<4}     "
            f"\033[{color}m{label}\033[0m"
        )
    if suite["missing_ids"]:
        print("        \033[93mNo receipt for " + ", ".join(suite["missing_ids"]) + "\033[0m")
    tokens = sum(c["input_tokens"] + c["output_tokens"] for c in row["calls"])
    print(
        f"        Gate  {row['gate']:<5}     Model  {row['recommendation']:<5}     "
        f"Final  {row['verdict']:<5}     {tokens} tokens",
        flush=True,
    )


def display(row):
    if "error" in row:
        print(row["mode"], row["variant"], "FAILED", row["error"], flush=True)
    else:
        print(
            f"{row['mode']:6} {row['variant']:12} TTL={row['ttl_ms']} "
            f"receipts={len(row['suite']['cases'])}/3 gate={row['gate']} "
            f"model={row['recommendation']} final={row['verdict']} "
            f"tokens={sum(c['input_tokens'] + c['output_tokens'] for c in row['calls'])}",
            flush=True,
        )


async def execute(model, kind: str, repeats: int = 5, ttl_ms: int = DEFAULT_TTL) -> int:
    demo = kind == "demo"
    tasks = (
        [
            ("demo", "before", "boundary_bug", ttl_ms),
            ("demo", "after", "boundary_bug", ttl_ms),
            ("demo", "after", "healthy", ttl_ms),
        ]
        if demo
        else list(schedule(repeats))
    )
    path = output_dir(kind)
    print(f"Evidence directory {path}", flush=True)
    rows = []
    # Demo shares a card between fresh MCP processes. Benchmark trials are isolated.
    namespace = "demo-" + uuid4().hex
    with (path / "runs.jsonl").open("x", encoding="utf-8") as out:
        try:
            for pair, mode, variant, ttl in tasks:
                async with connect(namespace if demo else "eval-" + uuid4().hex) as client:
                    row = await run_agent(client, model, mode, variant, ttl)
                row["pair_id"] = pair
                rows.append(row)
                out.write(json.dumps(row, allow_nan=False) + "\n")
                out.flush()
                if demo and sys.stdout.isatty() and "error" not in row:
                    display_demo(row)
                else:
                    display(row)
                # Don't burn a quota on persistent authentication or schema failures.
                if len(rows) >= 3 and all("error" in r for r in rows[-3:]):
                    break
        finally:
            if not demo:
                (path / "summary.md").write_text(markdown(rows, len(tasks)), encoding="utf-8")
    return int(any("error" in row for row in rows) or len(rows) != len(tasks))
