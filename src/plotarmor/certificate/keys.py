"""Ed25519 keys. A key id is made from the public key, so an id can never lead to another key."""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from plotarmor.contract import ContractError
from plotarmor.schema.base import FreeText, Record


class SigningKeyError(Exception):
    """A signing key cannot be used. The message says why and what to do."""


class SigningNotInstalled(SigningKeyError):
    """The library for signatures is not here, so nobody can sign or check. It says nothing about a
    certificate."""

    def __init__(self) -> None:
        super().__init__(
            "Signatures need the cryptography package. In your PlotArmor checkout, run: uv pip install -e '.[sign]'"
        )


class Signer(Protocol):
    """A private key, wherever it is kept."""

    @property
    def key_id(self) -> str: ...

    def sign(self, data: bytes) -> bytes:
        """The Ed25519 signature of exactly `data`."""


def key_id_of(public_key: bytes) -> str:
    return "ed25519-" + hashlib.sha256(public_key).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class PublicKey(Record):
    """A key that readers accept. A withdrawn one stays in the list, and nothing that it signed is
    accepted any more: with a leaked key any date can be forged."""

    key_id: str
    public_key: str  # base64 of the 32 bytes
    withdrawn_at_ms: int | None = None
    withdrawn_because: FreeText = ""
    algorithm: Literal["ed25519"] = "ed25519"

    @classmethod
    def of(cls, public_key: bytes) -> PublicKey:
        return cls(key_id_of(public_key), base64.b64encode(public_key).decode())

    def raw(self) -> bytes:
        return decode(self.public_key, 32)

    def validate(self) -> None:
        try:
            raw = self.raw()
        except ValueError as exc:
            raise ContractError("public_key", str(exc)) from None
        if self.key_id != key_id_of(raw):
            raise ContractError("key_id", f"must be {key_id_of(raw)} for this public key")


@dataclass(frozen=True, slots=True)
class KeyList(Record):
    """The keys that a reader trusts. Get it from the issuer, never from the one who shows you the
    certificate."""

    keys: tuple[PublicKey, ...]
    schema_version: Literal["plotarmor.keys/v1"] = "plotarmor.keys/v1"

    def find(self, key_id: str) -> PublicKey | None:
        return next((key for key in self.keys if key.key_id == key_id), None)

    def withdraw(self, key_id: str, at_ms: int, reason: str) -> KeyList:
        """Every certificate of this key stops being valid. It cannot be undone."""
        if self.find(key_id) is None:
            raise ContractError("keys", f"has no key {key_id!r}")
        return KeyList(
            tuple(
                replace(key, withdrawn_at_ms=at_ms, withdrawn_because=reason)
                if key.key_id == key_id and key.withdrawn_at_ms is None
                else key
                for key in self.keys
            )
        )

    def validate(self) -> None:
        ids = [key.key_id for key in self.keys]
        if len(set(ids)) != len(ids):
            raise ContractError("keys", "has a key twice")


def decode(text: str, size: int) -> bytes:
    """Exactly one text is accepted for the same bytes. Plain base64 ignores a few last bits."""
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("must be base64") from None
    if len(raw) != size or base64.b64encode(raw).decode() != text:
        raise ValueError(f"must be base64 of {size} bytes")
    return raw


def ed25519() -> Any:
    """The library is an extra, so that recording and checking runs need nothing."""
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519 as module
    except ImportError:
        raise SigningNotInstalled from None
    return module


class LocalKey:
    """A private key in this process, from a file that only its owner can read."""

    def __init__(self, private_key: Any) -> None:
        self._private = private_key
        self.public = PublicKey.of(private_key.public_key().public_bytes_raw())

    @property
    def key_id(self) -> str:
        return self.public.key_id

    def sign(self, data: bytes) -> bytes:
        return bytes(self._private.sign(data))

    def __repr__(self) -> str:
        return f"LocalKey({self.key_id})"

    @classmethod
    def create(cls, path: str | os.PathLike[str]) -> LocalKey:
        """Make a new key and store it. It never replaces a file: old certificates need the old key."""
        key = ed25519().Ed25519PrivateKey.generate()
        from cryptography.hazmat.primitives import serialization as form

        pem = key.private_bytes(form.Encoding.PEM, form.PrivateFormat.PKCS8, form.NoEncryption())
        file = Path(path).expanduser()
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            # Created with these permissions, so there is no moment in which others can read it.
            handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise SigningKeyError(f"{file} already exists. Use it, or choose another path.") from None
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(pem)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            file.unlink(missing_ok=True)
            raise
        return cls(key)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> LocalKey:
        module = ed25519()
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        file = Path(path).expanduser()
        try:
            with file.open("rb") as source:
                mode = os.fstat(source.fileno()).st_mode
                if os.name == "posix" and stat.S_IMODE(mode) & 0o077:
                    raise SigningKeyError(f"Other users can access {file}. Run: chmod 600 '{file}'")
                key = load_pem_private_key(source.read(), password=None)
        except FileNotFoundError:
            raise SigningKeyError(f"There is no signing key at {file}. Create one first.") from None
        except (ValueError, TypeError):
            raise SigningKeyError(f"{file} is not an Ed25519 private key in PEM form.") from None
        if not isinstance(key, module.Ed25519PrivateKey):
            raise SigningKeyError(f"{file} holds another kind of key. PlotArmor needs Ed25519.")
        return cls(key)
