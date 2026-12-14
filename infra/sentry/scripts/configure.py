"""Apply the localhost overlay to an extracted self-hosted release."""

import shutil
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]


def overlay(target: Path, settings: dict[str, str]) -> None:
    source = target if target.exists() else target.with_suffix(f".example{target.suffix}")
    original = source.read_text()
    lines = original.splitlines()
    keep = [line for line in lines if not line.startswith(tuple(settings))]
    keep.extend(f"{prefix} {value}" for prefix, value in settings.items())
    updated = "\n".join(keep) + "\n"
    if source != target or original != updated:
        target.write_text(updated)


def configure(release: Path) -> None:
    sentry = release / "sentry"
    if not (sentry / "sentry.conf.example.py").is_file():
        raise SystemExit("Run configuration inside the extracted Sentry release.")
    shutil.copyfile(INFRA / "env.overrides", release / ".env.custom")
    shutil.copyfile(INFRA / "docker-compose.override.yml", release / "docker-compose.override.yml")
    overlay(
        sentry / "config.yml",
        {"system.url-prefix:": "http://localhost:9000", "symbolicator.enabled:": "false"},
    )
    # The UI also reads this flag. Keep the smaller Compose profile while exposing tracing.
    overlay(
        sentry / "sentry.conf.py",
        {
            "SENTRY_SELF_HOSTED_ERRORS_ONLY =": "False",
            # 26.11.0 already enables performance-view. Conversations needs this second gate.
            'SENTRY_FEATURES["organizations:gen-ai-conversations"] =': "True",
        },
    )


if __name__ == "__main__":
    configure(Path.cwd())
