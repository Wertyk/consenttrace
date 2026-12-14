"""Check the published setup instructions without running any CLI callbacks."""

import shlex
from pathlib import Path

from typer.core import TyperGroup
from typer.main import get_command

from consenttrace.config.settings import Settings
from consenttrace.main.cli import app

ROOT = Path(__file__).resolve().parents[2]


def test_readme_commands_parse(tmp_path, monkeypatch):
    group = get_command(app)
    assert isinstance(group, TyperGroup)
    monkeypatch.chdir(tmp_path)
    # Typer validates directory arguments. Expand the shell globs against empty stand-ins.
    for release in ("v1", "v1-stress", "v2", "v2-stress"):
        (tmp_path / "runs" / release / "example").mkdir(parents=True)

    seen = set()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for block in readme.split("```")[1::2]:
        for line in block.replace("\\\n", " ").splitlines():
            if not line.lstrip().startswith("consenttrace "):
                continue
            _, name, *args = shlex.split(line, comments=True)
            expanded = []
            for arg in args:
                if arg.startswith("runs/"):
                    matches = list(tmp_path.glob(arg))
                    assert matches, line
                    expanded.extend(map(str, matches))
                else:
                    expanded.append(arg)
            with group.commands[name].make_context(name, expanded) as ctx:
                # The CLI accepts bare extra arguments only after --task-ids.
                assert not ctx.params.get("more_ids") or ctx.params.get("task_ids"), line
            seen.add(name)
    assert {"run", "audit", "summarize"} <= seen


def test_env_example_matches_settings():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assignments = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    assert sorted(assignments) == sorted(f"{name}=" for name in Settings.model_fields)
