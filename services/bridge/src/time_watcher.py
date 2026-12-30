import logging
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

_log = logging.getLogger("bridge.time")


@dataclass(frozen=True)
class SyncBaseline:
    sync_wall: datetime
    sync_monotonic_ns: int


class TimeWatcher:
    def __init__(
        self,
        *,
        command: str,
        monotonic_clock: Callable[[], int] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ):
        import time as _time
        self._argv = shlex.split(command)
        self._mono = monotonic_clock or _time.monotonic_ns
        self._wall = wall_clock or (lambda: datetime.now().astimezone())
        self.is_synced: bool = False
        self.is_verified: bool = False
        self.baseline: SyncBaseline | None = None

    def poll(self) -> None:
        now_mono_ns = self._mono()
        synced_now = self._query()
        if synced_now and not self.is_synced:
            self.baseline = SyncBaseline(
                sync_wall=self._wall(),
                sync_monotonic_ns=now_mono_ns,
            )
            _log.info(
                "sync_acquired",
                extra={
                    "event": "sync_acquired",
                    "sync_wall_iso": self.baseline.sync_wall.isoformat(timespec="milliseconds"),
                    "sync_monotonic_ns": self.baseline.sync_monotonic_ns,
                },
            )
        elif not synced_now and self.is_synced:
            _log.warning("sync_lost", extra={"event": "sync_lost"})
            self.baseline = None
        self.is_synced = synced_now

    def _query(self) -> bool:
        try:
            r = subprocess.run(  # noqa: S603
                self._argv,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except FileNotFoundError:
            self.is_verified = False
            # `timedatectl` not installed — trust the host clock (slim containers
            # mount /etc/localtime from the host).
            return True
        except (subprocess.TimeoutExpired, OSError):
            self.is_verified = False
            return False
        if r.returncode != 0 and self._argv[0] == "timedatectl":
            # A container can access the host D-Bus even when timedatectl
            # refuses to run because its own PID 1 is not systemd.
            try:
                host = subprocess.run(
                    ["busctl", "--system", "get-property",
                     "org.freedesktop.timedate1", "/org/freedesktop/timedate1",
                     "org.freedesktop.timedate1", "NTPSynchronized"],
                    capture_output=True, text=True, timeout=5.0, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                self.is_verified = False
                return False
            self.is_verified = host.returncode == 0 and host.stdout.strip() == "b true"
            return self.is_verified
        out = r.stdout.strip().lower()
        # Publish a completed result atomically. The MQTT thread can receive while
        # timedatectl is running; a successful recheck must not create a false gap.
        self.is_verified = r.returncode == 0 and out == "yes"
        if out == "yes":
            return True
        if out == "no":
            return False
        # Unrecognized (e.g. "Failed to connect to bus") — trust host clock.
        return True
