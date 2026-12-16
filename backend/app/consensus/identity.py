"""Persistent Ed25519 identity used to authenticate consensus votes."""
import base64
import json
import os
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def _canonical_vote(vote: dict) -> bytes:
    payload = {k: v for k, v in vote.items() if k not in {"signature", "public_key"}}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class NodeIdentity:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.private_key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(raw["private_key"]))
        else:
            self.private_key = Ed25519PrivateKey.generate()
            raw_private = self.private_key.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
            encoded = base64.b64encode(raw_private).decode("ascii")
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump({"private_key": encoded}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        self.public_key = self.private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    @property
    def public_key_b64(self) -> str:
        return base64.b64encode(self.public_key).decode("ascii")

    def sign_vote(self, vote: dict) -> dict:
        return self.sign_message(vote)

    def sign_message(self, message: dict) -> dict:
        signed = dict(message)
        signed["public_key"] = self.public_key_b64
        signed["signature"] = base64.b64encode(self.private_key.sign(_canonical_vote(signed))).decode("ascii")
        return signed

    @staticmethod
    def verify_vote(vote: dict, expected_public_key: str | None = None) -> bool:
        try:
            supplied = vote.get("public_key")
            if not isinstance(supplied, str) or (expected_public_key and supplied != expected_public_key):
                return False
            public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(supplied, validate=True))
            signature = base64.b64decode(vote["signature"], validate=True)
            public_key.verify(signature, _canonical_vote(vote))
            return True
        except (KeyError, TypeError, ValueError):
            return False
        except Exception:
            return False
