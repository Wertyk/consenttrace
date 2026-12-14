"""Offline smoke test of the installed Git distribution and retail registry."""

import json
import socket
from importlib.metadata import distribution, version
from pathlib import Path

import pytest


def test_retail_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # tau2 calls load_dotenv() at import time. Its wheel omits the repository data.
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("TAU2_DATA_DIR", str(Path(__file__).parents[1] / "fixtures"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    def offline(*_args):
        pytest.fail("The retail smoke test attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", offline)

    source = distribution("tau2").read_text("direct_url.json")
    assert source
    origin = json.loads(source)
    assert origin["url"] == "https://github.com/sierra-research/tau2-bench"
    assert origin["vcs_info"]["commit_id"].startswith("d922290")

    import sentry_sdk
    import tau2
    from tau2.registry import registry

    assert tau2.registry is registry
    assert version("sentry-sdk") == sentry_sdk.VERSION == "3.1.0"
    assert "retail" in registry.get_domains()
    environment = registry.get_env_constructor("retail")()
    products = json.loads(environment.use_tool("list_all_product_types"))
    assert products == {"Notebook": "100"}
