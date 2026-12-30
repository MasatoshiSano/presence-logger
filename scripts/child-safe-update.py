#!/usr/bin/env python3
"""Transfer only application code, keeping a private on-child recovery snapshot."""
import base64
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import pwd
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

UNITS = ('picamera.service', 'web_server.service', 'child-csv-to-mqtt.service')
KEY = 'presence-hub-public.key'
BACKUP_DIR = '.presence-update-backups'
MIN_FREE = 2 * 1024 ** 3
UNIT_CODE = dict(zip(UNITS, ('Picamera.py', 'web_server.py', 'child-csv-to-mqtt.py')))
MODEL_STATUS = Path('/tmp/model_status.json')
DATA_DIRS = ('logs', 'send_logs', 'outbox', 'sent', 'nacked', 'images', 'raw_images',
             '.local/state/presence-logger')
ENV_PATHS = ('WATCH_DIR', 'ARCHIVE_DIR', 'NACKED_DIR', 'ACK_DB', 'SEND_TARGET_STATE_PATH', 'PRESENCE_CLOCK_MARKER')


def emit(message, *, error=False):
    try:
        print(message, file=sys.stderr if error else sys.stdout, flush=True)
    except OSError:
        pass  # An SSH disconnect must never prevent local recovery.


def command(*args, capture=False):
    result = subprocess.run(args, check=True, text=True, capture_output=True)
    return result.stdout.strip() if capture else None


def systemctl(*args):
    return command('sudo', '-n', 'systemctl', *args)


def property_of(unit, name):
    return command('systemctl', 'show', unit, '-p', name, '--value', capture=True)


def check_key(data):
    if len(base64.b64decode(data.strip(), validate=True)) != 32:
        raise ValueError('親機の公開鍵の形式が不正です')


def read_payload(stream, allowed):
    if any(Path(name).name != name or name in ('.', '..') for name in allowed):
        raise ValueError('配布対象はホーム直下の通常ファイルに限定します')
    with tarfile.open(fileobj=stream, mode='r|gz') as archive:
        result = {}
        for item in archive:
            if not item.isfile() or item.name not in allowed or item.name in result:
                raise ValueError('配布ファイル一覧が不正です')
            result[item.name] = (archive.extractfile(item).read(), item.mode & 0o777)
    if set(result) != allowed:
        raise ValueError('配布ファイルが不足しています')
    check_key(result[KEY][0])
    for name, (data, _) in result.items():
        if name.endswith('.py'):
            compile(data, name, 'exec')
    return result


def backup_paths(home):
    paths = {home / name for name in DATA_DIRS}
    for pattern in ('*.json', '*.db', '*.db-*', '*.sqlite', '*.sqlite-*', '*.sqlite3', '*.sqlite3-*'):
        paths.update(home.glob(pattern))
    for unit in UNITS:
        if property_of(unit, 'LoadState') != 'loaded':
            raise RuntimeError(f'{unit} がありません。既存サービスを確認してください')
        if property_of(unit, 'User') != pwd.getpwuid(os.geteuid()).pw_name:
            raise RuntimeError(f'{unit} の実行ユーザーとSSHユーザーが一致しません')
        executable = property_of(unit, 'ExecStart')
        expected = str(home / UNIT_CODE[unit])
        argv = re.search(r'argv\[\]=(.*?)(?: ;|$)', executable)
        arguments = shlex.split(argv.group(1)) if argv else []
        if len(arguments) < 2 or arguments[0] != '/usr/bin/python3' or arguments[1] != expected:
            raise RuntimeError(f'{unit} の起動ファイルが更新対象と一致しません')
        if property_of(unit, 'EnvironmentFiles'):
            raise RuntimeError(f'{unit} に環境ファイルがあります。保存場所を個別に確認してください')
        env = dict(part.split('=', 1) for part in shlex.split(property_of(unit, 'Environment')) if '=' in part)
        work = Path(property_of(unit, 'WorkingDirectory') or '/')
        if env.get('PRESENCE_HUB_PUBLIC_KEY'):
            key_path = Path(env['PRESENCE_HUB_PUBLIC_KEY'])
            if (work / key_path).resolve() != home / KEY:
                raise RuntimeError(f'{unit} の親機公開鍵の保存場所を個別に確認してください')
        if unit == 'child-csv-to-mqtt.service':
            for key, default in (('WATCH_DIR', 'outbox'), ('ARCHIVE_DIR', 'sent'),
                                 ('NACKED_DIR', 'nacked'), ('ACK_DB', 'ack.db')):
                env.setdefault(key, default)
            watch = Path(env['WATCH_DIR'])
            watch = work / watch if not watch.is_absolute() else watch
            env.setdefault('SEND_TARGET_STATE_PATH', str(watch.parent / 'send_target_state.json'))
        for key in ENV_PATHS:
            if not env.get(key):
                continue
            path = Path(env[key])
            path = (work / path).resolve() if not path.is_absolute() else path.resolve()
            if not path.is_relative_to(home) or path == home or path.is_relative_to(home / BACKUP_DIR) or path.is_relative_to(home / '.deploy-backups'):
                raise RuntimeError(f'{unit} の {key} の保存場所を個別に確認してください')
            paths.add(path)
            if key == 'ACK_DB':
                paths.update(Path(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal'))
    existing = sorted((p for p in paths if p.exists()), key=lambda p: (len(p.parts), str(p)))
    selected = []
    for path in existing:
        if any(path.is_relative_to(parent) for parent in selected):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(home):
            raise RuntimeError(f'保存場所がリンクです。個別確認が必要です: {path.name}')
        selected.append(path)
    return selected


def file_fingerprints(path):
    if path.is_symlink():
        raise RuntimeError(f'バックアップ対象にリンクがあります: {path.name}')
    if path.is_file():
        yield path, path.stat().st_size
    elif path.is_dir():
        for child in path.iterdir():
            yield from file_fingerprints(child)
    else:
        raise RuntimeError(f'通常ファイルではありません: {path.name}')


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def require_space(home, paths, reserve):
    files = [(p, size) for path in paths for p, size in file_fingerprints(path)]
    if shutil.disk_usage(home).free < sum(size for _, size in files) + reserve + MIN_FREE:
        raise RuntimeError('バックアップ後に2GiBの空き容量を確保できません。更新を中止します')
    return files


def snapshot(home, paths, destination, reserve):
    files = require_space(home, paths, reserve)
    for path in paths:
        target = destination / path.relative_to(home)
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            shutil.copytree(path, target, copy_function=shutil.copy2)
        else:
            shutil.copy2(path, target)
    for path, size in files:
        copied = destination / path.relative_to(home)
        if copied.stat().st_size != size or digest(path) != digest(copied):
            raise RuntimeError(f'バックアップの照合に失敗しました: {path.name}')
    emit(f'設定・データのバックアップ照合完了 ({len(files)} ファイル)')


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_snapshot(directory):
    for folder, _, files in os.walk(directory, topdown=False):
        for name in files:
            with (Path(folder) / name).open('rb') as stream:
                os.fsync(stream.fileno())
        sync_directory(folder)
    sync_directory(directory.parent)


def install_file(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.presence-update-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.chmod(mode)
            os.replace(temporary, path)
            sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def model_signature():
    try:
        stat = MODEL_STATUS.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return None


def healthcheck(previous_model, timeout=60):
    deadline = time.monotonic() + timeout
    consecutive = 0
    previous_processes = None
    while time.monotonic() < deadline:
        try:
            for unit in UNITS:
                command('systemctl', 'is-active', '--quiet', unit)
            processes = tuple((property_of(unit, 'MainPID'), property_of(unit, 'NRestarts')) for unit in UNITS)
            if any(pid in ('', '0') for pid, _ in processes):
                raise RuntimeError('起動プロセスが確認できません')
            if model_signature() in (None, previous_model):
                raise RuntimeError('更新後のカメラ状態がまだありません')
            with urllib.request.urlopen('http://127.0.0.1:8080/', timeout=3) as response:
                if response.status != 200:
                    raise RuntimeError('Web UI が応答しません')
            with urllib.request.urlopen('http://127.0.0.1:8080/model_status', timeout=3) as response:
                if json.load(response).get('status') != 'ready':
                    raise RuntimeError('カメラの推論準備が完了していません')
            consecutive = consecutive + 1 if processes == previous_processes else 1
            previous_processes = processes
            if consecutive >= 3:
                return
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError):
            consecutive = 0
        time.sleep(2)
    raise RuntimeError('更新後の起動・カメラ・Web UI の確認に失敗しました')


def update(home, payload):
    if importlib.util.find_spec('cryptography') is None:
        raise RuntimeError('子機に python3-cryptography が必要です。更新していません')
    if importlib.util.find_spec('paho.mqtt') is None:
        raise RuntimeError('子機に paho-mqtt が必要です。更新していません')
    paths = backup_paths(home)
    for name in payload:
        dest = home / name
        if dest.is_symlink() or (dest.exists() and not dest.is_file()):
            raise RuntimeError(f'更新先が通常ファイルではありません: {name}')
        if any(dest == path or dest.is_relative_to(path) for path in paths):
            raise RuntimeError(f'アプリ更新対象と保存データが重複しています: {name}')
    reserve = sum(len(data) + ((home / name).stat().st_size if (home / name).exists() else 0) for name, (data, _) in payload.items())
    require_space(home, paths, reserve)
    root = home / BACKUP_DIR
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError('バックアップ先が不正です')
    with (root / '.safe-update.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        backup = Path(tempfile.mkdtemp(prefix='safe-' + time.strftime('%Y%m%d-%H%M%S') + '-', dir=root))
        emit(f'旧版とデータの退避先: {backup}')
        code_backup = backup / 'code'
        code_backup.mkdir()
        original = {}
        changed = []
        stopped = False
        snapshot_complete = False
        active = [unit for unit in UNITS if property_of(unit, 'ActiveState') == 'active']
        try:
            stopped = True
            systemctl('stop', *UNITS)
            if any(property_of(unit, 'ActiveState') not in ('inactive', 'failed') for unit in UNITS):
                raise RuntimeError('全サービスの停止を確認できませんでした')
            # 停止後に再取得。停止中のデータ、SQLite WAL も含めて完全にコピーする。
            paths = backup_paths(home)
            snapshot(home, paths, backup / 'data', reserve)
            snapshot_complete = True
            for name in payload:
                dest = home / name
                if dest.exists():
                    shutil.copy2(dest, code_backup / name)
                    if digest(dest) != digest(code_backup / name):
                        raise RuntimeError(f'旧アプリの照合失敗: {name}')
                    original[name] = dest.stat().st_mode & 0o777
            (backup / 'original.json').write_text(json.dumps(original), encoding='utf-8')
            sync_snapshot(backup)
            for name, (data, mode) in payload.items():
                changed.append(name)
                install_file(home / name, data, original.get(name, mode))
            for name, (data, _) in payload.items():
                if digest(home / name) != hashlib.sha256(data).hexdigest():
                    raise RuntimeError(f'更新後の照合失敗: {name}')
            require_space(home, [], 0)
            previous_model = model_signature()
            systemctl('start', *UNITS)
            healthcheck(previous_model)
            (backup / 'SUCCESS').touch()
            sync_directory(backup)
            emit('アプリ更新・起動確認完了。設定とデータのバックアップを保持しました')
        except BaseException:
            # Recovery must run even if the SSH channel has disappeared or signals repeat.
            if sys.argv[1:2] == ['receive']:
                for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
                    signal.signal(sig, signal.SIG_IGN)
            emit('更新失敗。旧アプリと元のサービス稼働状態を復元します', error=True)
            errors = []
            if not snapshot_complete and (backup / 'data').exists():
                try:
                    shutil.rmtree(backup / 'data')  # Only this attempt's incomplete copy.
                except OSError as exc:
                    errors.append(str(exc))
            if changed:
                try:
                    systemctl('stop', *UNITS)
                except Exception as exc:
                    emit(f'一括停止失敗: {exc}。個別停止を試行します', error=True)
                    for unit in UNITS:
                        try:
                            systemctl('stop', unit)
                        except Exception as stop_error:
                            errors.append(str(stop_error))
                try:
                    if any(property_of(unit, 'ActiveState') not in ('inactive', 'failed') for unit in UNITS):
                        raise RuntimeError('旧コード復元前に全サービスを停止できませんでした')
                    for name in changed:
                        try:
                            if name in original:
                                install_file(home / name, (code_backup / name).read_bytes(), original[name])
                                if digest(home / name) != digest(code_backup / name):
                                    raise RuntimeError(f'旧コードの照合失敗: {name}')
                            else:
                                (home / name).unlink(missing_ok=True)
                        except Exception as exc:
                            errors.append(str(exc))
                except Exception as exc:
                    errors.append(str(exc))
            if stopped and active and not errors:
                try:
                    require_space(home, [], 0)
                except Exception as exc:
                    errors.append(str(exc))
            if stopped and active and not errors:
                # Restored code is safe to start, while preserving data created during the update.
                for unit in active:
                    try:
                        systemctl('start', unit)
                        if property_of(unit, 'ActiveState') != 'active':
                            raise RuntimeError(f'{unit} の再起動を確認できません')
                    except Exception as exc:
                        errors.append(str(exc))
            if errors:
                (backup / 'RECOVERY_REQUIRED').write_text('\n'.join(errors), encoding='utf-8')
                emit(f'復元の手動確認が必要です: {backup}', error=True)
            else:
                (backup / 'ROLLED_BACK').touch()
                emit('旧コードを復元しました。保存データは巻き戻していません。', error=True)
            sync_directory(backup)
            raise


def interrupted(signum, frame):
    raise InterruptedError(f'更新が中断されました ({signum})')


def receive(names):
    signal.signal(signal.SIGHUP, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    payload = read_payload(sys.stdin.buffer, set(names) | {KEY})
    home = Path.home().resolve()
    if home != Path('/home/pi'):
        raise RuntimeError('SSHユーザーのホームが /home/pi ではありません。更新を中止します')
    update(home, payload)


def send(host, child_source, key_path, names):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*', host):
        raise ValueError('子機のSSH名が不正です')
    key_path = Path(key_path)
    check_key(key_path.read_bytes())
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for name in names:
            archive.add(Path(child_source) / name, arcname=name)
        archive.add(key_path, arcname=KEY)
    receiver = Path(__file__).read_text(encoding='utf-8')
    remote = shlex.join(['/usr/bin/python3', '-c', receiver, 'receive', *names])
    subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=10',
                    '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
                    '--', host, remote], input=buffer.getvalue(), check=True)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'receive':
            receive(sys.argv[2:])
        elif sys.argv[1] == 'send':
            send(*sys.argv[2:5], sys.argv[5:])
        else:
            raise ValueError('不明な更新モード')
    except Exception as exc:
        emit(f'子機更新失敗: {exc}', error=True)
        sys.exit(1)
