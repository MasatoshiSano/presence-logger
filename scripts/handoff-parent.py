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
POLICIES = {'keep', 'discard'}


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
    return json.loads(output) if op in ('status', 'pending', 'discard-old') else output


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


def identity():
    key=Path('/var/lib/presence-logger/presence-hub-public.key').read_text().strip()
    return {'name':socket.gethostname(),'key_hash':digest(key)}


def check_policy(policy, confirmed=False):
    if policy not in POLICIES or (policy=='discard' and confirmed is not True):
        raise ValueError('旧記録の扱いを確認してください')


def valid_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9a-f]{32}',value):
        raise ValueError('引取り依頼IDが不正です')
    return value


def pull_list():
    return dict(identity(),children=entries(),pull_version=1)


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
                ssh_key=ssh_key(read_pubkey()), ap=ap, children=entries(), tables=tables, handoff_version=2)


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
    if a.exists():
        state=json.loads(a.read_text())
        if state['phase'] not in ('committed','rolledback') or state.get('discard_status')=='pending':raise RuntimeError('active')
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
    if result.get('data_policy','keep')!=tx.get('data_policy','keep'):
        raise RuntimeError('子機の旧記録選択が不一致です')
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
                while not status.get('services_active') and time.monotonic()<until:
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
                if tx.get('data_policy')=='discard' and status.get('discard_status')!='done':
                    if status.get('services_active'):
                        try:
                            status=child(addr,'discard-old',tid,{'id':tid,'dest_key_hash':tx['dest_key_hash']},**dict(kwargs,timeout=180))
                            check_status(status,tx)
                        except (RuntimeError,subprocess.TimeoutExpired):
                            # Ownership is committed. An interrupted cleanup may be retried
                            # using this same ID, without touching the new generation.
                            status=dict(status,discard_status='pending')
                    receipt=dict(status,registered=True)
                    save(folder/'receipt.json',receipt)
                return receipt
            if status['phase'] in ('rolledback','recovery_required'):
                return status
        time.sleep(1)
    raise TimeoutError('新親機上で子機を確認できません。再確認が必要です')


def finish(path, tx):
    try:
        reply=peer(tx['target_host'],'accept',tx,timeout=420)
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
        if tx.get('data_policy')=='discard':
            print(f"旧記録の削除: {'完了' if reply.get('discard_status')=='done' else '保留、再確認が必要'}。旧親未受領の記録は新規送信しません。")
        else:
            print(f"旧親機の受領済み {len(receipt['received'])} 件、送信保留 {len(receipt['held'])} 件。未検証の行等 {receipt['held_count']} 件も子機の移管履歴に保存しました。")
    elif reply['phase']=='rolledback':
        tx['result']=reply;save(path,tx)
        print('旧親機に復帰しました。子機サービス:', '正常' if reply.get('services_active') else '要確認')
    else:
        print('移管未確定。旧親機の登録を保持しています。')
    return reply


def transfer(host,target,*,policy='keep',confirmed=False,request=None):
    valid_host(host);valid_host(target);check_policy(policy,confirmed)
    requested_id=valid_id(request['id']) if request else None
    if request:
        expected=STATE/requested_id/'source.json'
        if expected.exists():
            tx=read(expected)
            if (tx['source_host']!=host or tx['target_host']!=target
                    or tx['source_key_hash']!=request['source_key_hash']
                    or tx['dest_key_hash']!=request['dest_key_hash']
                    or tx.get('data_policy','keep')!=policy):
                raise RuntimeError('保存済み引取り依頼と一致しません')
            if 'result' in tx:
                result=tx['result']
                if result.get('phase')=='committed' and policy=='discard' and result.get('discard_status')!='done':
                    return finish(expected,tx)
                return result
        elif host not in entries():
            raise RuntimeError('この子機は旧親機に登録されていません')
    for path in sorted(STATE.glob('*/source.json')):
        tx=read(path)
        if tx.get('source_host',tx['child'])==host and 'result' not in tx:
            if (tx['target_host']!=target or tx.get('data_policy','keep')!=policy
                    or (requested_id and tx['id']!=requested_id)):
                raise RuntimeError('前回と同じ移管先・依頼・データ選択で再確認してください')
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
    if host not in entries():raise RuntimeError('この子機は旧親機に登録されていません')
    src=offer();dst=peer(target,'offer')
    if request and (src['name']!=request['source_name'] or digest(src['key'])!=request['source_key_hash']
                    or dst['name']!=request['dest_name'] or digest(dst['key'])!=request['dest_key_hash']):
        raise RuntimeError('引取り元・引取り先の親機識別情報が一致しません')
    if policy=='discard' and dst.get('handoff_version',0)<2:
        raise RuntimeError('旧記録削除には移管先親機の更新が必要です')
    if src['key']==dst['key'] or src['ssid']==dst['ssid']:
        raise RuntimeError('別の親機を選んでください')
    name=ssh(host,['hostname'])
    if name!=short(host):
        raise RuntimeError('選択した子機のホスト名が一致しません')
    if any(short(x)==name for x in dst['children']):
        raise RuntimeError('移動先に同じ名前の子機があります')
    key=ssh_key(ssh(host,['cat','/etc/ssh/ssh_host_ed25519_key.pub']))
    tid=requested_id or uuid.uuid4().hex
    network_uuid=str(uuid.uuid4())
    wifi=nm_join_keyfile(dst['ssid'],dst['psk'])
    wifi=re.sub(r'^uuid=.*$', 'uuid='+network_uuid,wifi,flags=re.M)
    wifi=wifi.replace('id=presence-hub-join','id=presence-handoff-'+tid).replace('autoconnect=true','autoconnect=false')
    request=dict(id=tid,child=name,source={k:v for k,v in src.items() if k!='psk'},
                 dest={k:v for k,v in dst.items() if k!='psk'},wifi_uuid=network_uuid,wifi_file=wifi,data_policy=policy,discard_confirmed=confirmed)
    tx=dict(id=tid,child=name,source=src['name'],dest=dst['name'],
            source_key_hash=digest(src['key']),dest_key_hash=digest(dst['key']),
            child_host_key=key,target_host=target,source_host=host,data_policy=policy)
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
        if policy=='discard':
            receipt={'received':[],'held':[],'discarded_count':len(records)}
        else:
            receipt=json.loads(run(['docker','exec','-i','presence-bridge','python','-c',
                              (REPO/'scripts/handoff-forward.py').read_text()],
                              dict(id=tid,device=name,source_key=src['key'],records=records),timeout=130))
            ids=[x['event_id'] for x in receipt['received']+receipt['held']]
            if sorted(ids)!=sorted(r['event_id'] for r in records):
                raise RuntimeError('旧親機の記録受領照合に失敗しました')
        tx['receipt']=dict(receipt,id=tid,count=len(records),held_count=pending['held_count'],data_policy=policy)
        save(path,tx)
        child(host,'proceed',tid,tx['receipt'])
    except Exception:
        try:
            child(host,'abort',tid,timeout=8)
        except Exception:
            pass
        raise
    return finish(path,tx)


def pull_request(value):
    """Validate and normalize the immutable request sent by the new parent."""
    request={k:value[k] for k in ('id','source_name','source_key_hash','dest_name','dest_key_hash',
                                  'child','target_host','data_policy','discard_confirmed')}
    valid_id(request['id'])
    for key in ('source_name','dest_name','child','target_host'):
        valid_host(request[key])
    for key in ('source_key_hash','dest_key_hash'):
        if not isinstance(request[key],str) or not re.fullmatch(r'[0-9a-f]{64}',request[key]):
            raise ValueError('親機の識別情報が不正です')
    check_policy(request['data_policy'],request['discard_confirmed'])
    if request['source_key_hash']==request['dest_key_hash']:
        raise ValueError('別の親機を指定してください')
    return request


def pull_folder(request):
    return STATE/'pull-requests'/valid_id(request['id'])


def verify_pull_source(request):
    own=identity()
    if own['name']!=request['source_name'] or own['key_hash']!=request['source_key_hash']:
        raise RuntimeError('引取り元の親機が一致しません')


def pull_status(value):
    request=pull_request(value)
    verify_pull_source(request)
    folder=pull_folder(request)
    if not (folder/'request.json').is_file() or read(folder/'request.json')!=request:
        raise RuntimeError('保存済み依頼と一致しません')
    path=folder/'status.json'
    return read(path) if path.exists() else {'phase':'queued','id':request['id']}


def pull_start(value):
    request=pull_request(value)
    verify_pull_source(request)
    folder=pull_folder(request)
    folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    with (folder/'launch.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        path=folder/'request.json'
        if path.exists():
            if read(path)!=request:
                raise RuntimeError('同じIDで引取り条件を変更できません')
        else:
            if request['child'] not in entries():
                raise RuntimeError('旧親機の子機一覧に登録されていません')
            save(path,request)
        status=pull_status(request)
        if status['phase']=='finished':
            return status
        with (folder/'worker.lock').open('a') as worker:
            try:
                fcntl.flock(worker,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return status
        save(folder/'status.json',{'phase':'queued','id':request['id']})
        # Release the worker probe lock before starting the detached process.
        with (folder/'worker.log').open('a') as log:
            subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'pull-worker',request['id']],
                             stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
        return {'phase':'queued','id':request['id']}


def pull_cancel(value):
    request=pull_request(value)
    verify_pull_source(request)
    folder=pull_folder(request)
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (folder/'launch.lock').open('a') as launch, (folder/'worker.lock').open('a') as worker, (STATE/'source.lock').open('a') as source:
        fcntl.flock(launch,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fcntl.flock(worker,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fcntl.flock(source,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=folder/'request.json'
        if path.exists() and read(path)!=request:
            raise RuntimeError('保存済み依頼と一致しません')
        if (STATE/request['id']/'source.json').exists():
            raise RuntimeError('移管処理は着手済みです。同じ依頼で再確認してください')
        if not path.exists():save(path,request)
        result={'phase':'finished','id':request['id'],'result':{'phase':'cancelled_before_start'}}
        save(folder/'status.json',result)
        return result


def pull_worker(tid):
    folder=STATE/'pull-requests'/valid_id(tid)
    with (folder/'worker.lock').open('a') as worker:
        try:
            fcntl.flock(worker,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        request=pull_request(read(folder/'request.json'))
        if request['id']!=tid:
            raise RuntimeError('依頼IDが不一致です')
        try:
            verify_pull_source(request)
            if pull_status(request)['phase']=='finished':
                return
            save(folder/'status.json',{'phase':'running','id':tid})
            with (STATE/'source.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                result=transfer(request['child'],request['target_host'],policy=request['data_policy'],
                                confirmed=request['discard_confirmed'],request=request)
            summary={k:result[k] for k in ('phase','id','child','source','dest','registered','services_active',
                                         'discard_status','pending_count','held_count','preflight_failed') if k in result}
            pending_cleanup=(result.get('phase')=='committed' and request['data_policy']=='discard'
                             and result.get('discard_status')!='done')
            incomplete=result.get('phase') not in ('committed','rolledback','cancelled_before_start')
            phase='retryable' if pending_cleanup or incomplete else 'finished'
            save(folder/'status.json',{'phase':phase,'id':tid,'result':summary})
        except Exception as exc:
            print(str(exc),flush=True)
            save(folder/'status.json',{'phase':'retryable','id':tid,'error':str(exc)})


def local_pull_path(tid):
    return STATE/'pull-local'/(valid_id(tid)+'.json')


def pull_begin(source_host,target_host,selected,source,policy='keep',confirmed=False):
    valid_host(source_host);valid_host(target_host);valid_host(selected);check_policy(policy,confirmed)
    if source.get('pull_version')!=1 or selected not in source['children']:
        raise RuntimeError('旧親機の子機一覧を再確認してください')
    own=identity()
    for path in (STATE/'pull-local').glob('*.json'):
        saved=read(path)
        if (saved.get('status',{}).get('phase')!='finished'
                and saved['source_host']==source_host and saved['request']['child']==selected):
            raise RuntimeError('前回の同じ子機の引取り依頼を再確認してください')
    request=pull_request({'id':uuid.uuid4().hex,'source_name':source['name'],
                          'source_key_hash':source['key_hash'],'dest_name':own['name'],
                          'dest_key_hash':own['key_hash'],'child':selected,'target_host':target_host,
                          'data_policy':policy,'discard_confirmed':confirmed})
    path=local_pull_path(request['id'])
    save(path,{'source_host':source_host,'request':request})
    return path


def pull_continue(path,*,seconds=480):
    local=read(path);request=pull_request(local['request']);host=valid_host(local['source_host'])
    own=identity()
    if own['name']!=request['dest_name'] or own['key_hash']!=request['dest_key_hash']:
        raise RuntimeError('引取り先親機の識別情報が変わっています')
    status=peer(host,'pull-start',request,timeout=15)
    deadline=time.monotonic()+seconds
    while status.get('phase') in ('queued','running') and time.monotonic()<deadline:
        time.sleep(2)
        status=peer(host,'pull-status',request,timeout=15)
    if status.get('id')!=request['id']:
        raise RuntimeError('引取りの確認IDが一致しません')
    local['status']=status
    save(path,local)
    return status


def pull_cancel_local(path):
    local=read(path);request=pull_request(local['request'])
    if identity()['key_hash']!=request['dest_key_hash']:
        raise RuntimeError('引取り先親機の識別情報が変わっています')
    result=peer(local['source_host'],'pull-cancel',request,timeout=15)
    if result.get('id')!=request['id'] or result.get('result',{}).get('phase')!='cancelled_before_start':
        raise RuntimeError('未着手の取り消しを確認できません')
    local['status']=result;save(path,local)
    return result


def choose_policy(child_name):
    print('旧親時代の子機記録をどうしますか？')
    print('1. 引き継ぐ（未送信分は旧親で処理を継続、子機の旧記録は保全）')
    print('2. 削除する（旧親への未送信分も新たに送らず、旧記録・写真などを削除）')
    value=input('番号 [1]: ').strip()
    if value in ('','1'):
        return 'keep',False
    if value!='2':
        raise ValueError('番号が不正です')
    print('削除は新親への切替・稼働確認後に行います。旧親機・Oracleの保存済み記録、機体設定、既存バックアップは保持します。')
    print('対象は移管直前の子機の記録フォルダ・送信台帳・未送信データです。削除した記録は元に戻せません。')
    if input(f'{child_name} の旧記録を本当に削除する場合は DELETE または「削除」と入力: ').strip() not in ('DELETE','削除'):
        raise RuntimeError('削除の確認が得られないため中止しました')
    return 'discard',True


def show_pull_result(status):
    result=status.get('result',{})
    if result.get('phase')=='committed' and result.get('registered'):
        print('新親機への所属変更が確定しました。')
        print('子機サービス:', '正常' if result.get('services_active') else '要確認')
        if result.get('discard_status')=='pending':
            print('旧記録の削除は保留中です。同じ引取り依頼を再確認してください。')
        elif result.get('discard_status')=='done':
            print('選択された旧親時代の子機記録の削除が完了しました。')
    elif result.get('phase')=='rolledback':
        print('切替に失敗し、旧親機へ復帰しました。')
    elif result.get('phase')=='cancelled_before_start':
        print('未着手の依頼を取り消しました。もう一度選択できます。')
    else:
        print('引取り結果は確定していません。同じ依頼を再確認してください。')
    if status.get('error'):
        print(status['error'])


def pull_ui():
    print('別の親機から子機を引き取る')
    with (STATE/'pull-ui.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        pending=[p for p in sorted((STATE/'pull-local').glob('*.json'))
                 if read(p).get('status',{}).get('phase')!='finished']
        if pending:
            print('再確認が必要な引取り依頼')
            for index,path in enumerate(pending,1):
                req=read(path)['request']
                print(f"{index}. {req['child']}（旧親 {req['source_name']}、{req['data_policy']}）")
            value=input('再確認する番号（Enterで新しい引取り）: ').strip()
            if value:
                index=int(value)-1
                if not 0<=index<len(pending):raise ValueError('番号が不正です')
                path=pending[index]
                action=input('1. 再確認  2. 未着手の取り消し [1]: ').strip()
                if action=='2':
                    show_pull_result(pull_cancel_local(path));return
                if action not in ('','1'):raise ValueError('番号が不正です')
                if read(path)['request']['data_policy']=='discard':
                    if input('旧記録の削除選択を再確認する場合は DELETE または「削除」と入力: ').strip() not in ('DELETE','削除'):
                        print('再確認を中止しました。');return
                show_pull_result(pull_continue(path));return
        host=input('旧親機の管理用ホスト名またはIPアドレス（Enterで中止）: ').strip()
        if not host:return
        source=peer(valid_host(host),'pull-list',timeout=15)
        children=source['children']
        print('旧親機:',source['name'])
        if not children:
            print('登録された子機はありません。');return
        for index,name in enumerate(children,1):
            print(f'{index}. {name}')
        value=input('引き取る子機の番号（Enterで中止）: ').strip()
        if not value:return
        index=int(value)-1
        if not 0<=index<len(children):raise ValueError('番号が不正です')
        default=socket.gethostname()+'.local'
        target=input(f'旧親機から接続できる、この親機の管理用ホスト名/IP [{default}]: ').strip() or default
        policy,confirmed=choose_policy(children[index])
        if input(f'{children[index]} をこの親機へ引き取りますか？ [y/N] ').lower()!='y':
            return
        path=pull_begin(host,target,children[index],source,policy,confirmed)
        print('引取りを開始しました。同じ依頼IDで再確認できます:',path.stem)
        show_pull_result(pull_continue(path))

def resume_outgoing(path,tid):
    """Re-read the original transaction under the source lock before resuming."""
    with (STATE/'source.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        tx=read(path)
        if tx['id']!=tid:
            raise RuntimeError('移管IDが変わりました')
        result=tx.get('result')
        policy=tx.get('data_policy','keep')
        if result is not None:
            if policy=='discard' and result.get('phase')=='committed' and result.get('discard_status')!='done':
                return finish(path,tx)
            print('前回の移管は完了済みです。新しい移管は開始しません。')
            return result
        # Retain this exact ID and destination identity even after an earlier
        # desktop confirmation or a concurrent incoming request.
        request={'id':tid,'source_name':tx['source'],'source_key_hash':tx['source_key_hash'],
                 'dest_name':tx['dest'],'dest_key_hash':tx['dest_key_hash']}
        return transfer(tx['source_host'],tx['target_host'],policy=policy,
                        confirmed=policy=='discard',request=request)


def main():
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if len(sys.argv)>1:
        op=sys.argv[1]
        if op=='offer':
            print(json.dumps(offer()));return
        if op=='pull-list':
            print(json.dumps(pull_list()));return
        if op=='pull-start':
            print(json.dumps(pull_start(json.load(sys.stdin))));return
        if op=='pull-status':
            print(json.dumps(pull_status(json.load(sys.stdin))));return
        if op=='pull-cancel':
            print(json.dumps(pull_cancel(json.load(sys.stdin))));return
        if op=='pull-worker':
            pull_worker(sys.argv[2]);return
        if op=='pull-ui':
            try:pull_ui()
            except Exception as exc:print(f'引取りの確認が必要です: {exc}')
            finally:input('Enterで閉じる')
            return
        if op=='accept':
            print(json.dumps(accept(json.load(sys.stdin))));return
        if op=='transfer':
            with (STATE/'source.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                transfer(sys.argv[2],sys.argv[3])
            return
        raise ValueError('不明な操作')
    try:
        print('子機を別の親機へ移す')
        pending=[]
        for path in sorted(STATE.glob('*/source.json')):
            tx=read(path);result=tx.get('result')
            if result is None or (tx.get('data_policy')=='discard' and result.get('phase')=='committed' and result.get('discard_status')!='done'):
                pending.append(path)
        if pending:
            for index,path in enumerate(pending,1):
                tx=read(path);print(f"{index}. {tx['child']} → {tx['target_host']}（未完了）")
            selection=input('前回の移管を再確認する番号（Enterで新しい移管）: ').strip()
            if selection:
                index=int(selection)-1
                if not 0<=index<len(pending):raise ValueError('番号が不正です')
                path=pending[index];tx=read(path);policy=tx.get('data_policy','keep')
                if policy=='discard' and input('削除選択の再確認: DELETE または「削除」: ').strip() not in ('DELETE','削除'):
                    return
                resume_outgoing(path,tx['id']);return
        children=entries()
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
        policy,confirmed=choose_policy(children[index])
        if input(f'{children[index]} を {target} へ移しますか？ [y/N] ').lower()!='y':
            return
        with (STATE/'source.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            transfer(children[index],target,policy=policy,confirmed=confirmed)
    except Exception as exc:
        print(f'移管の確認が必要です: {exc}')
    finally:
        input('Enterで閉じる')


if __name__=='__main__':
    main()
