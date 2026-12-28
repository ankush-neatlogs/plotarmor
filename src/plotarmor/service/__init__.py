"""The service: the HTTP API over Postgres. It needs the extra `service`. docs/service.md shows how to
start it."""

from plotarmor.service.app import create_app

__all__ = ["create_app"]
