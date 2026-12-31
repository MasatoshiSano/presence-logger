import importlib.util
import json
from pathlib import Path
import pytest
from scripts.tests.shellhelp import REPO_ROOT, run_bash

spec=importlib.util.spec_from_file_location('portable_package',REPO_ROOT/'scripts/portable-package.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def test_copy_source_excludes_live_settings_and_data(tmp_path):
    app=tmp_path/'app';app.mkdir();module.copy_source(REPO_ROOT,app)
    assert not (app/'site.env').exists()
    assert not (app/'config/site/profiles.yaml').exists()
    assert not (app/'config/site/device.yaml').exists()
    assert not (app/'.kit').exists()
    assert not any(app.rglob('*.db'))
    assert 'FACTORY_IP=\n' in (app/'site.env.example').read_text()
    assert 'PARENT_STA_NO1=\n' in (app/'site.env.example').read_text()
    assert 'ORACLE_PASSWORD=\n' in (app/'config/secrets.env.example').read_text()
    assert (app/'fleet/children.conf').read_text().startswith('#')
    assert json.loads((app/'child/send_target_config.json').read_text())['host']==''
    assert (app/'scripts/child-safe-update.py').is_file()


def fake_package(tmp_path):
    p=tmp_path/'package';p.mkdir();(p/'app').mkdir();(p/'images.tar').write_bytes(b'image')
    (p/'app/hello').write_text('code');(p/'modules.json').write_text((REPO_ROOT/'portable/modules.json').read_text()); files={str(x.relative_to(p)):module.digest(x) for x in p.rglob('*') if x.is_file()};module.write_json(p/'manifest.json',{'format':1,'architecture':'arm64','roles':['hub'],'images':[],'files':files});return p


def test_package_hash_and_extra_file_rejected(tmp_path):
    p=fake_package(tmp_path);module.verify(p)
    (p/'unexpected.db').write_text('data')
    with pytest.raises(ValueError,match='一覧'):module.verify(p)
    (p/'unexpected.db').unlink();(p/'app/hello').write_text('changed')
    with pytest.raises(ValueError,match='照合失敗'):module.verify(p)


def test_install_refuses_existing_destination_and_missing_role(tmp_path):
    p=fake_package(tmp_path); existing=tmp_path/'existing';existing.mkdir();(existing/'site.env').write_text('keep')
    with pytest.raises(FileExistsError):module.install(p,existing,'hub')
    assert (existing/'site.env').read_text()=='keep'
    with pytest.raises(ValueError,match='役割'):module.install(p,tmp_path/'new','hub-camera')


def test_portable_camera_starts_only_detector_no_build(tmp_path,fake_bin):
    repo=tmp_path/'portable';repo.mkdir();(repo/'.portable-role').write_text('hub-camera')
    fake_bin('docker','printf "%s\\n" "$*" >> "$FAKE_LOG"; [ "$1" != start ]')
    import os
    p=run_bash('source desktop/presence-tools/connect-factory-wifi.sh; HUB_MODE=0; detector_start',env=dict(os.environ,PRESENCE_REPO=str(repo)))
    calls=fake_bin.log.read_text().splitlines(); assert calls==['container inspect --format {{.State.Running}} presence-people-counter','start presence-detector',f'compose --project-directory {repo} -f {repo}/docker-compose.yml up -d --no-build --pull never --no-deps detector']


@pytest.mark.parametrize('codename', ['bookworm', 'trixie'])
def test_detects_supported_arm64_os(codename):
    assert module.detect_os(f'ID=debian\nVERSION_CODENAME="{codename}"\n', 'arm64') == codename
    assert module.detect_os(f'VERSION_CODENAME={codename}\n', 'arm64') == codename


@pytest.mark.parametrize('release,architecture', [
    ('VERSION_CODENAME=bullseye\n', 'arm64'),
    ('VERSION_CODENAME=bookworm\n', 'armhf'),
    ('ID=debian\n', 'arm64'),
])
def test_rejects_unsupported_os(release, architecture):
    with pytest.raises(ValueError):
        module.detect_os(release, architecture)


def make_apt_archive(directory, version, *, label=True):
    directory.mkdir(parents=True)
    stanzas = []
    for name in module.OS_PACKAGES[version]:
        package = directory/(name + '_1_arm64.deb')
        package.write_bytes((version + name).encode())
        pkg_version = '2.26.1' if name == 'docker-compose' else '1'
        stanzas.append(f'Package: {name}\nVersion: {pkg_version}\nArchitecture: arm64\n'
                       f'Filename: ./{package.name}\nSHA256: {module.digest(package)}\n')
    (directory/'Packages').write_text('\n'.join(stanzas))
    if label:
        module.write_json(directory/'OS-RELEASE.json', {'codename': version, 'architecture': 'arm64'})


def dual_package(tmp_path):
    package = tmp_path/'package'
    for version in module.OS_PACKAGES:
        make_apt_archive(package/'apt'/version, version)
    files = {str(p.relative_to(package)): module.digest(p) for p in package.rglob('*') if p.is_file()}
    module.write_json(package/'manifest.json', {'format': 1, 'architecture': 'arm64',
                     'roles': ['hub'], 'images': [], 'offline_os': True,
                     'os_versions': ['bookworm', 'trixie'], 'files': files})
    return package


def test_old_trixie_archive_is_compatible(tmp_path):
    legacy = {'offline_os': True}
    make_apt_archive(tmp_path/'apt', 'trixie', label=False)
    assert module.package_archive(tmp_path, legacy, 'trixie') == tmp_path/'apt'
    with pytest.raises(ValueError, match='bookworm'):
        module.package_archive(tmp_path, legacy, 'bookworm')


def test_separate_os_archives_and_recreation(tmp_path):
    source = tmp_path/'source'
    make_apt_archive(source/'.kit/portable-os-deps/bookworm/apt', 'bookworm')
    make_apt_archive(source/'.kit/offline/apt', 'trixie', label=False)
    stage = tmp_path/'stage'
    stage.mkdir()
    module.copy_os_dependencies(source, stage)
    for version in module.OS_PACKAGES:
        assert module.verify_apt_archive(stage/'apt'/version, version) == len(module.OS_PACKAGES[version])
    with pytest.raises(ValueError):
        module.verify_apt_archive(stage/'apt/bookworm', 'trixie')


@pytest.mark.parametrize('version,docker_ready', [('bookworm',False),('trixie',False),('bookworm',True)])
def test_prepare_uses_only_detected_archive(tmp_path, monkeypatch, version, docker_ready):
    import subprocess
    package = dual_package(tmp_path)
    monkeypatch.setattr(module, 'current_os', lambda: version)
    monkeypatch.setattr(module.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(module.shutil, 'which', lambda _: '/usr/bin/docker' if docker_ready else None)
    monkeypatch.delenv('SUDO_USER', raising=False)
    calls = []
    def run(args, **kwargs):
        if args[:2] == ['systemctl', 'cat']:
            return subprocess.CompletedProcess(args,1,stdout='',stderr='')
        if args[0] == 'apt-get':
            calls.append(args)
            source = Path(next(a.split('=',1)[1] for a in args if a.startswith('Dir::Etc::sourcelist=')))
            assert (source.parent/'repository').resolve() == package/'apt'/version
        return subprocess.CompletedProcess(args,0,stdout='',stderr='')
    monkeypatch.setattr(module.subprocess, 'run', run)
    module.prepare_os(package, check_only=True)
    assert len(calls) == 2
    plan = calls[1]
    assert '--no-remove' in plan and '--no-upgrade' in plan and '-s' in plan
    packages = plan[plan.index('install')+1:]
    assert packages == list(module.COMMON_OS_PACKAGES if docker_ready else module.OS_PACKAGES[version])


@pytest.mark.parametrize('failure', ['compose', 'info', 'service'])
def test_existing_docker_is_preserved(monkeypatch, failure):
    import subprocess
    monkeypatch.setattr(module.shutil, 'which', lambda _: None if failure == 'service' else '/usr/bin/docker')
    def run(args, **kwargs):
        if args[:2] == ['systemctl', 'cat']:
            return subprocess.CompletedProcess(args, 0)
        return subprocess.CompletedProcess(args, int(args[1] == failure))
    monkeypatch.setattr(module.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='中止'):
        module.existing_docker_ready(None)

def test_verify_rejects_wrong_other_os_archive(tmp_path):
    package = dual_package(tmp_path)
    label = package/'apt/bookworm/OS-RELEASE.json'
    module.write_json(label, {'codename': 'trixie', 'architecture': 'arm64'})
    manifest = module.read_json(package/'manifest.json')
    manifest['files']['apt/bookworm/OS-RELEASE.json'] = module.digest(label)
    module.write_json(package/'manifest.json', manifest)
    with pytest.raises(ValueError, match='OS識別情報'):
        module.verify(package)


def test_socket_activated_docker_is_not_started(monkeypatch):
    import subprocess
    monkeypatch.setattr(module.shutil, 'which', lambda _: '/usr/bin/docker')
    def run(args, **kwargs):
        assert args != ['docker', 'info']
        return subprocess.CompletedProcess(args, int(args[-1] == 'docker.service'))
    monkeypatch.setattr(module.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='停止中'):
        module.existing_docker_ready(None)


def test_existing_detector_respects_people_counter_camera_use(fake_bin):
    fake_bin('docker', 'printf "%s\\n" "$*" >> "$FAKE_LOG"; [ "$1" != container ] || echo true')
    run_bash('source desktop/presence-tools/connect-factory-wifi.sh; HUB_MODE=0; detector_start')
    assert fake_bin.log.read_text().splitlines() == ['container inspect --format {{.State.Running}} presence-people-counter']


def test_people_counter_gui_dependency_required_only_for_optional_module(tmp_path):
    package = dual_package(tmp_path)
    manifest = module.verify(package)
    manifest['people_counter_gui'] = True
    module.write_json(package/'manifest.json', manifest)
    with pytest.raises(ValueError, match='GUI依存部品'):
        module.verify(package)
    for version in ('bookworm','trixie'):
        directory = package/'apt'/version
        deb = directory/'python3-tk_1_arm64.deb'
        deb.write_bytes(b'tk')
        with (directory/'Packages').open('a') as out:
            out.write(f'\nPackage: python3-tk\nVersion: 1\nArchitecture: arm64\nFilename: ./{deb.name}\nSHA256: {module.digest(deb)}\n')
        for f in (deb,directory/'Packages'):
            manifest['files'][str(f.relative_to(package))]=module.digest(f)
    module.write_json(package/'manifest.json', manifest)
    assert module.verify(package)['people_counter_gui'] is True
