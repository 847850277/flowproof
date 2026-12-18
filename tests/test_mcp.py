import asyncio
import json

import pytest

from flowproof.client import call, connect
from flowproof.engine import EvidenceError
from flowproof.memory import CardStore


def test_real_stdio_mcp_and_persistent_provenance():
    async def exercise():
        async with connect("test-card") as c:
            assert (await call(c, "recall_qa_memory"))["records"] == []
            before = await call(
                c, "run_e2e_suite", mode="before", variant="boundary_bug", offsets=[-1, 0, 1]
            )
            assert len(before["cases"]) == 2
            with pytest.raises(EvidenceError):
                await call(c, "record_qa_memory", run_id=before["run_id"])
            with pytest.raises(EvidenceError):
                await call(c, "verify_coverage", run_id="unknown")
            with pytest.raises(EvidenceError):
                await call(
                    c, "run_e2e_suite", mode="after", variant="healthy", offsets=[-1, False, 1]
                )
            after = await call(
                c,
                "run_e2e_suite",
                mode="after",
                variant="boundary_bug",
                offsets=[-1, 0, 1],
                ttl_ms=45_000,
            )
            rid = after["run_id"]
            after["cases"].clear()  # client cannot rewrite the server's stored evidence
            check = await call(c, "verify_coverage", run_id=rid, mutations=False)
            assert check["complete"] and check["release_gate"] == "HOLD"
            with pytest.raises(EvidenceError):
                await call(c, "record_qa_memory", run_id=rid)
            valid = await call(c, "verify_coverage", run_id=rid)
            assert valid["mutation_verified"] and valid["complete"]
            saved = await call(c, "record_qa_memory", run_id=rid)
            assert saved["records"][0]["source_run_id"] == rid
            assert await call(c, "record_qa_memory", run_id=rid) == saved
        async with connect("test-card") as fresh:
            assert await call(fresh, "recall_qa_memory") == saved
            with pytest.raises(EvidenceError):
                await call(fresh, "verify_coverage", run_id=rid)
        async with connect("other") as other:
            assert (await call(other, "recall_qa_memory"))["records"] == []

    asyncio.run(exercise())
    assert CardStore("test-card").path.stat().st_mode & 0o777 == 0o600


def test_card_path_and_content_isolation(tmp_path):
    with pytest.raises(ValueError):
        CardStore("../escape")
    store = CardStore("test")
    store.path.write_text(json.dumps({"rule": "not a synthetic card"}))
    with pytest.raises(ValueError):
        store.recall()
    store.path.unlink()
    store.path.symlink_to(tmp_path / "unrelated")
    with pytest.raises(ValueError):
        store.recall()
