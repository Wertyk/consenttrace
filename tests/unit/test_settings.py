import logging
from pathlib import Path

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from consenttrace.config.settings import Settings
from consenttrace.main.cli import app

SECRETS = ("SENTRY_DSN", "SENTRY_AUTH_TOKEN", "OLLAMA_API_KEY", "SENTRY_ADMIN_PASSWORD")


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)


def test_secrets_are_redacted(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    for name in SECRETS:
        monkeypatch.setenv(name, f"secret-{name}")
    settings = Settings(_env_file=None)
    logging.getLogger(__name__).warning("Settings %s %r", settings, settings)
    assert caplog.records
    for name in SECRETS:
        value = getattr(settings, name)
        assert isinstance(value, SecretStr)
        assert value.get_secret_value() == f"secret-{name}"
        for output in (str(settings), repr(settings), caplog.text, settings.model_dump_json()):
            assert value.get_secret_value() not in output


def test_empty_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fixture = tmp_path / "empty.env"
    fixture.write_text('SENTRY_DSN=""\nAGENT_MODEL=\n', encoding="utf-8")
    monkeypatch.setenv("SENTRY_ADMIN_PASSWORD", "")
    settings = Settings(_env_file=fixture)
    assert settings.SENTRY_DSN is None
    assert settings.AGENT_MODEL is None
    assert settings.SENTRY_ADMIN_PASSWORD is None


def test_doctor_only_reports_presence(monkeypatch: pytest.MonkeyPatch):
    for name in Settings.model_fields:
        if name != "USER_MODEL":
            monkeypatch.setenv(name, f"private-{name}")
    result = CliRunner().invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert result.output.splitlines() == [
        f"{name}: {'missing' if name == 'USER_MODEL' else 'set'}" for name in Settings.model_fields
    ]
