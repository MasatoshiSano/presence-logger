#!/usr/bin/env python3
"""Personalize a freshly written child clone root filesystem; never operate on live /.
The image source is not modified. Only the explicitly confirmed disposable clone is cleaned.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

CODE = ('Picamera.py','web_server.py','child-csv-to-mqtt.py','index.html','ack_delivery.py','clock_sync.py','hub_identity.py')
UNITS = ('picamera','web_server','child-csv-to-mqtt')
DATA = ('logs','send_logs','outbox','sent','nacked','images','raw_images','.deploy-backups','.presence-update-backups','.local/state/presence-logger','.ssh')


def checked(root, rel):
    path=root/rel
    if not path.parent.resolve().is_relative_to(root):raise ValueError(f'クローンの外を指すパス: {rel}')
    return path


def clear(path):
    if path.is_symlink() or path.is_file():path.unlink()
    elif path.is_dir():shutil.rmtree(path)


def write(root, rel, data, mode=None, owner=None):
    p=checked(root,rel); p.parent.mkdir(parents=True,exist_ok=True)
    if p.is_symlink():p.unlink()
    if p.exists() and not p.is_file():raise ValueError(f'通常ファイルではありません: {rel}')
    old_mode=p.stat().st_mode&0o777 if p.exists() else 0o644
    p.write_bytes(data if isinstance(data,bytes) else data.encode())
    p.chmod(old_mode if mode is None else mode)
    if owner is not None:os.chown(p,*owner)
    return p


def validate_master(root):
    home=checked(root,'home/pi')
    if not home.is_dir() or home.is_symlink() or not home.resolve().is_relative_to(root):raise ValueError('標準の子機ホームがありません')
    if checked(root,'etc/presence-logger/profiles.yaml').exists():raise ValueError('親機SDはマスターにできません')
    if not checked(root,'etc/ssh').is_dir() or checked(root,'etc/ssh').is_symlink():raise ValueError('SSH設定先がありません')
    dhcp=checked(root,'etc/dhcpcd.conf')
    if dhcp.is_file() and re.search(r'^\s*static\s+(?:ip_address|routers)=',dhcp.read_text(),re.M):raise ValueError('固定IP設定のあるマスターは使用できません')
    for rel in ('home/pi/id_names_config.json','etc/hostname','etc/hosts','etc/shadow'):
        p=checked(root,rel)
        if not p.is_file() or p.is_symlink():raise ValueError(f'子機マスターの必須ファイルがありません: {rel}')
    for unit in UNITS:
        service=checked(root,f'etc/systemd/system/{unit}.service')
        if not service.is_file() or service.is_symlink():raise ValueError(f'子機マスターに標準サービスがありません: {unit}')
    if checked(root,'etc/NetworkManager/system-connections').is_symlink() or not checked(root,'etc/NetworkManager/system-connections').is_dir():raise ValueError('NetworkManager の設定先がありません')
    if not checked(root,'usr/bin/python3').exists():raise ValueError('Pythonがありません')
    if not any(checked(root,p).exists() for p in ('lib/systemd/system/ssh.service','usr/lib/systemd/system/ssh.service')):raise ValueError('SSHサーバーがありません')
    # Master must already be a working updated child with the runtime dependencies and model.
    sys_packages=checked(root,'usr/lib/python3/dist-packages')
    for dependency in ('picamera2','cryptography','paho'):
        local=[*root.glob('usr/local/lib/python*/dist-packages/'+dependency),*root.glob('usr/local/lib/python*/site-packages/'+dependency)]
        if not (sys_packages/dependency).exists() and not local:raise ValueError(f'子機マスターに {dependency} がありません')
    model=json.loads((home/'model_config.json').read_text())
    kind=model.get('model_type','object_detection')
    if kind not in ('object_detection','signal_tower'):raise ValueError('マスターのモデル設定が不正です')
    for filename in ('network.rpk','labels.txt'):
        if not checked(root,f'home/pi/{kind}/{filename}').is_file():raise ValueError(f'マスターのモデルファイル不足: {filename}')
    # No custom storage/identity overrides. New clone gets canonical service units.
    for unit in UNITS:
        p=checked(root,f'etc/systemd/system/{unit}.service')
        drop=checked(root,f'etc/systemd/system/{unit}.service.d')
        texts=[p.read_text(errors='replace')]
        if drop.exists():
            if drop.is_symlink():raise ValueError('カスタム設定のリンクは個別確認が必要です')
            for conf in drop.glob('*.conf'):
                if conf.is_symlink():raise ValueError('カスタム設定のリンクは個別確認が必要です')
                texts.append(conf.read_text(errors='replace'))
        for text in texts:
            if re.search(r'EnvironmentFile\s*=|(?:WATCH_DIR|ARCHIVE_DIR|NACKED_DIR|ACK_DB|SEND_TARGET_STATE_PATH|PRESENCE_CLOCK_MARKER)\s*=',text):
                # Standard default directories are supported; other paths may contain source data.
                allowed={'WATCH_DIR':{'/home/pi/send_logs','/home/pi/outbox'},'ARCHIVE_DIR':{'/home/pi/sent'},'NACKED_DIR':{'/home/pi/nacked'},'ACK_DB':{'/home/pi/ack.db'},'SEND_TARGET_STATE_PATH':{'/home/pi/send_target_state.json'},'PRESENCE_CLOCK_MARKER':{'/home/pi/.local/state/presence-logger/clock-sync.json'}}
                if re.search(r'EnvironmentFile\s*=',text):raise ValueError('カスタムEnvironmentFileは個別確認が必要です')
                for key,val in re.findall(r'(WATCH_DIR|ARCHIVE_DIR|NACKED_DIR|ACK_DB|SEND_TARGET_STATE_PATH|PRESENCE_CLOCK_MARKER)\s*=([^\s"\']+)',text):
                    if val not in allowed[key]:raise ValueError(f'カスタム保存場所 {key} はマスター化前に確認してください')
    return home


def personalize(root, repo, hostname, hub, ssh_key, hub_key, password_hash):
    root=root.resolve();repo=repo.resolve()
    if root==Path('/') or not root.is_dir():raise ValueError('クローン専用rootfsを指定してください')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',hostname):raise ValueError('ホスト名が不正です')
    import ipaddress
    ipaddress.IPv4Address(hub)
    if not password_hash.startswith('$6$'):raise ValueError('新しいログインパスワードが未設定です')
    if len(base64.b64decode(hub_key.strip(),validate=True))!=32:raise ValueError('親機の公開鍵が不正です')
    home=validate_master(root)
    if (root/'etc/hostname').read_text().strip().lower()==hostname:raise ValueError('マスターと同じホスト名は使用できません')
    owner=(home.stat().st_uid,home.stat().st_gid)
    # Confirm all code before altering the newly written clone.
    for rel in [*CODE,*(f'systemd/{u}.service' for u in UNITS)]:
        if not (repo/'child'/rel).is_file():raise ValueError(f'アプリファイル不足: {rel}')
    names=json.loads((home/'id_names_config.json').read_text())
    if not isinstance(names.get('id_names'),dict):raise ValueError('局番号設定が不正です')
    # Clone data is disposable; the read-only original image remains untouched.
    for rel in DATA:clear(checked(root,'home/pi/'+rel))
    for pattern in ('ack.db*','send_target_state.json','presence-hub-public.key'):
        for p in home.glob(pattern):clear(p)
    for name in ('logs','send_logs','outbox','sent','nacked','images','raw_images'):
        p=checked(root,'home/pi/'+name);p.mkdir();os.chown(p,*owner)
    write(root,'home/pi/id_names_config.json',json.dumps({'id_names':{str(k):['','',''] for k in names['id_names']}},ensure_ascii=False)+'\n',owner=owner)
    write(root,'home/pi/send_target_config.json',json.dumps({'enabled':False,'host':hub,'port':1883,'topic':'presence/record','username':'','password':'','interval':600,'time_sync_enabled':True,'time_sync_interval':3600})+'\n',owner=owner)
    # The default sender runs continuously; its destination and unique identity are explicit.
    for name in CODE:write(root,'home/pi/'+name,(repo/'child'/name).read_bytes(),owner=owner)
    write(root,'home/pi/presence-hub-public.key',hub_key,0o644,owner)
    ssh_dir=checked(root,'home/pi/.ssh');ssh_dir.mkdir(mode=0o700);os.chown(ssh_dir,*owner)
    write(root,'home/pi/.ssh/authorized_keys',ssh_key.strip()+b'\n',0o600,owner)
    for unit in UNITS:
        clear(checked(root,f'etc/systemd/system/{unit}.service.d'))
        write(root,f'etc/systemd/system/{unit}.service',(repo/'child/systemd'/f'{unit}.service').read_bytes(),0o644)
        env=f'[Service]\nEnvironment=DEVICE_ID={hostname}\n'
        if unit=='child-csv-to-mqtt':env+=f'Environment=MQTT_HOST={hub}\nEnvironment=WATCH_DIR=/home/pi/send_logs\nEnvironment=ARCHIVE_DIR=/home/pi/sent\nEnvironment=NACKED_DIR=/home/pi/nacked\nEnvironment=ACK_DB=/home/pi/ack.db\n'
        write(root,f'etc/systemd/system/{unit}.service.d/10-clone.conf',env,0o644)
        link=checked(root,f'etc/systemd/system/multi-user.target.wants/{unit}.service');link.parent.mkdir(parents=True,exist_ok=True);clear(link);link.symlink_to('../'+unit+'.service')
    # Remove cloned Wi-Fi credentials. The caller configures only the selected parent AP.
    nm=checked(root,'etc/NetworkManager/system-connections')
    if nm.is_symlink():raise ValueError('NetworkManager設定先がリンクです')
    for p in nm.iterdir():clear(p)
    write(root,'etc/hostname',hostname+'\n')
    hosts=checked(root,'etc/hosts').read_text().splitlines();hosts=[line for line in hosts if not re.match(r'^127\.0\.1\.1\s',line)];hosts.append('127.0.1.1\t'+hostname)
    write(root,'etc/hosts','\n'.join(hosts)+'\n')
    machine=uuid.uuid4().hex;write(root,'etc/machine-id',machine+'\n')
    dbus=checked(root,'var/lib/dbus/machine-id');dbus.parent.mkdir(parents=True,exist_ok=True);clear(dbus);dbus.symlink_to('../../../etc/machine-id')
    shadow=checked(root,'etc/shadow');lines=shadow.read_text().splitlines();found=False
    for i,line in enumerate(lines):
        fields=line.split(':')
        if fields[0]=='pi':fields[1]=password_hash;lines[i]=':'.join(fields);found=True
    if not found:raise ValueError('piユーザーがマスターにありません')
    write(root,'etc/shadow','\n'.join(lines)+'\n')
    clear(checked(root,'etc/shadow-'))
    avahi=checked(root,'etc/avahi/avahi-daemon.conf')
    if avahi.is_file():
        text=avahi.read_text();write(root,'etc/avahi/avahi-daemon.conf',re.sub(r'^\s*host-name\s*=.*$',f'host-name={hostname}',text,flags=re.M))
    ssh=checked(root,'etc/ssh')
    if ssh.is_symlink():raise ValueError('SSH設定先がリンクです')
    for p in ssh.glob('ssh_host_*_key*'):clear(p)
    for kind in ('ed25519','ecdsa','rsa'):
        subprocess.run(['ssh-keygen','-q','-t',kind,'-N','','-f',str(ssh/f'ssh_host_{kind}_key')],check=True)
    link=checked(root,'etc/systemd/system/multi-user.target.wants/ssh.service');link.parent.mkdir(parents=True,exist_ok=True);clear(link);link.symlink_to('/lib/systemd/system/ssh.service')
    # Ensure any state left by a cloned cloud-init instance cannot revert the identity.
    for rel in ('var/lib/cloud','var/lib/NetworkManager/secret_key','var/lib/NetworkManager/seen-bssids','var/lib/NetworkManager/timestamps'):
        clear(checked(root,rel))
    write(root,'etc/cloud/cloud-init.disabled','')
    # Independently reread the new identity, source code and application data on disk.
    if (root/'etc/hostname').read_text().strip()!=hostname or (root/'etc/machine-id').read_text().strip()!=machine:
        raise ValueError('クローン識別情報の読み戻しに失敗しました')
    for name in CODE:
        if (home/name).read_bytes()!=(repo/'child'/name).read_bytes():raise ValueError('プログラムの照合に失敗しました')
    for name in ('logs','send_logs','outbox','sent','nacked','images','raw_images'):
        if any((home/name).iterdir()):raise ValueError('古い記録が残っています')
    if any(home.glob('ack.db*')) or (home/'send_target_state.json').exists():raise ValueError('古い配送台帳が残っています')
    if any(any(v) for v in json.loads((home/'id_names_config.json').read_text())['id_names'].values()):raise ValueError('古い設備番号が残っています')
    if (home/'presence-hub-public.key').read_bytes()!=hub_key or (home/'.ssh/authorized_keys').read_bytes()!=ssh_key.strip()+b'\n':raise ValueError('公開鍵の読み戻しに失敗しました')
    return machine


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--repo',type=Path,required=True);p.add_argument('--hostname',required=True);p.add_argument('--hub',required=True);p.add_argument('--ssh-key',type=Path,required=True);p.add_argument('--hub-key',type=Path,required=True);args=p.parse_args()
    import sys
    if not os.path.ismount(args.root) or args.root.resolve()==Path('/'):raise SystemExit('マウント済みの新規クローンのみ操作できます')
    machine=personalize(args.root,args.repo,args.hostname,args.hub,args.ssh_key.read_bytes(),args.hub_key.read_bytes(),sys.stdin.read().strip())
    print('子機の識別情報とアプリを新規設定しました')

if __name__=='__main__':main()
