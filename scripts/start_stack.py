#!/usr/bin/env python3
"""Bounded oneshot start: resolved bind IP -> Docker -> Compose.

Never activates an AP or edits its settings. No pull or build is allowed here.
No real commands are run when imported; tests supply run/clock/sleep fakes.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path


def required_bind_ips(compose: dict) -> set[str]:
    ports = compose['services']['mosquitto'].get('ports', [])
    addresses = set()
    for port in ports:
        if int(port['target']) != 1883:
            continue
        host = port.get('host_ip')
        if not host:
            continue
        address = ipaddress.ip_address(host)
        if not address.is_unspecified:
            addresses.add(str(address))
    return addresses


def start_stack(
    root: Path, *, timeout: float = 240.0, interval: float = 5.0,
    allow_local_only: bool = False,
    run: Callable = subprocess.run, clock: Callable = time.monotonic,
    sleep: Callable = time.sleep,
) -> tuple[bool, str]:
    if timeout <= 0 or interval <= 0:
        raise ValueError('timeout and interval must be positive')
    deadline = clock() + timeout
    reason = 'startup deadline expired'

    def command(args):
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError('startup deadline expired')
        return run(args, cwd=root, capture_output=True, text=True, check=False,
                   timeout=min(15.0, remaining))

    while clock() < deadline:
        try:
            config = command(['docker', 'compose', 'config', '--format', 'json'])
            if config.returncode:
                reason = 'Compose configuration is not ready'
            else:
                composition = json.loads(config.stdout)
                required = required_bind_ips(composition)
                published = composition['services']['mosquitto'].get('ports', [])
                portable = (root / '.portable-role').is_file()
                ready = not (portable and published and not required)
                addresses_known = True
                if required:
                    addresses = command(['ip', '-j', 'address', 'show'])
                    if addresses.returncode:
                        ready = False
                        addresses_known = False
                    else:
                        interfaces = json.loads(addresses.stdout)
                        if portable:
                            ownership = root / '.kit/ap-nm-uuid'
                            allowed = set()
                            if ownership.is_file():
                                active = command(['nmcli','-t','-f','UUID,TYPE,DEVICE','connection','show','--active'])
                                if not active.returncode:
                                    owner = ownership.read_text().strip()
                                    allowed = {line.split(':')[2] for line in active.stdout.splitlines()
                                               if len(line.split(':')) == 3 and line.split(':')[0] == owner
                                               and line.split(':')[1] in ('wifi','802-11-wireless')}
                            interfaces = [item for item in interfaces if item.get('ifname') in allowed]
                        present = {str(ipaddress.ip_address(item['local']))
                                   for interface in interfaces for item in interface.get('addr_info', [])}
                        ready = required <= present
                compose_command = ['docker', 'compose']
                local_only = False
                if not ready and addresses_known and allow_local_only:
                    # Safe readiness mode: omit the AP override only when base composition
                    # has no published Mosquitto ports. Recovery will promote on AP availability.
                    base = command(['docker', 'compose', '-f', 'docker-compose.yml',
                                    'config', '--format', 'json'])
                    if (not base.returncode and not json.loads(base.stdout)
                            ['services']['mosquitto'].get('ports', [])):
                        ready = True
                        local_only = True
                        compose_command.extend(['-f','docker-compose.yml'])
                if not ready:
                    reason = 'MQTT bind address is not present; AP settings were left unchanged'
                elif command(['docker', 'info', '--format', '{{.ServerVersion}}']).returncode:
                    reason = 'Docker daemon is not ready'
                elif command([
                    *compose_command, 'up', '-d', '--no-build', '--pull', 'never',
                ]).returncode:
                    reason = 'Compose start failed; retrying within the startup deadline'
                else:
                    reason = ('stack started (internal MQTT only; waiting for child AP)'
                              if local_only else 'stack started')
                    return True, reason
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            reason = f'startup prerequisite failed ({type(exc).__name__})'
        remaining = deadline - clock()
        if remaining > 0:
            sleep(min(interval, remaining))
    return False, reason


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout', type=float, default=240.0)
    parser.add_argument('--allow-local-only', action='store_true')
    args = parser.parse_args()
    ok, reason = start_stack(Path.cwd(), timeout=args.timeout,
                             allow_local_only=args.allow_local_only)
    print(reason, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
