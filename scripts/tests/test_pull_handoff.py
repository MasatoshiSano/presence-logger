import importlib.util,json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import pytest

ROOT=Path(__file__).resolve().parents[2]

def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/'scripts'/f'{name}.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

def request(policy='keep',confirmed=False):
    return dict(id='3'*32,source_name='parent-a',source_key_hash='a'*64,dest_name='parent-b',
                dest_key_hash='b'*64,child='child1.local',target_host='parent-b.local',
                data_policy=policy,discard_confirmed=confirmed)

def test_requires_discard_confirmation_and_no_mutated_request(tmp_path,monkeypatch):
    mod=load('handoff-parent')
    monkeypatch.setattr(mod,'STATE',tmp_path)
    monkeypatch.setattr(mod,'identity',lambda:{'name':'parent-a','key_hash':'a'*64})
    monkeypatch.setattr(mod,'entries',lambda:['child1.local'])
    started=[]
    monkeypatch.setattr(mod.subprocess,'Popen',lambda *a,**kw:started.append(a))
    with pytest.raises(ValueError):
        mod.pull_start(request('discard'))
    req=request('discard',True)
    assert mod.pull_start(req)['phase']=='queued'
    assert len(started)==1
    with pytest.raises(RuntimeError):
        mod.pull_start(dict(req,data_policy='keep'))
    folder=mod.pull_folder(req)
    assert mod.pull_cancel(req)['result']['phase']=='cancelled_before_start'
    assert mod.pull_start(req)['phase']=='finished'
    assert len(started)==1

def test_discard_only_archived_generation_and_replay(tmp_path,monkeypatch):
    mod=load('handoff-child')
    home=tmp_path/'pi';home.mkdir()
    root=home/'.presence-handoff';root.mkdir()
    monkeypatch.setattr(mod,'HOME',home);monkeypatch.setattr(mod,'ROOT',root)
    monkeypatch.setattr(mod,'prop',lambda *a:'active')
    monkeypatch.setattr(mod,'active_wifi',lambda:{'uuid':'new-wifi'})
    import base64
    key=base64.b64encode(b'a'*32).decode()
    (home/mod.KEY).write_text(key)
    tx=root/('3'*32);tx.mkdir()
    state=dict(id=tx.name,phase='committed',services_active=False,data_policy='discard',
               dest_key_hash=mod.hash_key(key),discard_status='pending')
    mod.write(root/'active.json',state)
    mod.write(tx/'request.json',dict(id=tx.name,wifi_uuid='new-wifi',discard_confirmed=True))
    for group,folder,name in (('queue','send_logs','T1_old.csv'),('records','logs','log_old.csv')):
        p=tx/'old'/group/folder;p.mkdir(parents=True);(p/name).write_text('old')
    (tx/'pending.json').write_text('old payload')
    mod.capture_discard_manifest(tx)
    (home/'send_logs').mkdir();(home/'send_logs/new.csv').write_text('new')
    (home/'id_names_config.json').write_text('settings')
    previous=root/('4'*32);previous.mkdir();(previous/'old.csv').write_text('previous')
    confirmation=dict(id=tx.name,dest_key_hash=state['dest_key_hash'])
    with pytest.raises(RuntimeError):
        mod.discard_old(tx,dict(confirmation,dest_key_hash='wrong'))
    assert (tx/'old/queue/send_logs/T1_old.csv').exists()
    (tx/'old/queue/send_logs/T1_old.csv').unlink()  # Interrupted cleanup before the retry.
    assert mod.discard_old(tx,confirmation)['discard_status']=='done'
    assert not (tx/'old/queue').exists() and not (tx/'old/records').exists()
    assert not (tx/'pending.json').exists()
    assert (home/'send_logs/new.csv').read_text()=='new'
    assert (home/'id_names_config.json').read_text()=='settings'
    assert (previous/'old.csv').exists()
    assert mod.discard_old(tx,confirmation)['discard_status']=='done'
    assert (home/'send_logs/new.csv').exists()

def test_offline_desktop_launcher_uses_its_own_location(tmp_path,monkeypatch):
    import shlex
    folder=tmp_path/'USB 日本語 フォルダ';folder.mkdir()
    launcher=folder/'オフライン導入.desktop'
    launcher.write_text((ROOT/'portable/オフライン導入.desktop').read_text())
    script=folder/'SETUP-OFFLINE.sh';script.write_text('exit 1')
    (folder/'install.py').touch();(folder/'manifest.json').write_text('{}')
    fake=tmp_path/'lxterminal';log=tmp_path/'args'
    fake.write_text('#!/usr/bin/python3\nimport json,os,sys;open(os.environ["CAPTURE"],"w").write(json.dumps(sys.argv[1:]))\n');fake.chmod(0o755)
    monkeypatch.setenv('PATH',str(tmp_path)+':/usr/bin:/bin');monkeypatch.setenv('CAPTURE',str(log))
    command=next(x[5:] for x in launcher.read_text().splitlines() if x.startswith('Exec='))
    argv=[launcher.as_uri() if x=='%k' else x for x in shlex.split(command)]
    subprocess.run(argv,check=True)
    args=json.loads(log.read_text())
    assert shlex.split(args[args.index('-e')+1])==['bash',str(script)]
    # Some GIO implementations do not supply %k; a folder launch still works.
    subprocess.run(argv[:-1],cwd=folder,check=True)
    args=json.loads(log.read_text())
    assert shlex.split(args[args.index('-e')+1])==['bash',str(script)]
    picker=tmp_path/'zenity'
    picker.write_text('#!/usr/bin/python3\nimport os;print(os.environ["PACKAGE_FOLDER"])\n')
    picker.chmod(0o755)
    monkeypatch.setenv('PACKAGE_FOLDER',str(folder))
    monkeypatch.delenv('GIO_LAUNCHED_DESKTOP_FILE',raising=False)
    subprocess.run(argv[:-1],cwd=tmp_path,check=True)
    args=json.loads(log.read_text())
    assert shlex.split(args[args.index('-e')+1])==['bash',str(script)]


def test_direct_script_click_opens_terminal_before_installing(tmp_path,monkeypatch):
    import shlex
    folder=tmp_path/'USB 日本語 フォルダ';folder.mkdir()
    script=folder/'SETUP-OFFLINE.sh'
    script.write_text((ROOT/'portable/SETUP-OFFLINE.sh').read_text())
    fake=tmp_path/'lxterminal';log=tmp_path/'direct-args'
    fake.write_text('#!/usr/bin/python3\nimport json,os,sys;open(os.environ["CAPTURE"],"w").write(json.dumps(sys.argv[1:]))\n')
    fake.chmod(0o755)
    monkeypatch.setenv('DISPLAY',':99')
    monkeypatch.setenv('PATH',str(tmp_path)+':/usr/bin:/bin')
    monkeypatch.setenv('CAPTURE',str(log))
    subprocess.run(['bash',str(script)],input='',text=True,capture_output=True,check=True)
    args=json.loads(log.read_text())
    assert shlex.split(args[args.index('-e')+1])==['bash',str(script)]


def test_discard_rejects_unknown_nonrecord_before_moving(tmp_path,monkeypatch):
    mod=load('handoff-child')
    monkeypatch.setattr(mod,'HOME',tmp_path)
    (tmp_path/'images').mkdir()
    p=tmp_path/'images'/'other-app.txt';p.write_text('private document')
    with pytest.raises(RuntimeError,match='標準外'):
        mod.verify_discard_source()
    assert p.read_text()=='private document'


def test_old_ui_resume_does_not_start_new_transfer_after_concurrent_rollback(tmp_path,monkeypatch):
    mod=load('handoff-parent')
    monkeypatch.setattr(mod,'STATE',tmp_path)
    tid='2'*32
    path=tmp_path/tid/'source.json'
    mod.save(path,{'id':tid,'data_policy':'discard','result':{'phase':'rolledback'}})
    monkeypatch.setattr(mod,'transfer',lambda *a,**kw:pytest.fail('stale UI began another transfer'))
    assert mod.resume_outgoing(path,tid)=={'phase':'rolledback'}


def test_discard_rejects_unrelated_csv_in_outbox(tmp_path,monkeypatch):
    mod=load('handoff-child')
    monkeypatch.setattr(mod,'HOME',tmp_path)
    (tmp_path/'outbox').mkdir()
    p=tmp_path/'outbox'/'accounts.csv';p.write_text('unrelated data')
    with pytest.raises(RuntimeError,match='標準外'):
        mod.verify_discard_source()
    assert p.read_text()=='unrelated data'
