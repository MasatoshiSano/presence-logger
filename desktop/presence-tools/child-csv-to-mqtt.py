#!/usr/bin/env python3
"""Desktop entry for the canonical ACK/NACK-aware child sender."""
from __future__ import annotations

import os
import pwd
import runpy
import sys
from pathlib import Path


def child_entry() -> Path:
    explicit = os.environ.get("PRESENCE_REPO_DIR")
    user = os.environ.get("SUDO_USER")
    home = Path(pwd.getpwnam(user).pw_dir) if user else Path.home()
    candidates = [Path(explicit)] if explicit else [
        Path(__file__).resolve().parents[2], home / "projects/presence-logger",
    ]
    for root in candidates:
        entry = root / "child/child-csv-to-mqtt.py"
        if entry.is_file() and (entry.parent / "ack_delivery.py").is_file():
            return entry
    raise FileNotFoundError(
        "ACK 対応の child が見つかりません。PRESENCE_REPO_DIR を指定してください"
    )


def main() -> None:
    entry = child_entry()
    sys.path.insert(0, str(entry.parent))
    runpy.run_path(str(entry), run_name="__main__")


if __name__ == "__main__":
    main()
