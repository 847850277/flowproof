"""Run a separate postman-flow document for each case, including after a failed check."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Literal
from uuid import uuid4

from .checkout import CONTRACT, DEFAULT_TTL, Checkout, Variant, harbor

Mode = Literal["before", "after"]
OFFSETS = (-1, 0, 1)
FLOW = Path(__file__).with_name("price.http.yml")


class EvidenceError(RuntimeError):
    """An infrastructure error. Never count it as a detected service defect."""


def runner_path() -> str:
    exe = shutil.which(os.environ.get("FLOWPROOF_POSTMAN_BIN") or "postman-g")
    if not exe:
        raise EvidenceError("Install postman-g or set FLOWPROOF_POSTMAN_BIN")
    return exe


def case_id(ttl_ms: int, offset: int) -> str:
    return f"price-v1-{ttl_ms}ms{offset:+d}"


def execute_case(service: Checkout, offset: int) -> dict:
    elapsed = service.ttl_ms + offset
    expected = "HIT" if offset < 0 else "MISS"
    cmd = [
        runner_path(),
        "run",
        str(FLOW),
        "--json",
        "--no-follow-redirects",
        "--timeout-ms",
        "3000",
        "--input",
        f"host={service.origin}",
        "--input",
        f"elapsed={elapsed}",
        "--input",
        f"expected={expected}",
    ]
    count = len(service.observations)
    start = time.time()
    try:
        # No proxies, DSN, LLM credentials, user profile, or model-supplied paths.
        proc = subprocess.run(
            cmd, check=False, capture_output=True, timeout=8, env={"TOKIO_WORKER_THREADS": "1"}
        )
        end = time.time()
        data = json.loads(proc.stdout)
        (file,) = data["files"]
        report = file["report"]
        (request,) = report["requests"]
        assertions = [a["success"] for a in request["assertions"]]
        (observation,) = service.observations[count:]
        actual = observation["cache"]
        passed = actual == expected
        # A failed flow has no exports. Cross-check its assertion against the
        # fixture's independent HTTP observation, never just the exit code.
        if not (
            data["schema_version"] == 1
            and request["status"] == 200
            and observation["elapsed_ms"] == elapsed
            and actual in ("HIT", "MISS")
            and assertions == [True, True, passed]
            and all(item["success"] is passed for item in (data, report, request))
            and proc.returncode == (0 if passed else 1)
            and (not passed or report["outputs"] == {"actual": actual, "clock_ms": elapsed})
        ):
            raise EvidenceError("Uncorroborated test result")
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError) as exc:
        raise EvidenceError("Missing or malformed postman-g evidence") from exc
    return {
        "case_id": case_id(service.ttl_ms, offset),
        "elapsed_ms": elapsed,
        "expected": expected,
        "observed": actual,
        "passed": passed,
        "http_status": request["status"],
        "exit_code": proc.returncode,
        "started": start,
        "ended": end,
    }


def coverage(suite: dict) -> dict:
    requested = Counter(suite["requested_ids"])
    executed = Counter(row["case_id"] for row in suite["cases"])
    required = Counter(case_id(suite["ttl_ms"], x) for x in OFFSETS)
    complete = requested == executed == required
    # The baseline intentionally trusts whatever nonempty evidence it got.
    allowed = bool(executed) and all(c["passed"] for c in suite["cases"])
    if suite["mode"] == "after" and not complete:
        allowed = False
    return {
        "complete": complete,
        "missing_ids": sorted((required - executed).elements()),
        "extra_ids": sorted((executed - required).elements()),
        "release_gate": "GO" if allowed else "HOLD",
    }


def run_suite(
    mode: Mode,
    variant: Variant,
    ttl_ms: int = DEFAULT_TTL,
    offsets: tuple[int, ...] | list[int] = OFFSETS,
) -> dict:
    if mode not in ("before", "after"):
        raise ValueError("Invalid mode")
    if (
        len(offsets) != len(OFFSETS)
        or any(type(x) is not int for x in offsets)
        or set(offsets) != set(OFFSETS)
    ):
        raise ValueError("Require each contractual offset (-1, 0, 1) exactly once")
    # Intentional fault in this experiment's adapter, never in the Rust engine.
    selected = [x for x in offsets if x] if mode == "before" else list(offsets)
    with harbor(variant, ttl_ms) as service:
        cases = [execute_case(service, x) for x in selected]
    total_ran = len(cases)
    if variant == "incomplete":
        # The last receipt disappears AFTER the Rust run. Do not synthesize it.
        cases.pop()
    suite = {
        "run_id": uuid4().hex,
        "contract_version": CONTRACT,
        "mode": mode,
        "variant": variant,
        "ttl_ms": ttl_ms,
        "offsets": list(offsets),
        "requested_ids": [case_id(ttl_ms, x) for x in offsets],
        "runner_invocations": total_ran,
        "cases": cases,
    }
    return {**suite, **coverage(suite)}


def verify(suite: dict, mutations: bool = True) -> dict:
    """Run the same adapter/plan against independent, known fixtures."""
    result = coverage(suite)
    result["run_id"] = suite["run_id"]
    if mutations:
        controls = [
            run_suite(suite["mode"], v, suite["ttl_ms"], suite["offsets"])
            for v in ("healthy", "boundary_bug", "unit_bug")
        ]
        expected = [set(), {suite["ttl_ms"]}, {suite["ttl_ms"] - 1}]
        # Check the specific failing clock instant, not merely a failing process.
        valid = all(
            control["complete"]
            and {c["elapsed_ms"] for c in control["cases"] if not c["passed"]} == failures
            for control, failures in zip(controls, expected, strict=True)
        )
        result.update(controls=controls, mutation_verified=valid)
        if not valid and suite["mode"] == "after":
            result["release_gate"] = "HOLD"
    return result
