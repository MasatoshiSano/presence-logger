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


def fake_people_addon(tmp_path):
    import shutil
    p = tmp_path/'addon';p.mkdir()
    repo = tmp_path/'hub';repo.mkdir()
    core = {}
    for name in module.ADDON_CORE_FILES:
        dest=repo/name; dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(REPO_ROOT/name,dest)
        core[name]=module.digest(dest)
    for name in module.ADDON_MODULE_FILES:
        dest=p/'module'/name;dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(REPO_ROOT/name,dest)
    for version in module.OS_PACKAGES:
        archive=p/'apt'/version
        make_apt_archive(archive,version)
        deb=archive/'python3-tk_1_arm64.deb';deb.write_bytes(b'tk')
        with (archive/'Packages').open('a') as out:
            out.write(f'\nPackage: python3-tk\nVersion: 1\nArchitecture: arm64\nFilename: ./{deb.name}\nSHA256: {module.digest(deb)}\n')
    tool=tmp_path/'desktop/presence-tools/connect-factory-wifi.sh';tool.parent.mkdir(parents=True)
    shutil.copy2(repo/'desktop/presence-tools/connect-factory-wifi.sh',tool)
    (p/'images.tar').write_bytes(b'fake image archive')
    files={str(f.relative_to(p)):module.digest(f) for f in p.rglob('*') if f.is_file()}
    manifest={'format':1,'kind':module.ADDON_KIND,'architecture':'arm64','roles':[module.ADDON_KIND],
              'images':[{'tag':module.ADDON_IMAGE,'id':'sha256:'+'a'*64,'architecture':'arm64'}],
              'core':core,'offline_os':True,'people_counter_gui':True,'os_versions':list(module.OS_PACKAGES),'files':files}
    module.write_json(p/'manifest.json',manifest)
    return p,repo,manifest


def mock_addon_docker(monkeypatch, manifest, repo, *, installed=False, wrong_bridge=False, wrong_project=False, stopped_image=None):
    import subprocess
    state={'installed':installed,'calls':[]}
    expected={Path(name).name:sha for name,sha in manifest['core'].items() if name.startswith('services/bridge/src/')}
    def docker(*args,capture=False):
        state['calls'].append(args)
        if args[:2]==('container','inspect') and args[-1]=='presence-bridge':
            return json.dumps({'com.docker.compose.project':'other' if wrong_project else 'presence-logger','com.docker.compose.project.working_dir':str(repo)})
        if args[:2]==('container','ls'):
            return 'presence-people-counter\n' if stopped_image else ''
        if args[:2]==('container','inspect') and args[-1]=='presence-people-counter':
            return 'false '+stopped_image
        if args[:2]==('image','ls'):
            return (module.ADDON_IMAGE+'\n') if state['installed'] else ''
        if args[:2]==('exec','presence-bridge'):
            return json.dumps({} if wrong_bridge else expected)
        if args[:2]==('image','load'):
            state['installed']=True
            return ''
        raise AssertionError(args)
    def subprocess_run(args,**kwargs):
        if args[:3]==['docker','container','inspect']:
            return subprocess.CompletedProcess(args,1,stdout='',stderr='')
        if args[:3]==['docker','image','inspect']:
            return subprocess.CompletedProcess(args,0 if state['installed'] else 1,
                                               stdout=manifest['images'][0]['id']+'\n' if state['installed'] else '',stderr='')
        if args[0]=='desktop-file-validate':return subprocess.CompletedProcess(args,0)
        raise AssertionError(args)
    monkeypatch.setattr(module,'current_os',lambda:'trixie')
    monkeypatch.setattr(module,'docker',docker)
    monkeypatch.setattr(module,'inspect_image',lambda tag:manifest['images'][0])
    monkeypatch.setattr(module.subprocess,'run',subprocess_run)
    return state


def test_people_addon_install_and_reinstall_preserves_parent(tmp_path,monkeypatch):
    p,repo,manifest=fake_people_addon(tmp_path);desktop=tmp_path/'desktop'
    kept={repo/'site.env':b'existing-site',repo/'.kit/secrets.env':b'existing-secret',
          repo/'.kit/people-counter.json':b'old camera settings',repo/'data/records.db':b'unsent rows',
          repo/'fleet/children.conf':b'existing children'}
    for f,data in kept.items():f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(data)
    state=mock_addon_docker(monkeypatch,manifest,repo)
    module.install_people_addon(p,repo,desktop=desktop)
    module.install_people_addon(p,repo,desktop=desktop)
    assert sum(call[:2]==('image','load') for call in state['calls'])==1
    for f,data in kept.items():assert f.read_bytes()==data
    assert (desktop/module.ADDON_LAUNCHER).is_file()
    assert str(repo) in (desktop/module.ADDON_LAUNCHER).read_text()
    for version in module.OS_PACKAGES:
        assert module.verify_apt_archive(repo/'.kit/portable-people-gui'/version/'apt',version,gui_only=True)
    assert all((repo/name).is_file() for name in module.ADDON_MODULE_FILES)


def test_people_addon_old_parent_rejected_without_modification(tmp_path,monkeypatch):
    p,repo,manifest=fake_people_addon(tmp_path);desktop=tmp_path/'desktop'
    state=mock_addon_docker(monkeypatch,manifest,repo,wrong_bridge=True)
    with pytest.raises(ValueError,match='稼働中のBridge'):
        module.install_people_addon(p,repo,desktop=desktop)
    assert not (desktop/module.ADDON_LAUNCHER).exists()
    assert not state['installed']
    (repo/'docker-compose.yml').write_text('old parent')
    with pytest.raises(ValueError,match='基盤ファイル不一致'):
        module.install_people_addon(p,repo,desktop=desktop)
    assert (repo/'docker-compose.yml').read_text()=='old parent'


def test_people_addon_refuses_existing_custom_module(tmp_path,monkeypatch):
    p,repo,manifest=fake_people_addon(tmp_path);desktop=tmp_path/'desktop'
    state=mock_addon_docker(monkeypatch,manifest,repo)
    f=repo/module.ADDON_MODULE_FILES[0];f.parent.mkdir(parents=True,exist_ok=True);f.write_text('custom')
    with pytest.raises(ValueError,match='既存モジュール'):
        module.install_people_addon(p,repo,desktop=desktop)
    assert f.read_text()=='custom'
    assert not state['installed']


def test_people_addon_prepares_only_tkinter(tmp_path,monkeypatch):
    import subprocess
    p,repo,manifest=fake_people_addon(tmp_path)
    monkeypatch.setattr(module,'current_os',lambda:'bookworm')
    monkeypatch.setattr(module.os,'geteuid',lambda:0)
    monkeypatch.setattr(module,'existing_docker_ready',lambda user:True)
    calls=[]
    def run(args,**kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args,0,stdout='',stderr='')
    monkeypatch.setattr(module.subprocess,'run',run)
    module.prepare_os(p,check_only=True)
    assert len(calls)==2 and calls[-1][calls[-1].index('install')+1:]==['python3-tk']
    assert '--no-upgrade' in calls[-1]


@pytest.mark.parametrize('condition', ['other-project','old-desktop','old-stopped-image'])
def test_people_addon_refuses_wrong_runtime_or_desktop(tmp_path,monkeypatch,condition):
    p,repo,manifest=fake_people_addon(tmp_path);desktop=tmp_path/'desktop'
    state=mock_addon_docker(monkeypatch,manifest,repo,wrong_project=condition=='other-project',
                           stopped_image='sha256:'+'b'*64 if condition=='old-stopped-image' else None)
    if condition=='old-desktop':
        (desktop/'presence-tools/connect-factory-wifi.sh').write_text('old tool')
    with pytest.raises(ValueError):
        module.install_people_addon(p,repo,desktop=desktop)
    assert not state['installed']
    assert not (desktop/module.ADDON_LAUNCHER).exists()


def test_people_gui_cached_archive_rejects_unrecognized_file(tmp_path):
    import shutil
    package,repo,manifest=fake_people_addon(tmp_path)
    for version in module.OS_PACKAGES:
        target=repo/'.kit/portable-people-gui'/version/'apt'
        shutil.copytree(package/'apt'/version,target)
    (repo/'.kit/portable-people-gui/bookworm/apt/private.txt').write_text('private data')
    stage=tmp_path/'stage';stage.mkdir()
    with pytest.raises(ValueError,match='想定外'):
        module.copy_gui_dependencies(repo,stage)
    assert not list(stage.rglob('private.txt'))
