import os
from collections import Counter

import pytest

from flowproof.agent import final_verdict
from flowproof.benchmark import markdown, schedule
from flowproof.cli import main
from flowproof.model import ConfigurationError, ModelError, Settings, decode
from flowproof.telemetry import public_label, resolve_traces_sample_rate


def test_schedule_balanced_and_paired():
    rows = list(schedule(5))
    assert len(rows) == 50
    assert Counter((mode, v, ttl) for _, mode, v, ttl in rows).most_common()[-1][1] == 5
    for a, b in zip(rows[::2], rows[1::2], strict=True):
        assert a[0] == b[0] and a[2:] == b[2:]
        assert {a[1], b[1]} == {"before", "after"}
    assert "n/a" in markdown([], 50)


@pytest.mark.parametrize(
    ("model", "gate", "want"),
    [
        ("GO", "GO", "GO"),
        ("GO", "HOLD", "HOLD"),
        ("HOLD", "GO", "HOLD"),
        ("HOLD", "HOLD", "HOLD"),
    ],
)
def test_both_must_agree(model, gate, want):
    assert final_verdict(model, gate) == want


def test_reject_noncontractual_data():
    with pytest.raises(ModelError):
        decode("plan", '{"offsets":[1,1,1]}')
    with pytest.raises(ModelError):
        decode("decision", '{"extra":"not allowed"}')
    for label in ["https://example.invalid", "id@example.invalid", "/absolute/path", "a" * 50]:
        with pytest.raises(ValueError):
            public_label(label)


def test_no_credential_no_substitution(monkeypatch, capsys, tmp_path):
    for k in list(os.environ):
        if k.startswith("FLOWPROOF_LLM_"):
            monkeypatch.delenv(k)
    for cmd in ("demo", "eval"):
        assert main([cmd]) == 2
    assert "FLOWPROOF_LLM_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()
    monkeypatch.setenv("FLOWPROOF_LLM_MODEL", "public-model")
    monkeypatch.setenv("FLOWPROOF_LLM_BASE_URL", "http://external.invalid/v1")
    monkeypatch.setenv("FLOWPROOF_LLM_API_KEY", "private-test-sentinel")
    with pytest.raises(ConfigurationError):
        Settings.load()
    monkeypatch.setenv("FLOWPROOF_LLM_BASE_URL", "https://example.invalid/v1")
    assert "private-test-sentinel" not in repr(Settings.load())


def test_health_uses_real_runner_without_llm(capsys):
    assert main(["health"]) == 0
    assert "3/3" in capsys.readouterr().out


def test_sample_rate_defaults(monkeypatch):
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE")
    assert resolve_traces_sample_rate("development") == 1
    assert resolve_traces_sample_rate("production") == 0.1
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.5")
    with pytest.raises(ValueError):
        resolve_traces_sample_rate("production")


def test_provider_needs_explicit_destination(monkeypatch):
    monkeypatch.setenv("FLOWPROOF_LLM_PROVIDER", "custom")
    monkeypatch.delenv("FLOWPROOF_LLM_BASE_URL", raising=False)
    with pytest.raises(ConfigurationError):
        Settings.load()
