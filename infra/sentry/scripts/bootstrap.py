"""Bootstrap the local stack without sourcing the project's environment file."""

import hashlib
import json
import mmap
import os
import re
import secrets
import subprocess
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import dotenv_values

from consenttrace.config.settings import Settings

SCRIPT = Path(__file__).resolve().with_name("provision.py")
URL = "http://localhost:9000"
INPUTS = {"SENTRY_ADMIN_EMAIL", "SENTRY_ADMIN_PASSWORD", "SENTRY_AUTH_TOKEN"}
OUTPUTS = {
    "SENTRY_ADMIN_PASSWORD",
    "SENTRY_DSN",
    "SENTRY_URL",
    "SENTRY_AUTH_TOKEN",
    "SENTRY_ORG",
    "SENTRY_PROJECT",
}
KEYS = b"|".join(key.encode() for key in sorted(INPUTS | OUTPUTS))
ASSIGNMENT = re.compile(rb"(?m)^[ \t]*(?:export[ \t]+)?(" + KEYS + rb")[ \t]*=[^\r\n]*")


@contextmanager
def mapped_file(path: Path):
    if path.is_symlink():
        raise ValueError("Refusing to edit a symlink")
    if not path.exists():
        path.touch(mode=0o600, exist_ok=False)
    with path.open("rb") as file:
        if os.fstat(file.fileno()).st_size:
            with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
                yield data
        else:
            yield b""


def admin_settings(path: Path) -> Settings:
    # Parse only three allowlisted assignments. Disable references to other variables.
    with mapped_file(path) as data:
        selected = "\n".join(
            match[0].decode() for match in ASSIGNMENT.finditer(data) if match[1].decode() in INPUTS
        )
    values = dotenv_values(stream=StringIO(selected), interpolate=False)
    return Settings(
        _env_file=None,
        SENTRY_ADMIN_EMAIL=values.get("SENTRY_ADMIN_EMAIL"),
        SENTRY_ADMIN_PASSWORD=values.get("SENTRY_ADMIN_PASSWORD"),
        SENTRY_AUTH_TOKEN=values.get("SENTRY_AUTH_TOKEN"),
    )


def update_env(path: Path, updates: dict[str, str]) -> None:
    if not updates.keys() <= OUTPUTS or not all(
        re.fullmatch(r"[a-zA-Z0-9_./:@-]+", value) for value in updates.values()
    ):
        raise ValueError("Invalid bootstrap settings")
    pending = updates.copy()
    changed = set()
    with mapped_file(path) as data, memoryview(data) as view:
        # Copy untouched byte ranges directly to a private sibling file. Never decode,
        # interpolate or reserialize other settings, even if they contain non-UTF8 bytes.
        with NamedTemporaryFile(dir=path.parent, prefix=".env.", delete_on_close=False) as out:
            offset = 0
            for match in ASSIGNMENT.finditer(data):
                key = match[1].decode()
                if key not in updates:
                    continue
                replacement = f"{key}={updates[key]}".encode()
                if match[0] != replacement:
                    out.write(view[offset : match.start()])
                    out.write(replacement)
                    offset = match.end()
                    changed.add(key)
                pending.pop(key, None)
            if pending or changed:
                out.write(view[offset:])
                if pending and data and data[-1:] != b"\n":
                    out.write(b"\n")
                for key, value in pending.items():
                    out.write(f"{key}={value}\n".encode())
                out.close()
                os.replace(out.name, path)
    for key in updates:
        print(f"{key}: {'updated' if key in changed else 'set'}")


def bootstrap(path: Path) -> None:
    settings = admin_settings(path)
    if settings.SENTRY_ADMIN_PASSWORD:
        password = settings.SENTRY_ADMIN_PASSWORD.get_secret_value()
    else:
        password = secrets.token_urlsafe(32)
        # Keep the generated password recoverable if provisioning is interrupted.
        update_env(path, {"SENTRY_ADMIN_PASSWORD": password})
    token = settings.SENTRY_AUTH_TOKEN.get_secret_value() if settings.SENTRY_AUTH_TOKEN else ""
    payload = {
        "email": settings.SENTRY_ADMIN_EMAIL or "admin@consenttrace.localhost",
        "password": password,
        "digest": hashlib.sha256(token.encode()).hexdigest() if token else None,
    }
    # Only the static program goes in argv. Never echo the web process's output.
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "web", "sentry", "exec", "-c", SCRIPT.read_text()],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
    )
    marker = "CONSENTTRACE_RESULT="
    line = next(line for line in result.stdout.splitlines() if line.startswith(marker))
    response = json.loads(line.removeprefix(marker))
    if response.get("setup_complete") is not True:
        raise ValueError("Sentry setup was not confirmed")
    if not response["dsn"].startswith("http://") or "@localhost:9000/" not in response["dsn"]:
        raise ValueError("Unexpected local endpoint")
    update_env(
        path,
        {
            "SENTRY_DSN": response["dsn"],
            "SENTRY_URL": URL,
            "SENTRY_AUTH_TOKEN": response["token"] or token,
            "SENTRY_ORG": response["org"],
            "SENTRY_PROJECT": response["project"],
        },
    )
    print("Sentry setup: complete")


if __name__ == "__main__":
    try:
        bootstrap(SCRIPT.parents[3] / ".env")
    except Exception:
        raise SystemExit(
            "Bootstrap failed. Check the local web service, admin credentials and file permissions."
        ) from None
