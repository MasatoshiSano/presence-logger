#!/usr/bin/python3
"""Transfer an enrolled child between authenticated parent hosts."""
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import uuid

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fleet_ui.migrate import load_ap_join, read_pubkey, nm_join_keyfile, psk_valid
from fleet_ui.send_target import load_ap_gw_ip

STATE = Path.home()/'.local/state/presence-logger/handoffs'
FLEET = REPO/'fleet/children.conf'
AGENT = '/home/pi/.presence-handoff/agent.py'
PEER = '/home/pi/projects/presence-logger/scripts/handoff-parent.py'
HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}\Z')
TERMINAL = {'committed', 'rolledback', 'recovery_required'}


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data.encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False))


def read(path):
    return json.loads(path.read_text())


def valid_host(host):
    if not HOST.fullmatch(host):
        raise ValueError('ホスト名が不正です')
    return host


def short(host):
    return host.removesuffix('.local')


def digest(key):
    raw = base64.b64decode(key, validate=True)
    if len(raw) != 32:
        raise ValueError('親機公開鍵が不正です')
    return hashlib.sha256(raw).hexdigest()


def ssh_key(key):
    parts = key.split()
    if len(parts) < 2 or parts[0] != 'ssh-ed25519':
        raise ValueError('SSH公開鍵がありません')
    base64.b64decode(parts[1], validate=True)
    return ' '.join(parts[:2])


def run(args, payload=None, timeout=60):
    result = subprocess.run(args, input=None if payload is None else json.dumps(payload),
                            capture_output=True, text=True, timeout=timeout, env=dict(os.environ,LC_ALL="C"))
    if result.returncode:
        # Remote stderr may contain configuration or network credentials.
        raise RuntimeError(f'通信または処理に失敗しました ({args[0]}, 終了値 {result.returncode})')
    return result.stdout.strip()


def ssh(host, args, payload=None, known=None, alias=None, timeout=60):
    cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ConnectTimeout=5']
    if known:
        cmd += ['-o', f'UserKnownHostsFile={known}', '-o', f'HostKeyAlias={alias}']
    return run(cmd+['--', 'pi@'+valid_host(host), shlex.join(args)], payload, timeout)


def peer(host, op, payload=None, timeout=60):
    return json.loads(ssh(host, ['/usr/bin/python3', PEER, op], payload, timeout=timeout))


def child(host, op, tid, payload=None, **kwargs):
    output = ssh(host, ['/usr/bin/python3', AGENT, op, tid], payload, **kwargs)
    return json.loads(output) if op in ('status', 'pending') else output


def entries():
    if not FLEET.exists():
        return []
    return [line.split('#',1)[0].strip() for line in FLEET.read_text().splitlines()
            if line.split('#',1)[0].strip()]


def inventory(name, add):
    with (STATE/'inventory.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = FLEET.read_text() if FLEET.exists() else ''
        rows = original.splitlines(keepends=True)
        matches = [r for r in rows if short(r.split('#',1)[0].strip()) == name]
        if add and not matches:
            atomic(FLEET, original.rstrip('\n')+'\n'+name+'.local\n')
        elif not add and matches:
            atomic(FLEET, ''.join(r for r in rows if r not in matches))
        return any(short(x) == name for x in entries()) == add


def offer():
    ssid, psk = load_ap_join(REPO)
    gw = load_ap_gw_ip(REPO)
    key = Path('/var/lib/presence-logger/presence-hub-public.key').read_text().strip()
    digest(key)
    if not ssid or not psk_valid(psk):
        raise RuntimeError('親機AP設定を確認してください')
    addresses = json.loads(run(['ip','-j','address','show']))
    ap = next((a['ifname'] for a in addresses for v in a.get('addr_info',[]) if v.get('local')==gw),None)
    if not ap:
        raise RuntimeError('親機APが稼働していません')
    route_probe = "import json,os;from pathlib import Path;from services.bridge.src.record import record_tables;from services.bridge.src.config import load_profiles_config; p=load_profiles_config(Path(os.environ.get('PROFILES_YAML','/etc/presence-logger/profiles.yaml')))['profiles']; print(json.dumps(sorted(set.intersection(*(set(record_tables(v)) for v in p.values()))) if p else []))"
    tables=json.loads(run(['docker','exec','presence-bridge','python','-c',route_probe]))
    return dict(name=socket.gethostname(), ssid=ssid, psk=psk, gw=gw, key=key,
                ssh_key=ssh_key(read_pubkey()), ap=ap, children=entries(), tables=tables)


BOOTSTRAP = """import fcntl,json,os,pathlib,subprocess,sys,tempfile
r=json.load(sys.stdin); base=pathlib.Path('/home/pi/.presence-handoff');base.mkdir(mode=0o700,exist_ok=True)
def put(p,data):
    fd,t=tempfile.mkstemp(dir=p.parent)
    with os.fdopen(fd,'w') as f:f.write(data);f.flush();os.fsync(f.fileno())
    os.replace(t,p)
    fd=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
with (base/'lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    a=base/'active.json'
    if a.exists() and json.loads(a.read_text())['phase'] not in ('committed','rolledback'):raise RuntimeError('active')
    req=r['request'];tx=base/req['id'];tx.mkdir(mode=0o700)
    put(base/'agent.py',r['code']);put(tx/'request.json',json.dumps(req))
subprocess.run(['sudo','-n','systemd-run','--unit=presence-handoff-'+req['id'],'--collect','--uid=pi','--property=WorkingDirectory=/home/pi','/usr/bin/python3',str(base/'agent.py'),'run',req['id']],check=True)
"""


CANCEL_UNSTARTED = """import fcntl,json,os,pathlib,sys,tempfile
base=pathlib.Path('/home/pi/.presence-handoff');base.mkdir(mode=0o700,exist_ok=True)
tid=sys.argv[1];tx=base/tid
with (base/'lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    active=base/'active.json'
    if active.exists():
        a=json.loads(active.read_text())
        if a['id']==tid or a['phase'] not in ('committed','rolledback'):
            raise RuntimeError('transaction started or another transaction active')
    tx.mkdir(mode=0o700,exist_ok=True)
    with (tx/'abort').open('w') as f:f.write('cancelled before start');f.flush();os.fsync(f.fileno())
    request=tx/'request.json'
    if request.exists():
        data=json.loads(request.read_text());data.pop('wifi_file',None)
        fd,t=tempfile.mkstemp(dir=tx)
        with os.fdopen(fd,'w') as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
        os.replace(t,request)
    fd=os.open(tx,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
    fd=os.open(base,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
    print('CANCELLED')
"""


def await_status(host, tid, phases, seconds, **kwargs):
    deadline = time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:
            result = child(host,'status',tid,**kwargs)
            if result['phase'] in phases or result['phase'] in TERMINAL:
                return result
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    raise TimeoutError('子機から状態確認が届きません。移管の再確認を実行してください')


def check_status(result, tx):
    if result.get('current_id') != tx['id']:
        raise RuntimeError('子機には別の移管履歴があります。所属を再確認してください')
    for key in ('id','child','source','dest','source_key_hash','dest_key_hash'):
        if result.get(key)!=tx[key]:
            raise RuntimeError('子機の移管IDまたは親機の識別情報が不一致です')


def locate(own, mac):
    neighbors=json.loads(run(['ip','-j','neigh','show','dev',own['ap']]))
    candidates=[]
    for entry in neighbors:
        addr=entry.get('dst','')
        if entry.get('lladdr','').lower()!=mac.lower():
            continue
        try:
            if ipaddress.ip_address(addr) in ipaddress.ip_network(own['gw']+'/24',strict=False):
                candidates.append(addr)
        except ValueError:
            pass
    return list(dict.fromkeys(candidates))


def accept(tx):
    # Serialize incoming registration against an outgoing handoff from this parent.
    with (STATE/'source.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return accept_locked(tx)


def accept_locked(tx):
    own=offer()
    if own['name']!=tx['dest'] or digest(own['key'])!=tx['dest_key_hash']:
        raise RuntimeError('新親機が移管先と一致しません')
    tid=uuid.UUID(hex=tx['id']).hex
    name=valid_host(tx['child'])
    folder=STATE/tid;folder.mkdir(mode=0o700,exist_ok=True)
    known=folder/'child-known-hosts'
    alias=name+'.local'
    key=ssh_key(tx['child_host_key'])
    # Refuse conflicting saved keys before allowing an association change.
    default=Path.home()/'.ssh/known_hosts'
    if default.exists():
        result=subprocess.run(['ssh-keygen','-F',alias,'-f',str(default)],capture_output=True,text=True)
        for line in result.stdout.splitlines():
            if not line.startswith('#') and ' '.join(line.split()[1:3])!=key:
                raise RuntimeError('登録済み子機SSH鍵と競合しています')
    atomic(known,alias+' '+key+'\n')
    kwargs=dict(known=known,alias=alias,timeout=12)
    deadline=time.monotonic()+100
    while time.monotonic()<deadline:
        for addr in locate(own,tx['mac']):
            try:
                status=child(addr,'status',tid,**kwargs)
            except (RuntimeError,subprocess.TimeoutExpired):
                continue
            check_status(status,tx)
            if status['phase']=='verified':
                child(addr,'confirm',tid,{'id':tid,'dest_key_hash':tx['dest_key_hash']},**kwargs)
                status=await_status(addr,tid,{'committed'},40,**kwargs)
                check_status(status,tx)
            if status['phase']=='committed':
                # The durable child commit is authoritative even if app startup is still pending.
                until=time.monotonic()+15
                while 'services_active' not in status and time.monotonic()<until:
                    time.sleep(1)
                    status=child(addr,'status',tid,**kwargs)
                    check_status(status,tx)
                if not inventory(name,True):
                    raise RuntimeError('新親機の子機一覧を保存できません')
                if default.exists():
                    current=default.read_text()
                else:
                    current=''
                line=alias+' '+key
                if line not in current.splitlines():
                    atomic(default,current.rstrip('\n')+'\n'+line+'\n')
                receipt=dict(status,registered=True)
                save(folder/'receipt.json',receipt)
                return receipt
            if status['phase'] in ('rolledback','recovery_required'):
                return status
        time.sleep(1)
    raise TimeoutError('新親機上で子機を確認できません。再確認が必要です')


def finish(path, tx):
    try:
        reply=peer(tx['target_host'],'accept',tx,timeout=170)
    except (RuntimeError, TimeoutError, subprocess.TimeoutExpired):
        try:
            reply=child(tx.get('source_host',tx['child']+'.local'),'status',tx['id'],timeout=8)
            check_status(reply,tx)
            if reply['phase']!='rolledback':
                raise RuntimeError('旧親への復帰も確認できません')
        except Exception:
            raise RuntimeError('移管結果が未確認です。同じ子機・移管先を選択して再確認してください') from None
    check_status(reply,tx)
    if reply['phase']=='committed' and reply.get('registered'):
        if not inventory(short(tx.get('source_host',tx['child'])),False):
            raise RuntimeError('旧親機の子機一覧を更新できません')
        tx['result']=reply;save(path,tx)
        peers=STATE/'parents.json'
        known=read(peers) if peers.exists() else []
        if tx['target_host'] not in known:
            save(peers,sorted([*known,tx['target_host']]))
        print('移管確定。新親機の子機一覧に登録しました。')
        print('新親機でのアプリ稼働:', '正常' if reply.get('services_active') else '要確認')
        receipt=tx['receipt']
        print(f"旧親機の受領済み {len(receipt['received'])} 件、送信保留 {len(receipt['held'])} 件。未検証の行等 {receipt['held_count']} 件も子機の移管履歴に保存しました。")
    elif reply['phase']=='rolledback':
        tx['result']=reply;save(path,tx)
        print('旧親機に復帰しました。子機サービス:', '正常' if reply.get('services_active') else '要確認')
    else:
        print('移管未確定。旧親機の登録を保持しています。')
    return reply


def transfer(host,target):
    valid_host(host);valid_host(target)
    for path in sorted(STATE.glob('*/source.json')):
        tx=read(path)
        if tx.get('source_host',tx['child'])==host and 'result' not in tx:
            if tx['target_host']!=target:
                raise RuntimeError('前回の移管先を指定して再確認してください')
            try:
                status=child(host,'status',tx['id'],timeout=8)
                check_status(status,tx)
            except (RuntimeError, subprocess.TimeoutExpired):
                status={}
            if status.get('phase')=='rolledback':
                tx['result']=status;save(path,tx)
                print('前回の移管は旧親機に復帰済みです。再度選択してください。')
                return status
            if 'receipt' not in tx:
                # A lost initial SSH request may never have started the child worker.
                # The child lock and cancellation marker prevent a delayed worker
                # from making changes after the source abandons this transaction.
                current_key=ssh_key(ssh(host,['cat','/etc/ssh/ssh_host_ed25519_key.pub'],timeout=8))
                if current_key!=tx['child_host_key']:
                    raise RuntimeError('子機のSSH鍵が不一致です')
                if ssh(host,['/usr/bin/python3','-c',CANCEL_UNSTARTED,tx['id']],timeout=8)!='CANCELLED':
                    raise RuntimeError('前回の移管準備を取り消せません')
                tx['result']={'phase':'cancelled_before_start'}
                save(path,tx)
                print('前回の未着手の移管を取り消しました。再度選択してください。')
                return tx['result']
            if status.get('phase')=='prepared':
                child(host,'proceed',tx['id'],tx['receipt'])
            return finish(path,tx)
    src=offer();dst=peer(target,'offer')
    if src['key']==dst['key'] or src['ssid']==dst['ssid']:
        raise RuntimeError('別の親機を選んでください')
    name=ssh(host,['hostname'])
    if name!=short(host):
        raise RuntimeError('選択した子機のホスト名が一致しません')
    if any(short(x)==name for x in dst['children']):
        raise RuntimeError('移動先に同じ名前の子機があります')
    key=ssh_key(ssh(host,['cat','/etc/ssh/ssh_host_ed25519_key.pub']))
    tid=uuid.uuid4().hex
    network_uuid=str(uuid.uuid4())
    wifi=nm_join_keyfile(dst['ssid'],dst['psk'])
    wifi=re.sub(r'^uuid=.*$', 'uuid='+network_uuid,wifi,flags=re.M)
    wifi=wifi.replace('id=presence-hub-join','id=presence-handoff-'+tid).replace('autoconnect=true','autoconnect=false')
    request=dict(id=tid,child=name,source={k:v for k,v in src.items() if k!='psk'},
                 dest={k:v for k,v in dst.items() if k!='psk'},wifi_uuid=network_uuid,wifi_file=wifi)
    tx=dict(id=tid,child=name,source=src['name'],dest=dst['name'],
            source_key_hash=digest(src['key']),dest_key_hash=digest(dst['key']),
            child_host_key=key,target_host=target,source_host=host)
    path=STATE/tid/'source.json'
    save(path,tx)
    try:
        ssh(host,['/usr/bin/python3','-c',BOOTSTRAP],
            dict(code=(REPO/'scripts/handoff-child.py').read_text(),request=request))
        prepared=await_status(host,tid,{'prepared'},45,timeout=10)
        check_status(prepared,tx)
        if prepared['phase']!='prepared':
            raise RuntimeError('子機の移管準備が失敗しました')
        tx['mac']=prepared['old_wifi']['mac'];save(path,tx)
        pending=child(host,'pending',tid)
        records=pending['records']
        receipt=json.loads(run(['docker','exec','-i','presence-bridge','python','-c',
                          (REPO/'scripts/handoff-forward.py').read_text()],
                          dict(id=tid,device=name,source_key=src['key'],records=records),timeout=130))
        ids=[x['event_id'] for x in receipt['received']+receipt['held']]
        if sorted(ids)!=sorted(r['event_id'] for r in records):
            raise RuntimeError('旧親機の記録受領照合に失敗しました')
        tx['receipt']=dict(receipt,id=tid,count=len(records),held_count=pending['held_count'])
        save(path,tx)
        child(host,'proceed',tid,tx['receipt'])
    except Exception:
        try:
            child(host,'abort',tid,timeout=8)
        except Exception:
            pass
        raise
    return finish(path,tx)


def main():
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if len(sys.argv)>1:
        op=sys.argv[1]
        if op=='offer':
            print(json.dumps(offer()));return
        if op=='accept':
            print(json.dumps(accept(json.load(sys.stdin))));return
        if op=='transfer':
            with (STATE/'source.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                transfer(sys.argv[2],sys.argv[3])
            return
        raise ValueError('不明な操作')
    try:
        children=entries()
        print('子機を別の親機へ移す')
        if not children:
            print('登録された子機はありません。');return
        for index,name in enumerate(children,1):
            print(f'{index}. {name}')
        value=input('移す子機の番号（Enterで中止）: ').strip()
        if not value:
            return
        index=int(value)-1
        if not 0<=index<len(children):
            raise ValueError('番号が不正です')
        peers=STATE/'parents.json'
        targets=read(peers) if peers.exists() else []
        for number, address in enumerate(targets,1):
            print(f'{number}. {address}')
        target=input('移動先親機の番号、管理用ホスト名またはIPアドレス: ').strip()
        if target.isdigit() and 1<=int(target)<=len(targets):
            target=targets[int(target)-1]
        if not target:
            return
        if input(f'{children[index]} を {target} へ移しますか？ [y/N] ').lower()!='y':
            return
        with (STATE/'source.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            transfer(children[index],target)
    except Exception as exc:
        print(f'移管の確認が必要です: {exc}')
    finally:
        input('Enterで閉じる')


if __name__=='__main__':
    main()
