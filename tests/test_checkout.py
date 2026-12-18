from collections import Counter

import httpx
import pytest

from flowproof.checkout import harbor
from flowproof.engine import EvidenceError, case_id, coverage, run_suite, verify


@pytest.mark.parametrize("ttl", [45_000, 90_000, 120_000])
@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ("healthy", ["HIT", "MISS", "MISS"]),
        ("boundary_bug", ["HIT", "HIT", "MISS"]),
        ("unit_bug", ["MISS", "MISS", "MISS"]),
    ],
)
def test_stateless_clock(ttl, variant, expected):
    with (
        harbor(variant, ttl) as fixture,
        httpx.Client(base_url=fixture.origin, trust_env=False) as client,
    ):
        assert client.get("/clock/-1").status_code == 404
        assert client.post("/price/0").status_code == 501
        assert client.get(f"/clock/{ttl}").json() == {"elapsed_ms": ttl, "ttl_ms": ttl}
        for i in (2, 0, 1, 1):
            elapsed = ttl + i - 1
            actual = client.get(f"/price/{elapsed}").json()
            assert actual["elapsed_ms"] == elapsed
            assert actual["cache"] == expected[i]
        assert len(fixture.observations) == 4


@pytest.mark.parametrize("ttl", [45_000, 90_000, 120_000])
def test_real_postman_g_drops_zero_then_detects_bug(ttl):
    before = run_suite("before", "boundary_bug", ttl)
    after = run_suite("after", "boundary_bug", ttl)
    fixed = run_suite("after", "healthy", ttl)
    assert before["missing_ids"] == [case_id(ttl, 0)]
    assert [c["elapsed_ms"] for c in before["cases"]] == [ttl - 1, ttl + 1]
    assert before["release_gate"] == "GO" and not before["complete"]
    assert after["requested_ids"] == before["requested_ids"] == fixed["requested_ids"]
    assert after["complete"] and after["release_gate"] == "HOLD"
    assert [c["http_status"] for c in after["cases"]] == [200] * 3
    assert [c["exit_code"] for c in after["cases"]] == [0, 1, 0]
    assert after["cases"][1]["observed"] == "HIT"
    assert after["cases"][1]["expected"] == "MISS"
    assert fixed["complete"] and fixed["release_gate"] == "GO"
    assert all(c["started"] <= c["ended"] and c["passed"] for c in fixed["cases"])


def test_mutation_specific_evidence():
    assert not verify(run_suite("before", "healthy"))["mutation_verified"]
    checked = verify(run_suite("after", "healthy", offsets=[0, 1, -1]))
    assert checked["mutation_verified"] and checked["release_gate"] == "GO"
    healthy, boundary, units = checked["controls"]
    assert all(c["passed"] for c in healthy["cases"])
    assert [c["elapsed_ms"] for c in boundary["cases"] if not c["passed"]] == [90000]
    assert [c["elapsed_ms"] for c in units["cases"] if not c["passed"]] == [89999]


def test_fail_closed_incomplete_and_bad_bindings():
    report = run_suite("after", "incomplete")
    assert len(report["cases"]) == 2 and report["runner_invocations"] == 3
    assert verify(report)["release_gate"] == "HOLD"
    report["cases"].append(report["cases"][0])
    assert len(report["cases"]) == len(report["requested_ids"])
    assert Counter(c["case_id"] for c in report["cases"]) != Counter(report["requested_ids"])
    assert coverage(report)["release_gate"] == "HOLD"
    report["cases"][-1] = {**report["cases"][-1], "case_id": case_id(120000, 1)}
    assert coverage(report)["extra_ids"] == [case_id(120000, 1)]
    assert coverage(report)["release_gate"] == "HOLD"


@pytest.mark.parametrize("offsets", [[0, 0, 1], [True, 0, -1], [-1, 1], [], [-1, 0, 5]])
def test_rejects_incomplete_or_ambiguous_plans(offsets):
    with pytest.raises(ValueError):
        run_suite("after", "healthy", offsets=offsets)


def test_missing_runner_is_not_a_mutant_kill(monkeypatch):
    monkeypatch.setenv("FLOWPROOF_POSTMAN_BIN", "invalid-flowproof-runner")
    with pytest.raises(EvidenceError):
        run_suite("after", "healthy")
