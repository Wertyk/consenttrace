import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from consenttrace.adapters.sentry.decision import gate_attributes
from consenttrace.application.ports import GateRecord
from consenttrace.domain.gate import (
    GateFacts,
    GateState,
    ProposedCall,
    decide,
    digest,
    on_customer_reply,
    render_request,
)
from infra.sentry.scripts.bootstrap import bootstrap, update_env
from infra.sentry.scripts.configure import configure
from infra.sentry.scripts.provision import ensure_setup


def test_setup_records_explicit_choices_once():
    stored = {}
    options = Mock()
    options.FLAG_REQUIRED = 1
    options.FLAG_ALLOW_EMPTY = 2
    options.filter.return_value = [
        SimpleNamespace(name="mail.port", flags=1),
        SimpleNamespace(name="mail.password", flags=3),
    ]
    options.is_set_on_disk.return_value = False
    options.get_last_update_channel.side_effect = lambda key: (
        "application" if key in stored else None
    )
    options.isset.side_effect = lambda key: key in stored or key == "beacon.record_cpu_ram_usage"
    options.get.side_effect = lambda key: stored.get(key, False)

    def save(key, value, *, channel):
        assert channel is options.UpdateChannel.APPLICATION
        stored[key] = value

    options.set.side_effect = save
    ensure_setup(options, "admin@example.test", "26.11.0")
    options.get.assert_called_once_with("mail.port")
    assert stored == {
        "system.admin-email": "admin@example.test",
        "auth.allow-registration": False,
        "beacon.anonymous": True,
        "beacon.record_cpu_ram_usage": False,
        "sentry:version-configured": "26.11.0",
    }
    assert list(stored)[-1] == "sentry:version-configured"
    options.set.reset_mock()
    ensure_setup(options, "admin@example.test", "26.11.0")
    options.set.assert_not_called()

    stored["auth.allow-registration"] = True
    ensure_setup(options, "admin@example.test", "26.11.0")
    options.set.assert_called_once_with(
        "auth.allow-registration", False, channel=options.UpdateChannel.APPLICATION
    )


def test_local_overlay_survives_reinstallation(tmp_path: Path):
    sentry = tmp_path / "sentry"
    sentry.mkdir()
    (sentry / "sentry.conf.example.py").write_text("SENTRY_SELF_HOSTED_ERRORS_ONLY = True\n")
    (sentry / "config.example.yml").write_text("symbolicator.enabled: true\n")
    configure(tmp_path)
    config = sentry / "config.yml"
    with config.open("a") as out:
        out.write("system.secret-key: synthetic\n")
    configure(tmp_path)
    snapshot = config.read_bytes()
    configure(tmp_path)
    assert config.read_bytes() == snapshot
    assert snapshot.count(b"system.url-prefix: http://localhost:9000") == 1
    assert snapshot.count(b"symbolicator.enabled: false") == 1
    assert b"system.secret-key: synthetic" in snapshot
    python_config = (sentry / "sentry.conf.py").read_text()
    assert python_config.count("SENTRY_SELF_HOSTED_ERRORS_ONLY = False") == 1
    assert python_config.count('SENTRY_FEATURES["organizations:gen-ai-conversations"] = True') == 1
    assert python_config.count("organizations:gen-ai-conversations") == 1
    assert (tmp_path / "docker-compose.override.yml").is_file()
    assert "COMPOSE_PROFILES=errors-only" in (tmp_path / ".env.custom").read_text()


def web_result(token: str | None, *, complete: bool = True) -> subprocess.CompletedProcess[str]:
    payload = {
        "setup_complete": complete,
        "org": "example",
        "project": "consenttrace",
        "token": token,
        "dsn": "http://synthetic@localhost:9000/123",
    }
    return subprocess.CompletedProcess(
        args=[], returncode=0, stdout="web log\nCONSENTTRACE_RESULT=" + json.dumps(payload)
    )


def test_bootstrap_twice_without_docker(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "fixture.env"
    opaque = b"# untouched\r\nOLLAMA_API_KEY='opaque-\xff'\r\n"
    path.write_bytes(opaque + b'SENTRY_ADMIN_PASSWORD=""\r\nexport SENTRY_ORG = old')
    with patch(
        "subprocess.run", side_effect=[web_result("synthetic-token"), web_result(None)]
    ) as run:
        bootstrap(path)
        first = path.read_bytes()
        bootstrap(path)
        assert path.read_bytes() == first
        create, reuse = run.call_args_list
        initial = json.loads(create.kwargs["input"])
        repeated = json.loads(reuse.kwargs["input"])
        assert initial["email"] == "admin@consenttrace.localhost"
        assert initial["password"] and initial["password"] == repeated["password"]
        assert initial["digest"] is None
        assert repeated["digest"] == hashlib.sha256(b"synthetic-token").hexdigest()
        assert initial["password"] not in str(create.args)
        assert "synthetic-token" not in str(reuse)
        assert create.kwargs["capture_output"]
    assert first.startswith(opaque)
    assert first.count(b"SENTRY_ADMIN_PASSWORD=") == 1
    assert b"SENTRY_ORG=example\n" in first
    assert b"SENTRY_AUTH_TOKEN=synthetic-token\n" in first
    assert b"SENTRY_DSN=http://synthetic@localhost:9000/123\n" in first
    assert b"SENTRY_URL=http://localhost:9000\n" in first
    assert b"SENTRY_PROJECT=consenttrace\n" in first
    assert path.stat().st_mode & 0o777 == 0o600
    captured = capsys.readouterr()
    assert not captured.err
    assert captured.out.splitlines().count("Sentry setup: complete") == 2
    for line in captured.out.splitlines():
        if line == "Sentry setup: complete":
            continue
        assert line.startswith("SENTRY_")
        assert line.split(": ")[1] in {"set", "updated"}


def test_bootstrap_requires_setup_confirmation(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "fixture.env"
    original = b"SENTRY_ADMIN_PASSWORD=synthetic\n"
    path.write_bytes(original)
    with (
        patch("subprocess.run", return_value=web_result("synthetic-token", complete=False)),
        pytest.raises(ValueError, match="setup was not confirmed"),
    ):
        bootstrap(path)
    assert path.read_bytes() == original
    assert not capsys.readouterr().out


def test_bootstrap_uses_existing_credentials(tmp_path: Path):
    path = tmp_path / "fixture.env"
    original = b"SENTRY_ADMIN_EMAIL=admin@example.test\nSENTRY_ADMIN_PASSWORD='pa$$ # word'\n"
    path.write_bytes(original)
    with patch("subprocess.run", return_value=web_result("synthetic-token")) as run:
        bootstrap(path)
        payload = json.loads(run.call_args.kwargs["input"])
        assert payload["email"] == "admin@example.test"
        assert payload["password"] == "pa$$ # word"
    assert path.read_bytes().startswith(original)


def test_refuse_unrelated_keys_and_newlines(tmp_path: Path):
    path = tmp_path / "fixture.env"
    for updates in ({"OLLAMA_API_KEY": "other"}, {"SENTRY_ORG": "org\nKEY=other"}):
        with pytest.raises(ValueError):
            update_env(path, updates)
    assert not path.exists()


def test_start_reloads_only_running_config_readers_on_change(tmp_path: Path):
    # Exercise the start script with a standalone fake stack and shell functions.
    # No Docker executable or installation is involved.
    scripts = Path(__file__).resolve().parents[2] / "infra/sentry/scripts"
    start = tmp_path / "sentry-start.sh"
    start.write_bytes((scripts / "sentry-start.sh").read_bytes())
    (tmp_path / "common.sh").write_text(
        """
python=$1
configure=$2
release=$PWD
volumes=(fake)
use_local_stack() { :; }
check_volume_owner() { :; }
apply_local_config() { "$python" "$configure"; }
start_local_stack() { echo started; }
docker() {
    case "$*" in
        "compose ps --status running --services")
            printf '%s\\n' web taskworker taskscheduler process-spans process-segments redis postgres ;;
        "compose restart --no-deps "*) echo "$*" ;;
        *) exit 99 ;;
    esac
}
"""
    )
    (tmp_path / "relay").mkdir()
    (tmp_path / "relay/credentials.json").write_text("{}")
    sentry = tmp_path / "sentry"
    sentry.mkdir()
    (sentry / "config.yml").write_text("symbolicator.enabled: false\n")
    (sentry / "sentry.conf.example.py").write_text("SENTRY_SELF_HOSTED_ERRORS_ONLY = True\n")
    (sentry / "sentry.conf.py").write_text("SENTRY_SELF_HOSTED_ERRORS_ONLY = False\n")

    def start_fixture():
        return subprocess.run(
            ["bash", str(start), sys.executable, str(scripts / "configure.py")],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()

    expected = [
        "compose restart --no-deps web taskworker taskscheduler process-spans process-segments",
        "started",
    ]
    assert start_fixture() == expected
    assert start_fixture() == ["started"]
    with (sentry / "sentry.conf.py").open("a") as out:
        out.write("CUSTOM_SETTING = True\n")
    assert start_fixture() == expected
    assert start_fixture() == ["started"]


def test_clickhouse_memory_ratio_in_overlay():
    import yaml

    override = Path(__file__).parents[2] / "infra/sentry/docker-compose.override.yml"
    services = yaml.safe_load(override.read_text())["services"]
    assert services["clickhouse"]["environment"]["MAX_MEMORY_USAGE_RATIO"] == "0.9"


def _gate_payload(calls: list[ProposedCall], reply: str | None = None):
    state = GateState()
    decision = decide(state, calls)
    if reply is not None:
        on_customer_reply(state, reply)
        decision = decide(state, calls)
    record = GateRecord(tuple(calls), tuple(map(digest, calls)), 1, decision)
    attrs = gate_attributes(record)
    [evaluation] = json.loads(str(attrs["gen_ai.input.messages"]))
    [answer] = json.loads(str(attrs["gen_ai.output.messages"]))
    assert evaluation["type"] == answer["type"] == "evaluation"
    assert list(evaluation["questions"]) == list(answer["answers"]) == ["gate"]
    return attrs, evaluation["state"], answer["answers"]["gate"]["choice"]


def test_gate_panel_shows_all_blocked_writes_and_exact_question():
    calls = [
        ProposedCall(
            "never-send-this-id",
            "cancel_pending_order",
            {"reason": " no longer needed ", "order_id": " #W42 ", "ignored": None},
        ),
        ProposedCall("b", "modify_user_address", {"user_id": "u", "address1": " 14 Rue d’Été "}),
    ]
    attrs, state, line = _gate_payload(calls)
    assert state == (
        "Blocked before execution:\n"
        '- cancel_pending_order {"order_id":"#W42","reason":"no longer needed"}\n'
        '- modify_user_address {"address1":"14 Rue d’Été","user_id":"u"}\n'
        "Asked the customer:\n" + render_request(calls, GateFacts())
    )
    assert line == "ask — 2 writes — 1. Cancel order #W42 (no longer needed)."
    assert attrs["consent.gate.digest"] == attrs["gate.digests"] == ", ".join(map(digest, calls))
    assert "never-send-this-id" not in str(attrs)
    assert not any(key.startswith(("gen_ai.usage", "gen_ai.cost")) for key in attrs)


def test_gate_panel_shows_the_quote_and_canonical_execution():
    call = ProposedCall(
        "id", "modify_pending_order_payment", {"payment_method_id": "p", "order_id": "#W42"}
    )
    attrs, state, line = _gate_payload([call], "Yes, go ahead.")
    assert state == (
        'Approved by the customer: "Yes, go ahead."\nExecuting:\n'
        '- modify_pending_order_payment {"order_id":"#W42","payment_method_id":"p"}'
    )
    assert line == 'execute — 1 write — approved by "Yes, go ahead."'
    assert attrs["consent.gate.digest"] == attrs["gate.digests"] == digest(call)


@pytest.mark.parametrize("reply", [None, "Yes."])
def test_gate_state_is_capped_before_json_encoding(reply):
    call = ProposedCall("id", "modify_user_address", {"address1": "é" * 5000})
    _, state, line = _gate_payload([call], reply)
    assert len(state) == 4000 and state.endswith("…")
    assert len(line) <= 4000


def test_gate_state_and_preview_exclude_credentials():
    call = ProposedCall(
        "id",
        "future_write",
        {
            "nested": {"api_key": "private-value"},
            "headers": {"Authorization": "Bearer not-for-output"},
        },
    )
    for reply in (None, "Yes, Authorization: Bearer sensitive-quote"):
        attrs, _, preview = _gate_payload([call], reply)
        assert preview.startswith("execute" if reply else "ask")
        for value in ("private-value", "not-for-output", "sensitive-quote"):
            assert value not in str(attrs)
