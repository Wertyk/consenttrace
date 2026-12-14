"""Executed by sentry exec -c in the web container. All I/O uses private pipes."""

import json
import os
import sys
from contextlib import redirect_stdout
from io import StringIO

SCOPES = ["org:read", "project:read", "event:read"]
PROJECT = "consenttrace"


def ensure_setup(options, admin_email: str, version: str) -> None:
    # Match SystemOptionsEndpoint.put. Record the version last so an interrupted
    # first run cannot mark a partially configured instance as complete.
    required = {
        "system.admin-email": admin_email,
        "auth.allow-registration": False,
        "beacon.anonymous": True,
        "beacon.record_cpu_ram_usage": False,
        "sentry:version-configured": version,
    }
    for key, value in required.items():
        # isset() also sees cached defaults. Persist explicit choices even for False.
        saved = options.is_set_on_disk(key) or options.get_last_update_channel(key) is not None
        if not saved or options.get(key) != value:
            options.set(key, value, channel=options.UpdateChannel.APPLICATION)

    # Like the wizard's GET, resolve required defaults before the UI checks isset().
    # Skip optional fields (including mail credentials) and leave SMTP unchanged.
    for option in options.filter(flag=options.FLAG_REQUIRED):
        if not option.flags & options.FLAG_ALLOW_EMPTY and not options.isset(option.name):
            options.get(option.name)


def ensure_token(user, digest):
    from django.db import router, transaction
    from sentry.hybridcloud.models.outbox import outbox_context
    from sentry.models.apitoken import ApiToken
    from sentry.types.token import AuthTokenType

    with outbox_context(transaction.atomic(router.db_for_write(ApiToken))):
        tokens = ApiToken.objects.filter(
            user_id=user.id,
            name="consenttrace-cli",
            application__isnull=True,
            token_type=AuthTokenType.USER,
        )
        for token in tokens:
            if (
                digest
                and token.hashed_token == digest
                and not token.is_expired()
                and token.get_scopes() == sorted(SCOPES)
            ):
                return None

        # A lost token cannot be recovered. Replace only this user's managed token.
        for token in tokens:
            token.delete()
        token = ApiToken.objects.create(
            user_id=user.id,
            name="consenttrace-cli",
            token_type=AuthTokenType.USER,
            scope_list=SCOPES,
            expires_at=None,
        )
        return token.plaintext_token


def provision(email, password, digest):
    # The server package is present only inside the pinned web image.
    from sentry import get_version, options  # ty: ignore[missing-module-member]
    from sentry.models.organization import Organization
    from sentry.models.project import Project
    from sentry.models.projectkey import ProjectKey
    from sentry.models.team import Team, TeamStatus
    from sentry.runner.commands.createproject import createproject
    from sentry.runner.commands.createuser import createuser
    from sentry.users.models.user import User
    from sentry.utils.settings import should_show_beacon_consent_prompt
    from sentry.web.client_config import _needs_upgrade

    # sentry exec has already configured Django. Use the release's own creation
    # commands for organization membership, team access and project defaults.
    os.environ["_SENTRY_SKIP_CONFIGURATION"] = "1"
    org = Organization.get_default()
    team = Team.objects.get(organization=org, slug="sentry", status=TeamStatus.ACTIVE)
    if not User.objects.filter(username=email).exists():
        createuser.main(
            args=["--email", email, "--password", password, "--superuser", "--no-input"],
            standalone_mode=False,
        )
    user = User.objects.get(username=email, is_active=True, is_superuser=True)
    if not user.check_password(password):
        raise SystemExit("Existing admin password does not match.")

    ensure_setup(options, user.email, get_version())
    if _needs_upgrade() or should_show_beacon_consent_prompt():
        raise SystemExit("Sentry still requires initial configuration.")

    projects = Project.objects.filter(organization=org, slug=PROJECT)
    if not projects.exists():
        createproject.main(
            args=[
                "--name",
                PROJECT,
                "--platform",
                "python",
                "--organization",
                org.slug,
                "--team",
                team.slug,
            ],
            standalone_mode=False,
        )
    project = projects.get(platform="python")
    if not project.teams.filter(pk=team.pk).exists():
        project.add_team(team)
    key = ProjectKey.get_default(project) or ProjectKey.objects.create(project=project)
    return {
        "setup_complete": True,
        "org": org.slug,
        "project": project.slug,
        "dsn": key.dsn_public,
        "token": ensure_token(user, digest),
    }


if __name__ == "__main__":
    # createuser and createproject would otherwise echo the email and DSN.
    with redirect_stdout(StringIO()):
        result = provision(**json.load(sys.stdin))
    sys.stdout.write("CONSENTTRACE_RESULT=" + json.dumps(result) + "\n")
