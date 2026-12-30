#!/usr/bin/python3
"""Child-local durable handoff transaction. Only a terminal commit permits new data capture."""
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

HOME=Path('/home/pi'); ROOT=HOME/'.presence-handoff'; AGENT=ROOT/'agent.py'
UNITS=('picamera.service','web_server.service','child-csv-to-mqtt.service')
SENDER='child-csv-to-mqtt.service'; DROP='/etc/systemd/system/child-csv-to-mqtt.service.d/99-presence-handoff.conf'
KEY='presence-hub-public.key'; CLOCK='.local/state/presence-logger/clock-sync.json'
QUEUES=('send_logs','outbox','ack.db','ack.db-wal','ack.db-shm','ack.db-journal','send_target_state.json',CLOCK)
CONFIG=('send_target_config.json',KEY,'.ssh/authorized_keys')
RECORD_DIRS=('logs','sent','nacked','images','raw_images','received_logs')
POLICIES=('keep','discard')
TERMINAL=('committed','rolledback'); MIN_FREE=2*1024**3


def fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def atomic(path,data,mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        p=Path(f.name);f.write(data);f.flush();os.fsync(f.fileno())
    try:p.chmod(mode);os.replace(p,path);fsync_dir(path.parent)
    finally:p.unlink(missing_ok=True)


def write(path,value):atomic(path,json.dumps(value,ensure_ascii=False,indent=2).encode())
def read(path):return json.loads(path.read_text())
def check_id(value):
    if not re.fullmatch(r'[0-9a-f]{32}',value):raise ValueError('移管IDが不正です')
    return value

def command(*args,timeout=60):
    p=subprocess.run(args,check=True,capture_output=True,text=True,timeout=timeout,env=dict(os.environ,LC_ALL='C'))
    return p.stdout.strip()
def sudo(*args,timeout=60):return command('sudo','-n',*args,timeout=timeout)
def prop(unit,name):return command('systemctl','show',unit,'-p',name,'--value')
def system(*args):return sudo('systemctl',*args)
def safe(path):
    if not path.resolve().is_relative_to(HOME) or path.is_symlink():raise RuntimeError(f'標準保存場所ではありません: {path.name}')
    return path

def hash_key(value):return hashlib.sha256(base64.b64decode(value.strip(),validate=True)).hexdigest()

def active_wifi():
    rows=[line.split(':') for line in command('nmcli','-t','-f','UUID,TYPE,DEVICE','connection','show','--active').splitlines()]
    wifi=[r for r in rows if len(r)==3 and r[1] in ('wifi','802-11-wireless')]
    if len(wifi)!=1:raise RuntimeError('子機の有効なWi-Fiを一意に確認できません')
    uid,_,dev=wifi[0]
    ssid=command('nmcli','-g','802-11-wireless.ssid','connection','show','uuid',uid)
    mac=command('nmcli','-g','GENERAL.HWADDR','device','show',dev).replace('\\:',':').lower()
    auto=command('nmcli','-g','connection.autoconnect','connection','show','uuid',uid)
    return {'uuid':uid,'device':dev,'ssid':ssid,'mac':mac,'autoconnect':auto}


def active_read():
    p=ROOT/'active.json'
    return read(p) if p.exists() else None

def set_phase(tx,state,phase,**fields):
    new=dict(state,phase=phase,**fields)
    write(ROOT/'active.json',new);write(tx/'status.json',new);return new


def privileged_write(path,data,mode='644'):
    tmp=ROOT/'privileged-tmp';atomic(tmp,data if isinstance(data,bytes) else data.encode())
    try:
        sudo('mkdir','-p',str(Path(path).parent));sudo('install','-m',mode,str(tmp),path)
    finally:tmp.unlink(missing_ok=True)


def install_guard():
    for unit in UNITS:
        privileged_write(f'/etc/systemd/system/{unit}.d/98-presence-handoff-guard.conf',f'[Service]\nExecStartPre=/usr/bin/python3 {AGENT} guard\n')
    privileged_write('/etc/systemd/system/presence-handoff-recover.service',f'[Unit]\nDescription=Recover interrupted child handoff\nAfter=NetworkManager.service\nBefore=picamera.service web_server.service child-csv-to-mqtt.service\n[Service]\nType=oneshot\nUser=pi\nExecStart=/usr/bin/python3 {AGENT} recover\n[Install]\nWantedBy=multi-user.target\n')
    system('daemon-reload');system('enable','presence-handoff-recover.service')


def guard():
    a=active_read()
    if a and a['phase'] not in TERMINAL:raise SystemExit(1)


def preflight(req):
    if HOME.resolve()!=Path.home().resolve() or os.uname().nodename!=req['child']:raise RuntimeError('子機のホスト名またはホームが不一致')
    if shutil.disk_usage(HOME).free<MIN_FREE:raise RuntimeError('子機の空き容量が2GiB未満です')
    for u in UNITS:
        if prop(u,'LoadState')!='loaded' or prop(u,'User')!='pi' or prop(u,'ActiveState')!='active':raise RuntimeError(f'標準子機サービスが稼働していません: {u}')
        if (u==SENDER and prop(u,'WorkingDirectory') != str(HOME)) or str(HOME/({'picamera.service':'Picamera.py','web_server.service':'web_server.py',SENDER:'child-csv-to-mqtt.py'}[u])) not in prop(u,'ExecStart'):raise RuntimeError('標準の子機サービス構成が必要です')
        if prop(u,'EnvironmentFiles'):raise RuntimeError(f'カスタム環境ファイルは個別確認が必要です: {u}')
        env=dict(part.split('=',1) for part in shlex.split(prop(u,'Environment')) if '=' in part)
        permitted={'WATCH_DIR':{'/home/pi/send_logs','/home/pi/outbox','send_logs','outbox'},'ARCHIVE_DIR':{'/home/pi/sent','sent'},'NACKED_DIR':{'/home/pi/nacked','nacked'},'ACK_DB':{'/home/pi/ack.db','ack.db'},'SEND_TARGET_STATE_PATH':{'/home/pi/send_target_state.json'},'PRESENCE_CLOCK_MARKER':{str(HOME/CLOCK)},'PRESENCE_HUB_PUBLIC_KEY':{str(HOME/KEY)},'DEVICE_ID':{req['child']},'MQTT_HOST':{req['source']['gw']},'MQTT_PORT':{'1883'},'TOPIC':{'presence/record'},'PRESENCE_ACK_MODE':{'device'}}
        for key,values in permitted.items():
            if key in env and env[key] not in values:raise RuntimeError(f'非標準設定は個別確認が必要です: {u} {key}')
    cfg=read(safe(HOME/'send_target_config.json'))
    if cfg.get('table_name') and str(cfg['table_name']).strip().upper() not in req['dest'].get('tables',[]):raise RuntimeError('移管先の許可テーブルに子機設定がありません')
    if cfg.get('username') or cfg.get('password'):raise RuntimeError('認証付きMQTTは移管先の資格情報が必要です')
    if cfg.get('host')!=req['source']['gw'] or int(cfg.get('port',1883))!=1883 or cfg.get('topic','presence/record')!='presence/record':raise RuntimeError('旧親の送信先設定が一致しません')
    if (HOME/KEY).read_text().strip()!=req['source']['key']:raise RuntimeError('旧親の署名公開鍵が一致しません')
    if req['source']['key']==req['dest']['key'] or req['source']['ssid']==req['dest']['ssid']:raise RuntimeError('異なる親機・APを指定してください')
    for name in (*CONFIG,*QUEUES,*RECORD_DIRS):safe(HOME/name)
    wifi=active_wifi()
    if wifi['ssid']!=req['source']['ssid']:raise RuntimeError('現在のWi-Fiが旧親APではありません')
    return wifi


def mounted(path):
    resolved=str(path.resolve())
    if path.is_mount():return True
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields=line.split()
        if len(fields)>4:
            where=re.sub(r'\\([0-7]{3})',lambda m:chr(int(m.group(1),8)),fields[4])
            if where==resolved:return True
    return False


def record_file(directory,name):
    if directory in ('send_logs','outbox','sent'):
        return name.startswith('T1_') and name.endswith('.csv')
    if directory=='nacked':
        return name.startswith('T1_') and name.endswith(('.csv','.csv.nack.jsonl'))
    if directory=='logs':
        return name.startswith('log_') and name.endswith('.csv')
    if directory=='images':
        return name.startswith('result_') and name.endswith(('.jpg','.jpeg','.png'))
    if directory=='raw_images':
        return name.startswith('raw_') and name.endswith(('.jpg','.jpeg','.png'))
    if directory=='received_logs':
        return name.startswith(('T1_','log_','received_')) and name.endswith(('.csv','.jsonl'))
    return False


def verify_discard_source():
    """Fail closed on unknown files, symlinks, directories or mount points."""
    for rel in (*QUEUES,*RECORD_DIRS):
        path=HOME/rel
        if not path.exists():continue
        if path.is_symlink() or mounted(path):raise RuntimeError('別の保存場所が含まれています: '+rel)
        if rel in RECORD_DIRS or rel in ('send_logs','outbox'):
            if not path.is_dir():raise RuntimeError('記録の保存場所が不正です: '+rel)
            for item in path.iterdir():
                if (not stat.S_ISREG(item.lstat().st_mode) or mounted(item)
                        or not record_file(rel,item.name)):
                    raise RuntimeError('標準外の記録ファイルがあるため削除移管を中止します: '+rel+'/'+item.name)
        elif not stat.S_ISREG(path.lstat().st_mode):
            raise RuntimeError('記録台帳の保存場所が不正です: '+rel)


def archived_entries(tx):
    """Only the standard file types and directory layout may be erased."""
    files={}
    exact_files={Path('old/queue')/rel for rel in QUEUES if rel not in ('send_logs','outbox')}
    exact_dirs={Path('old/queue/send_logs'),Path('old/queue/outbox'),
                *(Path('old/records')/rel for rel in RECORD_DIRS)}
    exact_dirs.update(p for name in exact_files for p in name.parents if p!=Path('.'))
    for folder in (tx/'old/queue',tx/'old/records'):
        if folder.is_symlink() or (folder.exists() and mounted(folder)):
            raise RuntimeError('退避記録の保存場所が不正です')
        if not folder.exists():continue
        for path in folder.rglob('*'):
            rel=path.relative_to(tx)
            if path.is_symlink() or mounted(path):raise RuntimeError('退避記録の保存場所が不正です')
            if path.is_dir():
                if rel not in exact_dirs:raise RuntimeError('標準外の退避フォルダです: '+str(rel))
            elif path.is_file():
                if rel not in exact_files and (rel.parent not in exact_dirs or not record_file(rel.parent.name,rel.name)):
                    raise RuntimeError('標準外の退避ファイルです: '+str(rel))
                files[str(rel)]=path
            else:
                raise RuntimeError('退避記録に通常でないファイルがあります')
    return files


def capture_discard_manifest(tx):
    files={}
    for rel,path in archived_entries(tx).items():
        info=path.stat()
        files[rel]=[info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]
    pending_file=tx/'pending.json'
    info=pending_file.stat()
    files['pending.json']=[info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]
    write(tx/'discard-files.json',files)


def remove_discard_manifest(tx):
    expected=read(tx/'discard-files.json')
    allowed=archived_entries(tx)
    pending_file=tx/'pending.json'
    if pending_file.exists():
        if pending_file.is_symlink() or not pending_file.is_file():raise RuntimeError('旧記録の一覧が不正です')
        allowed['pending.json']=pending_file
    for rel,path in allowed.items():
        info=path.stat()
        if expected.get(rel)!=[info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]:
            raise RuntimeError('確認済みの旧記録と内容が変わりました: '+rel)
    for path in allowed.values():
        path.unlink()
        fsync_dir(path.parent)
    for base in (tx/'old/queue',tx/'old/records'):
        if base.exists():
            for folder in sorted((x for x in base.rglob('*') if x.is_dir()),key=lambda x:len(x.parts),reverse=True):
                folder.rmdir()
            base.rmdir()
            fsync_dir(base.parent)


def backup(tx,policy='keep'):
    if policy=='discard':verify_discard_source()
    old=tx/'old';old.mkdir(exist_ok=True);files={}
    for rel in CONFIG:
        p=safe(HOME/rel)
        if p.exists():
            q=old/'config'/rel;q.parent.mkdir(parents=True,exist_ok=True);atomic(q,p.read_bytes(),p.stat().st_mode&0o777);files[rel]=p.stat().st_mode&0o777
        else:files[rel]=None
    drop=Path(DROP);drop_exists=drop.exists()
    if drop.is_symlink():raise RuntimeError('移管設定のリンクは扱えません')
    if drop_exists:atomic(old/'dropin',drop.read_bytes())
    moves={rel:(HOME/rel).exists() for rel in QUEUES}
    record_moves={rel:(HOME/rel).exists() for rel in RECORD_DIRS} if policy=='discard' else {}
    for rel,exists in record_moves.items():
        if exists and not (HOME/rel).is_dir():raise RuntimeError('記録フォルダが通常のディレクトリではありません: '+rel)
    write(tx/'original.json',{'config':files,'dropin':drop_exists,'moves':moves,'record_moves':record_moves})
    for group,paths in (('queue',moves),('records',record_moves)):
        for rel,exists in paths.items():
            if exists:
                p=HOME/rel;target=old/group/rel;target.parent.mkdir(parents=True,exist_ok=True)
                fsync_dir(target.parent);fsync_dir(target.parent.parent);fsync_dir(old);fsync_dir(tx)
                os.rename(p,target);fsync_dir(p.parent);fsync_dir(target.parent)
    for name in ('send_logs','outbox',*record_moves):(HOME/name).mkdir(exist_ok=True)



def pending(tx,req):
    # The same parser and legacy cursor rules as the installed child app.
    sys.path.insert(0,str(HOME));os.environ['DEVICE_ID']=req['child'];os.environ['MQTT_HOST']=req['source']['gw']
    from ack_delivery import read_history,reset_excluded_count
    spec=importlib.util.spec_from_file_location('handoff_csv_sender',HOME/'child-csv-to-mqtt.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    root=tx/'old/queue';history=read_history(root/'send_target_state.json');ledger={};held=0;records={};excluded_ids=set();foreign_ids=set()
    destination=req['source']['gw']+':1883/presence/record'; db=root/'ack.db'
    if db.exists():
        with sqlite3.connect(f'file:{db}?mode=ro',uri=True) as c:
            for dest,eid,payload,status in c.execute('SELECT destination,event_id,payload,status FROM delivery'):
                if dest==destination:ledger[eid]=(json.loads(payload),status)
                else:
                    foreign_ids.add(eid)
                    if status=='pending':held+=1
    def consider(rec):
        nonlocal held
        if not rec or rec.get('device_id')!=req['child'] or not rec.get('clock_token'):
            held+=1;return
        eid=rec['event_id']
        if eid in excluded_ids or eid in foreign_ids:held+=1;return
        existing=ledger.get(eid)
        if existing:
            if existing[0]!=rec:raise RuntimeError('配送台帳の内容とCSVが一致しません')
            if existing[1]=='acked':return
            if existing[1]!='pending':held+=1;return
        if eid in records and records[eid]!=rec:raise RuntimeError('同じ記録IDで内容が競合しています')
        records[eid]=rec
    for name in ('send_logs','outbox'):
        for p in sorted((root/name).glob('*.csv')):
            if p.name.startswith('.'):continue
            if p.is_symlink():raise RuntimeError('古い記録にリンクがあります')
            text=p.read_text();lines=text.split('\n')[:-1]
            if text and not text.endswith('\n'):held+=1
            excluded=max(reset_excluded_count(history,p.name,lines),history.get('sent_lines',{}).get(p.name,0))
            for i,line in enumerate(lines):
                rec=mod.parse_line(line)
                if i<excluded:
                    held+=1
                    if rec:excluded_ids.add(rec['event_id']);records.pop(rec['event_id'],None)
                    continue
                consider(rec)
    for eid,(rec,status) in ledger.items():
        if status=='pending' and eid not in records and eid not in excluded_ids:consider(rec)
    write(tx/'pending.json',{'records':list(records.values()),'held_count':held});return len(records),held


def sync_to(gateway,device):
    sys.path.insert(0,str(HOME))
    from clock_sync import synchronize,record_clock_token
    cfg=read(HOME/'send_target_config.json')
    def set_time(timestamp):
        sudo('date','-s',f'@{timestamp:.3f}',timeout=10)
        try:sudo('hwclock','-w',timeout=10)
        except Exception:pass
    offset,_=synchronize(gateway,1883,device,set_time,cfg.get('username',''),cfg.get('password',''),timeout=10)
    if not record_clock_token():raise RuntimeError('署名付き時刻同期の証明がありません')
    return offset


def wait_file(tx,name,timeout):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if (tx/'abort').exists():raise RuntimeError('移管が取り消されました')
        p=tx/name
        if p.exists():return read(p)
        time.sleep(.3)
    raise TimeoutError('移管の確認待ちが時間切れになりました')


def scrub_request(tx,req):
    if 'wifi_file' in req:
        cleaned=dict(req)
        cleaned.pop('wifi_file')
        write(tx/'request.json',cleaned)


def restore(tx,state,req,boot=False):
    # Never roll back a committed association, even if its acknowledgement was lost.
    active=active_read()
    if active and active['id']==req['id'] and active['phase']=='committed':return
    errors=[]
    try:system('stop',*UNITS)
    except Exception as e:errors.append(str(e))
    old=tx/'old';manifest=tx/'original.json'
    if not errors and manifest.exists():
        meta=read(manifest)
        parked_root=tx/('new-failed-'+str(time.time_ns()))
        moves=[(group,rel,existed) for group,paths in (('queue',meta['moves']),('records',meta.get('record_moves',{}))) for rel,existed in paths.items()]
        for group,rel,existed in moves:
            try:
                p=HOME/rel;original=old/group/rel
                if existed and not original.exists() and not p.exists():raise RuntimeError('元データが見つかりません: '+rel)
                if original.exists() or not existed:
                    if p.exists():
                        parked=parked_root/rel;parked.parent.mkdir(parents=True,exist_ok=True);os.rename(p,parked)
                    if original.exists():p.parent.mkdir(parents=True,exist_ok=True);os.rename(original,p);fsync_dir(p.parent)
            except Exception as e:errors.append(str(e))
        for rel,mode in meta['config'].items():
            try:
                if mode is None:(HOME/rel).unlink(missing_ok=True)
                else:atomic(HOME/rel,(old/'config'/rel).read_bytes(),mode)
            except Exception as e:errors.append(str(e))
        try:
            if meta['dropin']:privileged_write(DROP,(old/'dropin').read_bytes())
            else:sudo('rm','-f',DROP)
            system('daemon-reload')
        except Exception as e:errors.append(str(e))
    wifi=state.get('old_wifi')
    if wifi:
        try:
            sudo('nmcli','connection','modify','uuid',wifi['uuid'],'connection.autoconnect',wifi['autoconnect'])
            sudo('nmcli','--wait','20','connection','up','uuid',wifi['uuid'],'ifname',wifi['device'],timeout=30)
            if active_wifi()['uuid']!=wifi['uuid']:raise RuntimeError('旧親Wi-Fi復帰を確認できません')
            try:sudo('nmcli','connection','delete','uuid',req['wifi_uuid'])
            except Exception:pass
        except Exception as e:errors.append(str(e))
    if errors or shutil.disk_usage(HOME).free<MIN_FREE:
        set_phase(tx,state,'recovery_required',error='; '.join(errors) or '空き容量が不足しています');return
    set_phase(tx,state,'rolledback')
    scrub_request(tx,req)
    try:
        system(*(['--no-block'] if boot else []),'start',*UNITS)
        if not boot and any(prop(u,'ActiveState')!='active' for u in UNITS):raise RuntimeError('旧親への復帰後にサービスが起動していません')
        if not boot:set_phase(tx,state,'rolledback',services_active=True)
    except Exception as e:set_phase(tx,state,'rolledback',services_active=False,service_error=str(e))


def run_transaction(tx):
    req=read(tx/'request.json');check_id(req['id']);lock=ROOT/'lock'
    policy=req.get('data_policy','keep')
    if policy not in POLICIES or (policy=='discard' and req.get('discard_confirmed') is not True):raise RuntimeError('旧記録の扱いが未確認です')
    updates=HOME/'.presence-update-backups';updates.mkdir(mode=0o700,exist_ok=True)
    with lock.open('a') as f, (updates/'.safe-update.lock').open('a') as update_lock:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fcntl.flock(update_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        active=active_read()
        if active and (active['phase'] not in TERMINAL or active.get('discard_status')=='pending'):raise RuntimeError('別の移管または旧記録の削除が未完了です')
        if (tx/'abort').exists():
            scrub_request(tx,req);return
        initial={'id':req['id'],'child':req['child'],'source':req['source']['name'],'dest':req['dest']['name'],'source_key_hash':hash_key(req['source']['key']),'dest_key_hash':hash_key(req['dest']['key']),'data_policy':policy}
        try:wifi=preflight(req);install_guard()
        except Exception:
            set_phase(tx,initial,'rolledback',preflight_failed=True);scrub_request(tx,req);raise
        state=set_phase(tx,dict(initial,old_wifi=wifi),'preparing')
        try:
            system('stop',*UNITS)
            if any(prop(u,'ActiveState') not in ('inactive','failed') for u in UNITS):raise RuntimeError('全サービス停止未確認')
            backup(tx,policy);count,held=pending(tx,req)
            if policy=='discard':capture_discard_manifest(tx)
            state=set_phase(tx,state,'prepared',pending_count=count,held_count=held)
            receipt=wait_file(tx,'proceed.json',180)
            if receipt['id']!=req['id'] or receipt['count']!=count or receipt.get('data_policy','keep')!=policy:raise RuntimeError('旧親記録処理の照合が不一致')
            if policy=='discard' and receipt.get('discarded_count')!=count:raise RuntimeError('削除対象の記録数が不一致')
            state=set_phase(tx,state,'switching',old_receipt=receipt)
            cfg=read(HOME/'send_target_config.json');cfg['host']=req['dest']['gw'];atomic(HOME/'send_target_config.json',json.dumps(cfg,ensure_ascii=False).encode(),(HOME/'send_target_config.json').stat().st_mode&0o777)
            atomic(HOME/KEY,(req['dest']['key']+'\n').encode(),0o644)
            auth=HOME/'.ssh/authorized_keys';current=auth.read_text() if auth.exists() else ''
            dest_key=req['dest']['ssh_key'].strip()
            if dest_key not in current.splitlines():atomic(auth,(current.rstrip('\n')+'\n'+dest_key+'\n').encode(),0o600)
            privileged_write(DROP,f'[Service]\nEnvironment=MQTT_HOST={req["dest"]["gw"]}\nEnvironment=MQTT_PORT=1883\n')
            privileged_write('/etc/NetworkManager/system-connections/presence-handoff-'+req['id']+'.nmconnection',req['wifi_file'].replace('[wifi]\n','[wifi]\ncloned-mac-address='+wifi['mac']+'\n'),'600')
            sudo('nmcli','connection','reload');system('daemon-reload')
            sudo('nmcli','--wait','20','connection','up','uuid',req['wifi_uuid'],'ifname',wifi['device'],timeout=30)
            now=active_wifi()
            if now['uuid']!=req['wifi_uuid'] or now['ssid']!=req['dest']['ssid']:raise RuntimeError('新親Wi-Fi接続を確認できません')
            offset=sync_to(req['dest']['gw'],req['child'])
            state=set_phase(tx,state,'verified',clock_offset=offset)
            confirm=wait_file(tx,'confirm.json',120)
            if confirm.get('id')!=req['id'] or confirm.get('dest_key_hash')!=state['dest_key_hash']:raise RuntimeError('新親確定照合が不一致')
            sudo('nmcli','connection','modify','uuid',req['wifi_uuid'],'connection.autoconnect','yes','connection.autoconnect-priority','999')
            # Disable only the old connection, keep its configuration intact. Until the durable commit rollback remains possible.
            sudo('nmcli','connection','modify','uuid',wifi['uuid'],'connection.autoconnect','no')
            state=set_phase(tx,state,'committed',discard_status='pending' if policy=='discard' else 'not_requested')
            scrub_request(tx,req)
            try:
                system('start',*UNITS)
                if any(prop(u,'ActiveState')!='active' for u in UNITS):raise RuntimeError('新親接続後のサービス起動未確認')
                set_phase(tx,state,'committed',services_active=True)
            except Exception as e:set_phase(tx,state,'committed',services_active=False,service_error=str(e))
        except BaseException:
            if (active_read() or {}).get('phase')!='committed':
                for sig in (signal.SIGHUP,signal.SIGTERM,signal.SIGINT):signal.signal(sig,signal.SIG_IGN)
                restore(tx,state,req)
            raise


def current_services_ready(req,state):
    try:
        return (all(prop(u,'ActiveState')=='active' for u in UNITS)
                and active_wifi()['uuid']==req['wifi_uuid']
                and hash_key((HOME/KEY).read_text())==state['dest_key_hash'])
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError):
        return False


def discard_old(tx,confirmation):
    """Delete only the archived generation explicitly selected for removal."""
    with (ROOT/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=active_read()
        req=read(tx/'request.json')
        if (not state or state['id']!=tx.name or state['phase']!='committed'
                or state.get('data_policy')!='discard' or req.get('discard_confirmed') is not True
                or confirmation.get('id')!=tx.name
                or confirmation.get('dest_key_hash')!=state['dest_key_hash']):
            raise RuntimeError('確定済みの削除依頼と一致しません')
        if state.get('discard_status')=='done':
            return dict(state,current_id=state['id'])
        if not current_services_ready(req,state):
            raise RuntimeError('新親での稼働を確認できないため旧記録を保留します')
        state=set_phase(tx,state,'committed',discard_status='pending',services_active=True)
        old=tx/'old'
        if tx.is_symlink() or old.is_symlink():raise RuntimeError('退避先がリンクです')
        remove_discard_manifest(tx)
        state=set_phase(tx,state,'committed',discard_status='done')
        return dict(state,current_id=state['id'])


def recover():
    with (ROOT/'lock').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        a=active_read()
        if a and a['phase'] not in TERMINAL:
            tx=ROOT/check_id(a['id']);restore(tx,a,read(tx/'request.json'),boot=True)


def main():
    op=sys.argv[1]
    if op=='guard':guard();return
    if op=='recover':recover();return
    tx=ROOT/check_id(sys.argv[2])
    if op=='run':run_transaction(tx);return
    if op=='status':
        a=active_read();state=a if a and a['id']==tx.name else read(tx/'status.json')
        if a and a['id']==tx.name and state['phase']=='committed':
            if current_services_ready(read(tx/'request.json'),state):
                state=dict(state,services_active=True)
            elif 'services_active' in state:
                state=dict(state,services_active=False)
        print(json.dumps(dict(state,current_id=(a or {}).get('id'))));return
    if op=='pending':print((tx/'pending.json').read_text());return
    if op=='discard-old':print(json.dumps(discard_old(tx,json.load(sys.stdin))));return
    if op in ('proceed','confirm','abort'):
        filename=op+'.json' if op!='abort' else op
        if op=='abort':atomic(tx/filename,b'abort')
        else:write(tx/filename,json.load(sys.stdin))
        print('OK');return
    raise ValueError('不明な移管操作')
if __name__=='__main__':main()
