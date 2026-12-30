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
    calls=fake_bin.log.read_text().splitlines(); assert calls==['start presence-detector',f'compose --project-directory {repo} -f {repo}/docker-compose.yml up -d --no-build --pull never --no-deps detector']
