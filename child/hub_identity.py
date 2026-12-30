"""Verify signed hub clock replies and per-device delivery results."""

import base64
import json
import os
from pathlib import Path


def verify_hub_message(topic: str, payload: bytes) -> bool:
    path = Path(
        os.environ.get("PRESENCE_HUB_PUBLIC_KEY", str(Path.home() / "presence-hub-public.key"))
    )
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        data = json.loads(payload)
        signature = base64.b64decode(data.pop("signature"), validate=True)
        pubkey = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(path.read_text().strip(), validate=True)
        )
        body = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        pubkey.verify(signature, (topic + "\n" + body).encode())
        return True
    except Exception:
        return False
