import base64
import importlib.util
import io
from pathlib import Path
import pwd
import os
import tarfile

import pytest

from scripts.tests.shellhelp import REPO_ROOT, run_bash

SPEC = importlib.util.spec_from_file_location('child_safe_update', REPO_ROOT / 'scripts/child-safe-update.py')
update = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(update)


@pytest.fixture
def child(tmp_path, monkeypatch):
    home = tmp_path / 'child'
    home.mkdir()
    data = {
        'id_names_config.json': b'{"id":"existing"}',
        'send_target_config.json': b'{"host":"existing"}',
        'send_target_state.json': b'{"history":1}',
        'ack.db': b'ledger', 'ack.db-wal': b'wal',
        'logs/a.csv': b'history', 'send_logs/new.csv': b'pending',
        'nacked/old.csv': b'failed', 'images/a.jpg': b'image', 'raw_images/a.jpg': b'raw',
        'custom/queue/a.csv': b'custom pending', 'custom/send_target_state.json': b'custom state',
    }
    for name, content in data.items():
        p = home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    (home / 'Picamera.py').write_bytes(b'old code')
    (home / update.KEY).write_bytes(b'old key')
    states = {u: 'active' for u in update.UNITS}
    calls = []
    def prop(unit, name):
        return {'LoadState': 'loaded', 'User': pwd.getpwuid(os.geteuid()).pw_name,
                'EnvironmentFiles': '', 'Environment': 'WATCH_DIR=custom/queue' if unit == update.UNITS[2] else '',
                'WorkingDirectory': str(home), 'ActiveState': states[unit],
                'ExecStart': f'{{ argv[]=/usr/bin/python3 {home / update.UNIT_CODE[unit]} ; }}'}[name]
    def systemctl(action, *units):
        calls.append(action)
        for unit in units:
            states[unit] = 'inactive' if action == 'stop' else 'active'
    monkeypatch.setattr(update, 'property_of', prop)
    monkeypatch.setattr(update, 'systemctl', systemctl)
    monkeypatch.setattr(update, 'healthcheck', lambda previous: None)
    payload = {'Picamera.py': (b'print("new")', 0o644), 'clock_sync.py': (b'pass', 0o644),
               update.KEY: (base64.b64encode(b'x'*32), 0o644)}
    return home, data, payload, calls, states


def assert_data(home, data):
    for name, content in data.items():
        assert (home / name).read_bytes() == content, name


def test_success_preserves_data_and_existing_settings(child):
    home, data, payload, calls, states = child
    update.update(home, payload)
    assert_data(home, data)
    backup = next((home / update.BACKUP_DIR).glob('safe-*'))
    assert_data(backup / 'data', data)
    assert (backup / 'code/Picamera.py').read_bytes() == b'old code'
    assert (backup / 'SUCCESS').is_file()
    assert (home / 'Picamera.py').read_bytes() == b'print("new")'
    assert calls == ['stop', 'start']
    assert set(states.values()) == {'active'}


def test_bad_health_restores_code_and_keeps_new_records(child, monkeypatch):
    home, data, payload, calls, states = child
    def unhealthy(previous):
        (home / 'send_logs/new_during_update.csv').write_bytes(b'new record')
        raise RuntimeError('bad startup')
    monkeypatch.setattr(update, 'healthcheck', unhealthy)
    with pytest.raises(RuntimeError, match='bad startup'):
        update.update(home, payload)
    assert_data(home, data)
    assert (home / 'send_logs/new_during_update.csv').read_bytes() == b'new record'
    assert (home / 'Picamera.py').read_bytes() == b'old code'
    assert (home / update.KEY).read_bytes() == b'old key'
    assert not (home / 'clock_sync.py').exists()
    assert calls == ['stop', 'start', 'stop', 'start', 'start', 'start']
    assert set(states.values()) == {'active'}


def test_failed_snapshot_leaves_old_code_and_services(child, monkeypatch):
    home, data, payload, calls, states = child
    def failure(*args):
        raise OSError('disk full')
    monkeypatch.setattr(update, 'snapshot', failure)
    with pytest.raises(OSError, match='disk full'):
        update.update(home, payload)
    assert_data(home, data)
    assert (home / 'Picamera.py').read_bytes() == b'old code'
    assert calls == ['stop', 'start', 'start', 'start']
    assert set(states.values()) == {'active'}


def test_failed_install_restores_old_code(child, monkeypatch):
    home, data, payload, calls, states = child
    real_install = update.install_file
    def fail_once(path, content, mode):
        if path.name == 'clock_sync.py':
            raise OSError('transfer write failed')
        real_install(path, content, mode)
    monkeypatch.setattr(update, 'install_file', fail_once)
    with pytest.raises(OSError, match='transfer write failed'):
        update.update(home, payload)
    assert_data(home, data)
    assert (home / 'Picamera.py').read_bytes() == b'old code'
    assert (home / update.KEY).read_bytes() == b'old key'
    assert calls == ['stop', 'stop', 'start', 'start', 'start']


def test_payload_rejects_configuration():
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as archive:
        for name in ('Picamera.py', 'send_target_config.json'):
            info = tarfile.TarInfo(name)
            info.size = 4
            archive.addfile(info, io.BytesIO(b'pass'))
    data.seek(0)
    with pytest.raises(ValueError, match='一覧'):
        update.read_payload(data, {'Picamera.py', update.KEY})


def test_desktop_confirmation_and_inventory(tmp_path, fake_bin):
    inventory = tmp_path / 'children.conf'
    inventory.write_text('first\nsecond\nfirst\n')
    home = tmp_path / 'home'
    home.mkdir()
    repo = tmp_path / 'repo'
    (repo / 'scripts/lib').mkdir(parents=True)
    (repo / 'scripts/lib/wifi-role.sh').touch()
    (repo / 'scripts/lib/deploy-common.sh').symlink_to(REPO_ROOT / 'scripts/lib/deploy-common.sh')
    (repo / 'scripts/deploy-fleet.sh').write_text('#!/bin/bash\ncat "$FLEET_INVENTORY" >> "$FAKE_LOG"\nprintf "%s\\n" "$FLEET_CHILD_SCRIPT" "$@" >> "$FAKE_LOG"\n')
    env = dict(os.environ, HOME=str(home), PRESENCE_REPO_DIR=str(repo), FLEET_INVENTORY=str(inventory))
    script = 'bash desktop/presence-tools/update-children.sh'
    cancelled = run_bash(script, env=env, stdin='n\n')
    assert '中止' in cancelled.stdout
    assert not fake_bin.log.read_text()
    passed = run_bash(script, env=env, stdin='y\n')
    assert '2台' in passed.stdout
    assert fake_bin.log.read_text().splitlines() == ['first', 'second', str(repo / 'scripts/deploy-child-preserving.sh'), 'app']


def test_low_disk_stops_before_stopping_or_copying(child, monkeypatch):
    home, data, payload, calls, _ = child
    monkeypatch.setattr(update.shutil, 'disk_usage', lambda path: type('Disk', (), {'free': 1024**3})())
    with pytest.raises(RuntimeError, match='2GiB'):
        update.update(home, payload)
    assert not calls
    assert_data(home, data)
    assert not (home / update.BACKUP_DIR).exists()


def test_failed_log_does_not_prevent_rollback(child, monkeypatch):
    home, data, payload, calls, states = child
    def broken_print(*args, **kwargs):
        raise BrokenPipeError('SSH disconnected')
    def unhealthy(previous):
        raise RuntimeError('disconnect')
    monkeypatch.setattr(update, 'print', broken_print, raising=False)
    monkeypatch.setattr(update, 'healthcheck', unhealthy)
    with pytest.raises(RuntimeError, match='disconnect'):
        update.update(home, payload)
    assert_data(home, data)
    assert (home / 'Picamera.py').read_bytes() == b'old code'
    assert set(states.values()) == {'active'}


def test_post_snapshot_low_disk_restores_code_but_keeps_services_stopped(child, monkeypatch):
    home, data, payload, calls, states = child
    available = iter([10 * 1024**3, 10 * 1024**3, 512 * 1024**2, 512 * 1024**2])
    monkeypatch.setattr(update.shutil, 'disk_usage', lambda path: type('Disk', (), {'free': next(available)})())
    with pytest.raises(RuntimeError, match='2GiB'):
        update.update(home, payload)
    assert_data(home, data)
    assert (home / 'Picamera.py').read_bytes() == b'old code'
    assert not (home / 'clock_sync.py').exists()
    assert calls == ['stop', 'stop']
    assert set(states.values()) == {'inactive'}
    backup = next((home / update.BACKUP_DIR).glob('safe-*'))
    assert (backup / 'RECOVERY_REQUIRED').is_file()
    assert not (backup / 'ROLLED_BACK').exists()
    assert_data(backup / 'data', data)


def test_send_contains_only_app_and_key_and_checks_host(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'Picamera.py').write_text('pass')
    (source / 'send_target_config.json').write_text('sensitive setting')
    key = tmp_path / update.KEY
    key.write_bytes(base64.b64encode(b'x'*32))
    captured = {}
    def run(args, *, input, check):
        captured['args'] = args
        captured['payload'] = input
    monkeypatch.setattr(update.subprocess, 'run', run)
    update.send('mock-child', source, key, ['Picamera.py'])
    assert 'StrictHostKeyChecking=yes' in captured['args']
    result = update.read_payload(io.BytesIO(captured['payload']), {'Picamera.py', update.KEY})
    assert set(result) == {'Picamera.py', update.KEY}
    assert result['Picamera.py'][0] == b'pass'


def test_different_entrypoint_is_rejected_before_stopping(child, monkeypatch):
    home, data, payload, calls, _ = child
    original = update.property_of
    def property_of(unit, name):
        if name == 'ExecStart':
            return f'{{ argv[]=/usr/bin/python3 /home/pi/wrapper.py {home / update.UNIT_CODE[unit]} ; }}'
        return original(unit, name)
    monkeypatch.setattr(update, 'property_of', property_of)
    with pytest.raises(RuntimeError, match='起動ファイル'):
        update.update(home, payload)
    assert not calls
    assert_data(home, data)
