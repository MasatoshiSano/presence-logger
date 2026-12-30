"""MQTT clock challenge/confirmation issued by the time-synchronized hub."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

JST = timezone(timedelta(hours=9))
DEVICE = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
NONCE = re.compile(r"[0-9a-f]{32}\Z")
MAX_OFFSET_SECONDS = 3.0
CHALLENGE_SECONDS = 30


class ClockAuthority:
    def __init__(self, key_path: Path, *, clock=time.time, synchronized=lambda: True):
        self.clock = clock
        self.synchronized = synchronized
        key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
                f.flush()
                os.fsync(f.fileno())
        self.key = key_path.read_bytes()
        if len(self.key) != 32:
            raise ValueError("invalid clock authority key")
        signing_seed = hmac.new(self.key,b"presence-hub-signature-v1",hashlib.sha256).digest()
        self.signing_key = Ed25519PrivateKey.from_private_bytes(signing_seed)
        public = self.signing_key.public_key().public_bytes(serialization.Encoding.Raw,
                                                          serialization.PublicFormat.Raw)
        public_path = key_path.parent / "presence-hub-public.key"
        content = base64.b64encode(public).decode() + "\n"
        if not public_path.exists() or public_path.read_text() != content:
            temporary = public_path.with_name(public_path.name + "." + secrets.token_hex(8))
            with temporary.open("x") as out:
                out.write(content)
            os.chmod(temporary, 0o644)
            os.replace(temporary, public_path)

    def sign_message(self, topic: str, data: dict) -> dict:
        body = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        signature = self.signing_key.sign((topic + "\n" + body).encode())
        return dict(data, signature=base64.b64encode(signature).decode())


    def _sign(self, data):
        body = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
        mac = hmac.new(self.key, body.encode(), hashlib.sha256).hexdigest()
        return body + "." + mac

    def _decode(self, token):
        if not isinstance(token, str) or len(token) > 1024:
            raise ValueError("invalid clock token")
        body, mac = token.split(".", 1)
        expected = hmac.new(self.key, body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, mac):
            raise ValueError("invalid clock token signature")
        data = json.loads(base64.urlsafe_b64decode(body))
        if not isinstance(data, dict):
            raise ValueError("invalid clock token data")
        return data

    def handle(self, topic, raw):
        """Return a per-device reply, or None if the clock/request is invalid."""
        try:
            d = json.loads(raw)
            device, nonce = d["device_id"], d["nonce"]
            if not isinstance(device, str) or not DEVICE.fullmatch(device):
                return None
            if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
                return None
            if not self.synchronized():
                return None
            now = self.clock()
            if topic == "presence/time/request":
                challenge = self._sign(
                    {"kind": "challenge", "device_id": device, "nonce": nonce, "issued": now}
                )
                return (
                    f"presence/time/response/{device}",
                    {"nonce": nonce, "server_time": now, "challenge": challenge},
                )
            if topic == "presence/time/confirm":
                challenge = self._decode(d["challenge"])
                if (
                    challenge["kind"] != "challenge"
                    or challenge["device_id"] != device
                    or challenge["nonce"] != nonce
                    or not 0 <= now - challenge["issued"] <= CHALLENGE_SECONDS
                    or not abs(now - float(d["child_time"])) <= MAX_OFFSET_SECONDS
                ):
                    return None
                token = self._sign({"kind": "verified", "device_id": device, "issued": int(now)})
                return (
                    f"presence/time/verified/{device}",
                    {"nonce": nonce, "clock_token": token, "server_time": now},
                )
        except (AttributeError, KeyError, TypeError, ValueError, UnicodeError, OverflowError):
            return None
        return None

    def accepts(self, raw, *, device_id, mk_date):
        try:
            data = json.loads(raw)
            proof = self._decode(data["clock_token"])
            captured = datetime.strptime(mk_date, "%Y%m%d%H%M%S").replace(tzinfo=JST).timestamp()
            return (
                proof["kind"] == "verified"
                and proof["device_id"] == device_id
                and proof["issued"] <= captured <= self.clock() + MAX_OFFSET_SECONDS
            )
        except (AttributeError, KeyError, TypeError, ValueError, UnicodeError, OverflowError):
            return False
