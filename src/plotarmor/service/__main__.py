"""The commands of the service. docs/service.md shows them in use.

    python -m plotarmor.service migrate      # as the owner of the database: PLOTARMOR_ADMIN_DATABASE_URL
    python -m plotarmor.service create-key --organization acme --project support --scopes ingest,read
    python -m plotarmor.service serve        # as plotarmor_service: PLOTARMOR_DATABASE_URL
    python -m plotarmor.service setup --organization acme --project support    # the first two together

A password or a key is never an argument, because other users of the machine can read those. Each
setting can come from a file instead, named in PLOTARMOR_..._FILE, as a container gets its secrets.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
from pathlib import Path

from plotarmor.storage import (
    SCOPES,
    Database,
    StorageError,
    check_migrated,
    count_keys,
    create_key,
    migrate,
    revoke_key,
)
from plotarmor.storage.database import set_service_password

ADMIN_URL, SERVICE_URL, PASSWORD = (
    "PLOTARMOR_ADMIN_DATABASE_URL",
    "PLOTARMOR_DATABASE_URL",
    "PLOTARMOR_SERVICE_PASSWORD",
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m plotarmor.service", description="The PlotArmor service.")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="serve the API")
    serve.add_argument("--host", default="127.0.0.1", help="default: %(default)s")
    serve.add_argument("--port", type=int, default=8080, help="default: %(default)s. 0 takes a free one")
    levels = ("info", "warning", "error")
    serve.add_argument("--log-level", choices=levels, default="info", help="default: %(default)s, a line for each request")

    migrating = commands.add_parser("migrate", help="bring the database to the version of this code")
    migrating.add_argument("--to", type=int, help="go to this version, also back. Going back deletes data")

    key = commands.add_parser("create-key", help="make an API key, and show it once")
    key.add_argument("--organization", required=True)
    key.add_argument("--project", required=True)
    key.add_argument("--scopes", default="ingest,read", help=f"of {','.join(SCOPES)}. default: %(default)s")
    key.add_argument("--label", default="", help="what the key is for. With the scope settle: the name of the person")
    key.add_argument("--if-none", action="store_true", help="do nothing if the project has a key already")

    revoke_key_command = commands.add_parser("revoke-key", help="revoke an API key")
    revoke_key_command.add_argument("--organization", required=True)
    revoke_key_command.add_argument("--project", required=True)
    revoke_key_command.add_argument("--key-id", required=True)
    revoke_key_command.add_argument("--reason", required=True)

    revoke_certificate = commands.add_parser("revoke-certificate", help="revoke a certificate")
    revoke_certificate.add_argument("--organization", required=True)
    revoke_certificate.add_argument("--project", required=True)
    revoke_certificate.add_argument("--certificate-id", required=True)
    revoke_certificate.add_argument("--reason", required=True)

    first = commands.add_parser("setup", help="migrate, and make a key if the project has none")
    first.add_argument("--organization", required=True)
    first.add_argument("--project", required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.command == "serve":
            return _serve(args.host, args.port, args.log_level)
        if args.command == "migrate":
            return _migrate(args.to)
        if args.command == "setup":
            return _migrate(None) or _create_key(args.organization, args.project, "ingest,read", "first", True)
        if args.command == "revoke-key":
            return _revoke_key(args.organization, args.project, args.key_id, args.reason)
        if args.command == "revoke-certificate":
            return _revoke_certificate(args.organization, args.project, args.certificate_id, args.reason)
        return _create_key(args.organization, args.project, args.scopes, args.label, args.if_none)
    except (StorageError, ValueError) as exc:
        print(f"plotarmor: {exc}", file=sys.stderr)
        return 2


def _setting(name: str) -> str | None:
    """A setting from the environment, or from the file that NAME_FILE names, as a container secret."""
    file = os.environ.get(f"{name}_FILE")
    return Path(file).read_text(encoding="utf-8").strip() if file else os.environ.get(name)


def _database(name: str, **settings: float) -> Database:
    url = _setting(name)
    if not url:
        raise ValueError(f"set {name} to the address of the database, such as postgresql://user@host/plotarmor")
    database = Database(url, **settings)  # type: ignore[arg-type]
    try:
        database.wait()
    except BaseException:
        database.close()
        raise
    return database


def _migrate(to: int | None) -> int:
    database = _database(ADMIN_URL, connections=1, statement_seconds=600)
    try:
        for name in migrate(database, to=to):
            print(f"migrated: {name}")
        password = _setting(PASSWORD)
        if password and to is None:
            with database.anyone() as cursor:
                set_service_password(cursor, password)
            print("The role plotarmor_service can log in with the password that was given.")
    finally:
        database.close()
    return 0


def _create_key(organization: str, project: str, scopes: str, label: str, if_none: bool) -> int:
    database = _database(SERVICE_URL, connections=1)
    try:
        if if_none and count_keys(database, organization, project):
            print(f"The project {project} of {organization} has a key already. None was made.")
            return 0
        key, who = create_key(database, organization, project, [s.strip() for s in scopes.split(",")], label)
    finally:
        database.close()
    print(f"A key for the project {who.project_id} of {who.org_id}, with {', '.join(sorted(who.scopes))}.")
    print("It is shown once, here. Keep it like a password:")
    print(key)
    return 0


def _revoke_key(organization: str, project: str, key_id: str, reason: str) -> int:
    database = _database(SERVICE_URL, connections=1)
    try:
        changed = revoke_key(database, organization, project, key_id, reason=reason)
    finally:
        database.close()
    print(f"{'Revoked' if changed else 'Already revoked or not found'} API key {key_id}.")
    return 0


def _revoke_certificate(organization: str, project: str, certificate_id: str, reason: str) -> int:
    from plotarmor.service.certificates import revoke_certificate
    from plotarmor.storage import PostgresRecordStore

    database = _database(SERVICE_URL, connections=1)
    try:
        found = revoke_certificate(
            PostgresRecordStore(database),
            organization,
            project,
            certificate_id,
            actor_key_id="service",
            actor_label="",
            reason=reason,
        )
    finally:
        database.close()
    if found is None:
        raise ValueError(f"there is no certificate {certificate_id!r}")
    return 0


def _serve(host: str, port: int, log_level: str) -> int:
    import uvicorn

    from plotarmor.service import observe
    from plotarmor.service.app import create_app

    observe.log_as_json(log_level)
    database = _database(SERVICE_URL, connections=16)
    telemetry = observe.from_environment()
    try:
        database.check_role()
        check_migrated(database)
        # Bound here, so that the address is known before anything is served, also for port 0.
        listener = socket.create_server((host, port))
        listener.set_inheritable(True)
        print(f"PlotArmor serves http://{host}:{listener.getsockname()[1]}", flush=True)
        # uvicorn answers what is under way, and then raises the signal again. This lets the code below run.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        config = uvicorn.Config(
            create_app(database, telemetry=telemetry),
            log_config=None,  # its warnings go where all others go
            log_level="warning",
            access_log=False,  # observe.py logs the requests, without their addresses
            timeout_keep_alive=75,
            server_header=False,
            timeout_graceful_shutdown=5,  # with the rest below within the 10 seconds that Docker gives
        )
        uvicorn.Server(config).run(sockets=[listener])
    finally:
        database.close()
        telemetry.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
