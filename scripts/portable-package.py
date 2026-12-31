#!/usr/bin/env python3
"""Create and install a new-device bundle using explicit source and image manifests."""
import argparse
import hashlib
import gzip
import json
import os
import pwd
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def docker(*args, capture=False):
    return subprocess.run(['docker', *args], check=True, text=True, capture_output=capture).stdout


def inspect_image(tag):
    image = json.loads(docker('image', 'inspect', tag, capture=True))[0]
    if image['Architecture'] != 'arm64' or image['Os'] != 'linux':
        raise ValueError(f'ARM64 Linux イメージではありません: {tag}')
    return {'tag': tag, 'id': image['Id'], 'architecture': image['Architecture']}


def copy_source(source, app):
    names = read_json(source / 'portable/source-files.json')
    if len(names) != len(set(names)):
        raise ValueError('ソース一覧に重複があります')
    for name in names:
        rel = Path(name)
        original = source / rel
        if rel.is_absolute() or '..' in rel.parts or original.is_symlink() or not original.is_file() or not original.resolve().is_relative_to(source.resolve()):
            raise ValueError(f'パッケージ対象が不正です: {name}')
        target = app / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, target)
    # Machine-specific values are deliberately generated instead of copied.
    shutil.copy2(source / 'portable/site.env.example', app / 'site.env.example')
    shutil.copy2(source / 'portable/secrets.env.example', app / 'config/secrets.env.example')
    (app / 'config/site').mkdir(parents=True)
    for name in ('bridge', 'detector'):
        shutil.copy2(app / f'config/{name}.yaml.example', app / f'config/site/{name}.yaml')
    (app / 'config/profiles.yaml.example').write_text('profiles: {}\nunknown_ssid_policy: drop\n', encoding='utf-8')
    (app / 'config/device.yaml.example').write_text('device_id: null\nstation: {sta_no1: "", sta_no2: "", sta_no3: ""}\n', encoding='utf-8')
    write_json(app / 'child/id_names_config.json', {'id_names': {str(n): ['', '', ''] for n in range(1, 14)}})
    write_json(app / 'child/send_target_config.json', {'enabled': False, 'host': '', 'port': 1883, 'topic': 'presence/record', 'username': '', 'password': '', 'interval': 600, 'time_sync_enabled': True, 'time_sync_interval': 3600})
    (app / 'fleet').mkdir()
    (app / 'fleet/children.conf').write_text('# 新しい親機で管理する子機を1行1台登録する\n', encoding='utf-8')


def verify_bridge_source(source, image):
    expected = {p.name: digest(p) for p in (source / 'services/bridge/src').glob('*.py')}
    code = 'import hashlib,json,pathlib; p=pathlib.Path("/app/services/bridge/src"); print(json.dumps({x.name:hashlib.sha256(x.read_bytes()).hexdigest() for x in p.glob("*.py")}))'
    result = docker('run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', 'python', image, '-c', code, capture=True)
    if json.loads(result) != expected:
        raise ValueError('bridgeのコンテナと現在のソースが一致しません。再ビルドが必要です')


COMMON_OS_PACKAGES = ("python3-yaml", "python3-venv", "rsync", "git",
                      "mosquitto-clients", "desktop-file-utils")
DOCKER_PACKAGES = {
    "bookworm": ("docker-ce", "docker-ce-cli", "containerd.io", "docker-compose-plugin"),
    "trixie": ("docker.io", "docker-cli", "docker-compose"),
}
OS_PACKAGES = {version: (*packages, *COMMON_OS_PACKAGES)
               for version, packages in DOCKER_PACKAGES.items()}
DOCKER_FINGERPRINT = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"


def detect_os(release, architecture):
    """Select only the exact supported OS ABI."""
    match = re.search(r'^VERSION_CODENAME=["\']?([a-z]+)["\']?$', release, re.M)
    codename = match.group(1) if match else ''
    if architecture != 'arm64':
        raise ValueError('Raspberry Pi OS 64bit (ARM64) が必要です')
    if codename not in OS_PACKAGES:
        raise ValueError('対応するOSは Raspberry Pi OS Bookworm / Trixie です')
    return codename


def current_os():
    return detect_os(Path('/etc/os-release').read_text(),
                     subprocess.check_output(['dpkg','--print-architecture'],text=True).strip())


def verify_apt_archive(path, codename, *, checked_hashes=None, require_people_gui=False):
    """Validate each .deb against its package index and target OS before copying."""
    index = path / 'Packages'
    expected = {}
    versions = {}
    for stanza in index.read_text(encoding='utf-8').split('\n\n'):
        fields = dict(line.split(': ', 1) for line in stanza.splitlines() if ': ' in line and not line.startswith(' '))
        if 'Filename' not in fields:
            continue
        rel = Path(fields['Filename'])
        name = rel.name
        if (rel.is_absolute() or len(rel.parts) != 1 or name in expected or not name.endswith('.deb')
                or fields.get('Architecture') not in ('arm64', 'all')):
            raise ValueError('apt パッケージ一覧が不正です')
        expected[name] = fields['SHA256']
        versions[fields['Package']] = fields['Version']
    actual = {p.name for p in path.glob('*.deb')}
    if not expected or actual != set(expected):
        raise ValueError('apt パッケージのファイル一覧が一致しません')
    if not set(OS_PACKAGES[codename]) <= versions.keys():
        raise ValueError(f'{codename} 用必須パッケージが不足しています')
    if require_people_gui and 'python3-tk' not in versions:
        raise ValueError(f'{codename} 用人数計測画面のGUI依存部品が不足しています')
    if codename == 'trixie' and int(versions['docker-compose'].split(':')[-1].split('.')[0]) < 2:
        raise ValueError('Trixie 用 Docker Compose v2 が必要です')
    if codename == 'bookworm' and 'docker.io' in versions:
        raise ValueError('Bookworm 用 Docker Engine と混在しています')
    label = path / 'OS-RELEASE.json'
    if label.exists():
        data = read_json(label)
        if data.get('codename') != codename or data.get('architecture') != 'arm64':
            raise ValueError('apt パッケージのOS識別情報が一致しません')
    elif codename == 'bookworm':
        raise ValueError('Bookworm 用 apt パッケージの識別情報がありません')
    compressed = path / 'Packages.gz'
    if compressed.exists() and gzip.decompress(compressed.read_bytes()) != index.read_bytes():
        raise ValueError('apt パッケージの圧縮一覧が一致しません')
    for name, sha in expected.items():
        p = path / name
        actual_hash = digest(p) if checked_hashes is None else checked_hashes.get(name)
        if p.is_symlink() or actual_hash != sha:
            raise ValueError(f'apt パッケージ照合失敗: {name}')
    return len(expected)


def source_archive(source, codename, *, require_people_gui=False):
    optional = source / ".kit/portable-people-deps" / codename / "apt"
    if require_people_gui and optional.is_dir():
        return optional
    path = source / '.kit/portable-os-deps' / codename / 'apt'
    if path.is_dir() or codename != 'trixie':
        return path
    # Existing installations and the older offline kit contain Trixie only.
    legacy = source / '.kit/portable-os-deps/apt'
    return legacy if legacy.is_dir() else source / '.kit/offline/apt'


def copy_os_dependencies(source, stage, *, require_people_gui=False):
    for codename in OS_PACKAGES:
        archive = source_archive(source, codename, require_people_gui=require_people_gui)
        if not archive.is_dir():
            raise ValueError(f'{codename} 用オフライン部品がありません: {archive}')
        count = verify_apt_archive(archive, codename, require_people_gui=require_people_gui)
        dest = stage / 'apt' / codename
        dest.mkdir(parents=True)
        for path in archive.iterdir():
            if path.suffix == '.deb' or path.name in ('Packages', 'Packages.gz', 'PACKAGES.lock', 'OS-RELEASE.json'):
                shutil.copy2(path, dest / path.name)
        write_json(dest/'OS-RELEASE.json', {'codename': codename, 'architecture': 'arm64',
                                           'requested': OS_PACKAGES[codename]})
        verify_apt_archive(dest, codename, require_people_gui=require_people_gui)
        print(f'{codename} 用オフライン部品 {count} 個を同梱しました', flush=True)


def offline_versions(manifest):
    if not manifest.get('offline_os'):
        if manifest.get('os_versions'):
            raise ValueError('オフライン部品の対応OS一覧が不正です')
        return []
    # The original format had one Trixie repository at apt/.
    versions = manifest.get('os_versions', ['trixie'])
    if (not isinstance(versions, list) or not versions
            or any(not isinstance(version,str) or version not in OS_PACKAGES for version in versions)
            or len(versions) != len(set(versions))):
        raise ValueError('対応OSの一覧が不正です')
    return versions


def package_archive(package, manifest, codename):
    if codename not in offline_versions(manifest):
        raise ValueError(f'{codename} 用オフライン部品が同梱されていません')
    archive = package/'apt'/codename if 'os_versions' in manifest else package/'apt'
    if not (archive/'Packages').is_file():
        raise ValueError(f'{codename} 用パッケージ一覧がありません')
    return archive


def fetch_bookworm(output):
    """Obtain signed official ARM64 packages in an isolated apt state."""
    if os.geteuid() == 0:
        raise PermissionError('部品取得は一般ユーザーで実行してください')
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='presence-bookworm-', dir=output.parent) as temp:
        work = Path(temp)
        for name in ('lists/partial', 'cache/archives/partial', 'repo', 'gnupg', 'preferences.d'):
            (work/name).mkdir(parents=True, exist_ok=True)
        (work/'gnupg').chmod(0o700)
        (work/'status').touch()
        (work/'preferences').touch()
        docker_key = work/'docker.asc'
        subprocess.run(['curl','-fsSL','--retry','3','https://download.docker.com/linux/debian/gpg',
                        '-o',str(docker_key)],check=True)
        key_info = subprocess.check_output(['gpg','--homedir',str(work/'gnupg'),'--batch','--show-keys',
                                            '--with-colons',str(docker_key)],text=True)
        primary = []
        expect_fingerprint = False
        for line in key_info.splitlines():
            fields = line.split(':')
            if fields[0] == 'pub':
                expect_fingerprint = True
            elif fields[0] == 'sub':
                expect_fingerprint = False
            elif fields[0] == 'fpr' and expect_fingerprint:
                primary.append(fields[9])
                expect_fingerprint = False
        if primary != [DOCKER_FINGERPRINT]:
            raise RuntimeError('Docker公式署名鍵の主鍵指紋が一致しません')
        subprocess.run(['gpg','--homedir',str(work/'gnupg'),'--batch','--import',str(docker_key)],check=True)
        docker_key = work/'docker.gpg'
        with docker_key.open('wb') as stream:
            subprocess.run(['gpg','--homedir',str(work/'gnupg'),'--batch','--export',DOCKER_FINGERPRINT],
                           stdout=stream,check=True)
        debian_key = '/usr/share/keyrings/debian-archive-keyring.gpg'
        source = work/'sources.list'
        source.write_text(
            f'deb [arch=arm64 signed-by={debian_key}] https://deb.debian.org/debian bookworm main\n'
            f'deb [arch=arm64 signed-by={debian_key}] https://deb.debian.org/debian bookworm-updates main\n'
            f'deb [arch=arm64 signed-by={debian_key}] https://deb.debian.org/debian-security bookworm-security main\n'
            f'deb [arch=arm64 signed-by={docker_key}] https://download.docker.com/linux/debian bookworm stable\n')
        env = dict(os.environ, LC_ALL='C')
        options = ['-o', f'Dir::Etc::sourcelist={source}', '-o', 'Dir::Etc::sourceparts=-',
                   '-o', f'Dir::State::lists={work/"lists"}', '-o', f'Dir::State::status={work/"status"}',
                   '-o', f'Dir::Cache={work/"cache"}', '-o', f'Dir::Cache::archives={work/"cache/archives"}',
                   '-o', f'Dir::Etc::preferences={work/"preferences"}',
                   '-o', f'Dir::Etc::preferencesparts={work/"preferences.d"}',
                   '-o', 'Acquire::Languages=none', '-o', 'APT::Architecture=arm64',
                   '-o', 'APT::Install-Recommends=false', '-o', 'Debug::NoLocking=1', '-o', 'Acquire::Retries=3']
        subprocess.run(['apt-get', *options, 'update'], env=env, check=True)
        subprocess.run(['apt-get', *options, '--download-only', '-y', 'install', *OS_PACKAGES['bookworm'], 'python3-tk'],
                       env=env, check=True)
        repo = work/'repo'
        for deb in sorted((work/'cache/archives').glob('*.deb')):
            shutil.move(deb, repo/deb.name)
        with (repo/'Packages').open('w') as stream:
            subprocess.run(['apt-ftparchive', 'packages', '.'], cwd=repo, stdout=stream, check=True)
        with gzip.open(repo/'Packages.gz', 'wb') as stream:
            stream.write((repo/'Packages').read_bytes())
        write_json(repo/'OS-RELEASE.json', {'codename': 'bookworm', 'architecture': 'arm64',
                                           'requested': OS_PACKAGES['bookworm']})
        count = verify_apt_archive(repo, 'bookworm')
        os.replace(repo, output)
        print(f'Bookworm ARM64依存部品 {count} 個: {output}', flush=True)

def existing_docker_ready(user):
    """An existing, incomplete Docker installation must be left untouched."""
    if shutil.which('docker'):
        if subprocess.run(['docker','compose','version'],capture_output=True).returncode:
            raise RuntimeError('既存DockerにComposeがありません。既存構成を保持して中止しました')
        socket_active = subprocess.run(['systemctl','is-active','--quiet','docker.socket'],capture_output=True).returncode == 0
        if socket_active and subprocess.run(['systemctl','is-active','--quiet','docker.service'],capture_output=True).returncode:
            raise RuntimeError('既存Dockerが停止中です。既存設定を保持して中止しました')
        if subprocess.run(['docker','info'],capture_output=True).returncode:
            raise RuntimeError('既存Dockerが停止中です。既存設定を保持して中止しました')
        return True
    for unit in ('docker.service','docker.socket'):
        if subprocess.run(['systemctl','cat',unit],capture_output=True).returncode == 0:
            raise RuntimeError('既存Dockerのサービス設定があります。変更せず中止しました')
    installed = subprocess.run(['dpkg-query','-W','-f=${binary:Package}\t${Status}\n',
                                'docker.io','docker-cli','docker-ce','docker-ce-cli','docker-compose',
                                'docker-compose-plugin'], capture_output=True,text=True)
    if any(line.endswith('install ok installed') for line in installed.stdout.splitlines()):
        raise RuntimeError('既存Docker関連パッケージがあります。変更せず中止しました')
    if user and user != 'root':
        home = Path(pwd.getpwnam(user).pw_dir)
        if any((home/name).exists() for name in ('.local/bin/docker','bin/docker',
                                                 '.config/systemd/user/docker.service')):
            raise RuntimeError('既存のユーザー用Docker設定があります。変更せず中止しました')
    return False


def prepare_os(package, *, check_only=False):
    package = package.resolve()
    if os.geteuid() != 0:
        raise PermissionError('sudo python3 install.py prepare-os . で実行してください')
    codename = current_os()
    manifest = verify(package)
    archive = package_archive(package, manifest, codename)
    print(f'OS自動判別: {codename} (ARM64)。対応するオフライン部品を使用します。', flush=True)
    # Do not replace a running Docker installation.
    packages = list(OS_PACKAGES[codename])
    if manifest.get("people_counter_gui"):
        packages.append("python3-tk")
    user = os.environ.get('SUDO_USER')
    if not check_only and (not user or user=='root'):
        raise ValueError('一般ユーザーのターミナルから sudo で実行してください')
    docker_ready = existing_docker_ready(user)
    if docker_ready:
        packages = [p for p in packages if p not in DOCKER_PACKAGES[codename]]
    with tempfile.TemporaryDirectory(prefix='presence-offline-apt-') as tmp:
        work = Path(tmp)
        work.chmod(0o755)
        lists = work/'lists'
        lists.mkdir(mode=0o755)
        source = work/'sources.list'
        repository = work/'repository'
        repository.symlink_to(archive, target_is_directory=True)
        source.write_text(f'deb [trusted=yes] {repository.as_uri()} ./\n')
        cache=work/'archives';cache.mkdir(mode=0o755)
        env = dict(os.environ, LC_ALL='C', LANG='C')
        args = ['apt-get','-o',f'Dir::Etc::sourcelist={source}',
                '-o','Dir::Etc::sourceparts=-','-o',f'Dir::State::lists={lists}',
                '-o',f'Dir::Cache::archives={cache}','-o','APT::Sandbox::User=root','-o','Acquire::Languages=none','-o','APT::Install-Recommends=false']
        subprocess.run([*args,'update'],env=env,check=True)
        plan = subprocess.run([*args,'-s','--no-remove','--no-upgrade','install',*packages],
                              env=env,check=True,capture_output=True,text=True).stdout
        # Upgrading an existing shared dependency can affect another app.
        if any(line.startswith('Remv ') or re.match(r'^Inst \S+ \[',line) for line in plan.splitlines()):
            raise RuntimeError('既存ソフトの削除または更新が必要です。変更せず終了しました')
        print(plan,flush=True)
        if check_only:
            print('オフライン導入の依存関係を確認しました。OSは変更していません')
            return
        subprocess.run([*args,'-y','--no-remove','--no-upgrade','install',*packages],env=env,check=True)
    if not docker_ready:
        subprocess.run(['systemctl','enable','--now','docker'],check=True)
    subprocess.run(['docker','compose','version'],check=True)
    subprocess.run(['usermod','-aG','docker',user],check=True)
    print('OS用部品の導入完了。ログアウトして再ログインした後、install を実行してください。')


def pack(source, output, include_camera, include_os=False, *, include_people_counter=False):
    source = source.resolve()
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f'出力先が既に存在します: {output}')
    modules = read_json(source / 'portable/modules.json')
    role = 'hub-camera' if include_camera else 'hub'
    names = list(modules['roles'][role])
    if include_people_counter:
        names.append('people_counter')
    images = [inspect_image(modules['modules'][name]['image']) for name in names if 'image' in modules['modules'][name]]
    verify_bridge_source(source, modules['modules']['collector']['image'])
    docker('run','--rm','--pull','never','--network','none','--entrypoint','sh',modules['modules']['oracle_writer']['image'],'-c','grep -aq /merge_batch /app/Main.class')
    if include_camera:
        docker('run','--rm','--pull','never','--network','none','--entrypoint','python',modules['modules']['usb_camera']['image'],'-c',"from services.detector.src.inference import PersonDetector; PersonDetector.from_model_path(model_path='/opt/models/efficientdet_lite0.tflite', score_threshold=.5, target_category='person')")
    if include_people_counter:
        image = modules['modules']['people_counter']['image']
        expected = {p.name: digest(p) for p in (source/'services/detector/src').glob('*.py')}
        code = 'import hashlib,json,pathlib; p=pathlib.Path("/app/services/detector/src"); print(json.dumps({x.name:hashlib.sha256(x.read_bytes()).hexdigest() for x in p.glob("*.py")}))'
        if json.loads(docker('run','--rm','--pull','never','--network','none','--entrypoint','python',image,'-c',code,capture=True)) != expected:
            raise ValueError('人数計測イメージと現在のソースが一致しません')
        docker('run','--rm','--pull','never','--network','none','--entrypoint','python',image,'-c',
               "import cryptography; from services.detector.src.inference import PersonDetector; PersonDetector.from_model_path(model_path='/opt/models/efficientdet_lite0.tflite', score_threshold=.5, target_category='person')")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.presence-package-', dir=output.parent) as temp:
        stage = Path(temp) / 'package'
        app = stage / 'app'
        app.mkdir(parents=True)
        copy_source(source, app)
        shutil.copy2(source / 'scripts/portable-package.py', stage / 'install.py')
        shutil.copy2(source / 'portable/README.md', stage / 'README.md')
        shutil.copy2(source / 'portable/SETUP-OFFLINE.sh', stage / 'SETUP-OFFLINE.sh')
        shutil.copy2(source / 'portable/オフライン導入.desktop', stage / 'オフライン導入.desktop')
        (stage / 'オフライン導入.desktop').chmod(0o755)
        shutil.copy2(source / 'portable/modules.json', stage / 'modules.json')
        if include_os:copy_os_dependencies(source,stage,require_people_gui=include_people_counter)
        print('Docker イメージを保存しています', flush=True)
        docker('image', 'save', '-o', str(stage / 'images.tar'), *[im['tag'] for im in images])
        hashes = {str(p.relative_to(stage)): digest(p) for p in stage.rglob('*') if p.is_file()}
        write_json(stage / 'manifest.json', {'format': 1, 'architecture': 'arm64', 'roles': ['hub', 'hub-camera'] if include_camera else ['hub'], 'images': images, 'offline_os': include_os, 'people_counter_gui': include_os and include_people_counter, 'os_versions': list(OS_PACKAGES) if include_os else [], 'files': hashes})
        verify(stage)
        os.replace(stage, output)
    print(f'パッケージ完成: {output}', flush=True)


def verify(package):
    package = package.resolve()
    manifest = read_json(package / 'manifest.json')
    if manifest.get('format') != 1 or manifest.get('architecture') != 'arm64':
        raise ValueError('パッケージ形式または対象アーキテクチャが不正です')
    actual = set()
    for path in package.rglob('*'):
        if path.is_symlink():
            raise ValueError(f'パッケージにリンクがあります: {path.name}')
        if path.is_file() and path != package / 'manifest.json':
            actual.add(str(path.relative_to(package)))
    if actual != set(manifest['files']):
        raise ValueError('パッケージのファイル一覧が一致しません')
    for name, expected in manifest['files'].items():
        if digest(package / name) != expected:
            raise ValueError(f'ファイル照合失敗: {name}')
    for codename in offline_versions(manifest):
        archive = package_archive(package, manifest, codename)
        prefix = str(archive.relative_to(package)) + '/'
        hashes = {name[len(prefix):]: value for name,value in manifest['files'].items()
                  if name.startswith(prefix)}
        verify_apt_archive(archive, codename, checked_hashes=hashes,
                           require_people_gui=manifest.get("people_counter_gui", False))
    return manifest


def install(package, destination, role):
    package = package.resolve()
    destination = destination.resolve()
    manifest = verify(package)
    if role not in manifest['roles']:
        raise ValueError(f'このパッケージには {role} 役割のイメージがありません')
    if manifest.get('offline_os'):
        package_archive(package, manifest, current_os())
    if destination.exists():
        raise FileExistsError(f'既存の機体を保護するため新規配置のみ可能です: {destination}')
    modules = read_json(package / 'modules.json')
    tags = {modules['modules'][name]['image'] for name in modules['roles'][role] if 'image' in modules['modules'][name]}
    if not tags <= {im['tag'] for im in manifest['images']}:
        raise ValueError('選択した役割のイメージが不足しています')
    # Never replace a differently tagged image on a running host; installation is for new machines.
    for im in manifest['images']:
        probe = subprocess.run(['docker','image','inspect','--format','{{.Id}}',im['tag']], capture_output=True,text=True)
        if probe.returncode == 0 and probe.stdout.strip() != im['id']:
            raise ValueError(f'異なる既存イメージが存在します: {im["tag"]}')
    docker('image', 'load', '-i', str(package / 'images.tar'))
    for im in manifest['images']:
        if inspect_image(im['tag']) != im:
            raise ValueError(f'読み込んだイメージが一致しません: {im["tag"]}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.presence-install-', dir=destination.parent) as temp:
        stage = Path(temp) / 'app'
        shutil.copytree(package / 'app', stage)
        # FAT/exFAT copies lose Unix mode bits; restore the runtime executable entrypoints.
        for path in stage.rglob('*'):
            if path.is_file() and (path.suffix in ('.sh','.desktop') or (path.suffix=='.py' and path.relative_to(stage).parts[0] in ('scripts','desktop'))):
                path.chmod(0o755)
        kit = stage / '.kit'
        for codename in offline_versions(manifest):
            dependency_copy=kit/'portable-os-deps'/codename/'apt'
            shutil.copytree(package_archive(package,manifest,codename),dependency_copy)
            verify_apt_archive(dependency_copy,codename)
        (kit / 'docker-images').mkdir(parents=True)
        shutil.copy2(package / 'images.tar', kit / 'docker-images/runtime.tar')
        if digest(kit / 'docker-images/runtime.tar') != manifest['files']['images.tar']:
            raise ValueError('Dockerイメージのコピー照合失敗')
        text = (stage / 'site.env.example').read_text(encoding='utf-8')
        text = text.replace('HUB_MODE=1', 'HUB_MODE=0' if role == 'hub-camera' else 'HUB_MODE=1')
        (stage / 'site.env').write_text(text, encoding='utf-8')
        (stage / 'site.env').chmod(0o600)
        shutil.copy2(stage / 'config/secrets.env.example', kit / 'secrets.env')
        (kit / 'secrets.env').chmod(0o600)
        (stage / '.portable-role').write_text(role+'\n', encoding='utf-8')
        if destination.exists():
            raise FileExistsError(f'配置先が作成されていました: {destination}')
        os.replace(stage, destination)
    print(f'新規配置完了: {destination} ({role})。site.env と .kit/secrets.env を設定してください', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('pack');p.add_argument('--output', type=Path, required=True);p.add_argument('--include-camera', action='store_true');p.add_argument('--include-os-deps', action='store_true');p.add_argument('--include-people-counter', action='store_true')
    p = sub.add_parser('fetch-bookworm');p.add_argument('--output',type=Path,required=True)
    p = sub.add_parser('prepare-os');p.add_argument('package',type=Path);p.add_argument('--check-only',action='store_true')
    p = sub.add_parser('verify');p.add_argument('package',type=Path)
    p = sub.add_parser('install');p.add_argument('package',type=Path);p.add_argument('--destination',type=Path,required=True);p.add_argument('--role',choices=['hub','hub-camera'],default='hub')
    args=parser.parse_args()
    if args.action=='pack':pack(ROOT,args.output,args.include_camera,args.include_os_deps,include_people_counter=args.include_people_counter)
    elif args.action=='fetch-bookworm':fetch_bookworm(args.output)
    elif args.action=='prepare-os':prepare_os(args.package,check_only=args.check_only)
    elif args.action=='verify':
        manifest=verify(args.package);print('ファイル照合完了:',len(manifest['files']),'役割:',', '.join(manifest['roles']))
    else:install(args.package,args.destination,args.role)


if __name__=='__main__':
    main()
