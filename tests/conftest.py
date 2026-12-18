import pytest


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Never discover the developer's .env or persistent memory from a test."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SENTRY_DSN", "")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "test")
    monkeypatch.setenv("SENTRY_RELEASE", "flowproof@0.1.0")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1")
