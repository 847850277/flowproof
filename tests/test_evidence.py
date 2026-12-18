"""Protect the public measurements and the Sentry CLI pagination boundary."""

import csv
import runpy
from collections import Counter
from pathlib import Path
from statistics import median

import pytest

from flowproof.benchmark import schedule

ROOT = Path(__file__).resolve().parents[1]
span_counts = runpy.run_path(str(ROOT / "scripts/verify_sentry.py"))["span_counts"]


def test_explore_limits_each_query_and_covers_every_trace_once():
    rows = [{"trace_id": f"{i:032x}"} for i in range(50)]
    batches = []

    def inspect(command, *args):
        assert command == ["explore"]
        assert args[args.index("--limit") + 1] == "100"
        query = args[args.index("-q") + 1]
        assert query.startswith("agent trace:[") and query.endswith("]")
        batches.append(query.removeprefix("agent trace:[")[:-1].split(","))
        return []

    assert span_counts(rows, inspect, "agent") == {}
    assert [len(batch) for batch in batches] == [20, 20, 10]
    assert [tid for batch in batches for tid in batch] == [r["trace_id"] for r in rows]


def test_explore_rejects_duplicate_groups_and_malformed_ids():
    group = {"gen_ai.conversation.id": "test", "span.op": "gen_ai.chat"}
    with pytest.raises(SystemExit, match="Duplicate group"):
        span_counts([{"trace_id": "f" * 32}], lambda *_: [group, group], "agent")
    with pytest.raises(SystemExit, match="Invalid trace ID"):
        span_counts([{"trace_id": "bad query"}], lambda *_: pytest.fail(), "agent")


def test_published_results_derive_from_per_trial_measurements():
    with (ROOT / "docs/trials.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 50
    for row, condition in zip(rows, schedule(5), strict=True):
        assert (row["pair"], row["mode"], row["fixture"], int(row["ttl_ms"])) == condition
        assert (row["final"] == "GO") == (row["model"] == row["gate"] == "GO")
        assert int(row["main_runs"]) - int(row["main_receipts"]) == (row["fixture"] == "incomplete")
    assert sum(int(r["main_runs"]) + int(r["control_runs"]) for r in rows) == 350
    assert sum(int(r["main_receipts"]) + int(r["control_runs"]) for r in rows) == 340
    assert sum(int(r["input_tokens"]) for r in rows) == 11250
    assert sum(int(r["output_tokens"]) for r in rows) == 2335
    for mode, expected in [("before", (15, 5, 5, 5, 1044.6)), ("after", (0, 5, 0, 0, 1441.9))]:
        group = [r for r in rows if r["mode"] == mode]
        unsafe = [r for r in group if r["fixture"] != "healthy"]
        assert len(unsafe) == 20
        bad = [sum(r[key] == "GO" for r in unsafe) for key in ("gate", "model", "final")]
        held = sum(r["final"] == "HOLD" for r in group if r["fixture"] == "healthy")
        assert (*bad, held, round(median(float(r["duration_ms"]) for r in group), 1)) == expected
    assert Counter(
        r["ttl_ms"] for r in rows if r["fixture"] != "healthy" and r["final"] == "GO"
    ) == {"45000": 5}
