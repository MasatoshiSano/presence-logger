import base64,importlib.util,json,shutil
from pathlib import Path
import pytest
from scripts.tests.shellhelp import REPO_ROOT
spec=importlib.util.spec_from_file_location('clone_child_root',REPO_ROOT/'scripts/clone-child-root.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

@pytest.fixture
def master(tmp_path):
    r=tmp_path/'master';r.mkdir()
    files={'etc/hostname':'old-child\n','etc/hosts':'127.0.1.1 old-child\n127.0.0.1 localhost\n','etc/shadow':'root:!:1:0:99999:7:::\npi:old:1:0:99999:7:::\n','etc/machine-id':'old-machine','home/pi/id_names_config.json':'{"id_names":{"1":["1","2","3"]}}','home/pi/model_config.json':'{"model_type":"signal_tower"}','home/pi/signal_tower/network.rpk':'mock model','home/pi/signal_tower/labels.txt':'mock labels','home/pi/logs/old.csv':'source log','home/pi/send_logs/old.csv':'source pending','home/pi/images/photo.jpg':'source photo','home/pi/ack.db':'source ledger','home/pi/.ssh/id_ed25519':'source private','home/pi/.local/state/presence-logger/clock-sync.json':'source proof','home/pi/.deploy-backups/old/file':'source backup','etc/NetworkManager/system-connections/old.nmconnection':'old password','usr/bin/python3':'mock interpreter','lib/systemd/system/ssh.service':'mock unit'}
    for unit in module.UNITS:files[f'etc/systemd/system/{unit}.service']='[Service]\nUser=pi\n'
    for name,data in files.items():
        p=r/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(data)
    (r/'etc/ssh').mkdir()
    for package in ('picamera2','cryptography','paho'):(r/'usr/lib/python3/dist-packages'/package).mkdir(parents=True)
    return r,files


def test_two_clones_have_unique_identity_and_no_original_records(master,tmp_path):
    root,files=master; keys=[]; machines=[]
    for n in (1,2):
        clone=tmp_path/f'clone{n}';shutil.copytree(root,clone);name=f'new-child{n}'
        machines.append(module.personalize(clone,REPO_ROOT,name,'10.42.0.1',b'ssh-ed25519 AAAATEST fake',base64.b64encode(b'x'*32), '$6$fixture$hash'))
        assert (clone/'etc/hostname').read_text().strip()==name
        assert (clone/'etc/machine-id').read_text().strip()==machines[-1]
        assert (clone/'home/pi/send_logs').is_dir() and not list((clone/'home/pi/send_logs').iterdir())
        assert not (clone/'home/pi/ack.db').exists()
        assert not (clone/'home/pi/.ssh/id_ed25519').exists()
        assert not (clone/'home/pi/.local/state/presence-logger').exists()
        assert json.loads((clone/'home/pi/id_names_config.json').read_text())['id_names']=={'1':['','','']}
        assert json.loads((clone/'home/pi/send_target_config.json').read_text())['host']=='10.42.0.1'
        assert 'DEVICE_ID='+name in (clone/'etc/systemd/system/child-csv-to-mqtt.service.d/10-clone.conf').read_text()
        assert not list((clone/'etc/NetworkManager/system-connections').iterdir())
        assert (clone/'home/pi/Picamera.py').read_bytes()==(REPO_ROOT/'child/Picamera.py').read_bytes()
        keys.append((clone/'etc/ssh/ssh_host_ed25519_key.pub').read_bytes())
    assert len(set(machines))==2 and len(set(keys))==2
    for rel,data in files.items():assert (root/rel).read_text()==data


def test_nonstandard_or_parent_master_is_rejected(master):
    root,_=master;p=root/'etc/systemd/system/child-csv-to-mqtt.service';p.write_text('Environment=WATCH_DIR=/custom/old')
    with pytest.raises(ValueError,match='カスタム保存場所'):module.validate_master(root)
    p.write_text('[Service]\n');(root/'etc/presence-logger').mkdir();(root/'etc/presence-logger/profiles.yaml').touch()
    with pytest.raises(ValueError,match='親機SD'):module.validate_master(root)


def test_live_root_never_personalized():
    with pytest.raises(ValueError,match='専用rootfs'):module.personalize(Path('/'),REPO_ROOT,'new-child','10.42.0.1',b'k',b'k','$6$hash')
