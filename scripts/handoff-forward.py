"""Executed inside the old parent's bridge. Re-publish only old-proven records.
Success means exact durable receipt in the old SQLite, not necessarily Oracle commit.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time

import paho.mqtt.client as mqtt
from services.bridge.src.clock_authority import ClockAuthority
from services.bridge.src.config import load_bridge_config, load_profiles_config
from services.bridge.src.network_watcher import NetworkWatcher
from services.bridge.src.record import parse_record_payload, requested_table, record_tables, table_profile, target_key

FIELDS = ('device_id', 'mk_date', 'sta_no1', 'sta_no2', 'sta_no3', 't1_status')


def main():
    request = json.load(sys.stdin)
    records = request['records']
    cfg = load_bridge_config(Path(os.environ.get('BRIDGE_YAML', '/etc/presence-logger/bridge.yaml')))
    profiles = load_profiles_config(Path(os.environ.get('PROFILES_YAML', '/etc/presence-logger/profiles.yaml')))['profiles']
    if not records:
        print(json.dumps({'received': [], 'held': []}));return
    db_path = Path(cfg.get('record', {}).get('buffer_path', '/var/lib/presence-logger/bridge_record_buf.db'))
    key_path = Path(str(db_path)+'.clock-key')
    if not db_path.is_file() or not key_path.is_file():raise RuntimeError('旧親の記録台帳・時刻鍵がありません')
    authority = ClockAuthority(key_path)
    public = (db_path.parent/'presence-hub-public.key').read_text().strip()
    if public != request['source_key']:raise RuntimeError('旧親の公開鍵が変わりました')
    network = NetworkWatcher(command=cfg['network_watcher']['ssid_command'], preferred_ssids=set(profiles), strict=True)
    active = network.get_current_ssid()
    selected = active if active in profiles else next(iter(profiles)) if len(profiles)==1 else None
    if selected is None or len(profiles)!=1:raise RuntimeError('過去記録のOracle宛先を一意に確認できません。移管前に記録の送信先を確認してください')
    profile = profiles[selected]

    def destination(rec):
        requested = requested_table(json.dumps(rec))
        table = requested or profile["oracle"]["table_name"]
        if table not in record_tables(profile):
            return None
        return target_key(selected, table_profile(profile, table))

    def read(rec):
        with sqlite3.connect(f'file:{db_path}?mode=ro',uri=True,timeout=5) as db:
            db.row_factory=sqlite3.Row
            row=db.execute('SELECT * FROM record_inbox WHERE event_id=?',(rec['event_id'],)).fetchone()
        if row is None:return None
        if (any(row[k]!=rec[k] for k in FIELDS) or row['target_profile']!=destination(rec)
                or requested_table(row['raw_payload'])!=requested_table(json.dumps(rec))):
            raise RuntimeError(f'旧親の記録内容・宛先が競合: {rec["event_id"]}')
        if row['status'] not in ('received','sent','failed'):raise RuntimeError('旧親の配送状態が不正')
        return row['status']

    received=[];held=[];send=[]
    for rec in records:
        raw=json.dumps(rec);parse_record_payload(raw.encode())
        if rec['device_id']!=request['device']:raise RuntimeError('旧記録の端末IDが一致しません')
        target=destination(rec)
        if target is None:
            held.append({'event_id':rec['event_id'],'reason':'table_not_allowed'});continue
        status=read(rec)
        if status in ('received','sent'):
            received.append({'event_id':rec['event_id'],'status':status,'target_profile':target});continue
        if status=='failed' or not authority.accepts(raw,device_id=rec['device_id'],mk_date=rec['mk_date']):
            held.append({'event_id':rec['event_id'],'reason':'old_failed_or_unverified'});continue
        send.append(rec)
    if send:
        connected=threading.Event();client=mqtt.Client(client_id='handoff-'+request['id'])
        client.on_connect=lambda c,u,f,rc:connected.set() if rc==0 else None
        client.connect(os.environ.get('MQTT_HOST',cfg['mqtt']['host']),int(cfg['mqtt']['port']));client.loop_start()
        try:
            if not connected.wait(10):raise RuntimeError('旧Mosquittoへ接続できません')
            topic=cfg.get('record',{}).get('topic','presence/record')
            for rec in send:
                info=client.publish(topic+("/table" if rec.get("table_name") else ""),json.dumps(dict(rec,ack_mode='device')),qos=2)
                info.wait_for_publish(timeout=10)
                if not info.is_published():raise RuntimeError('旧親への送信が途中で止まりました')
            deadline=time.monotonic()+40
            while send and time.monotonic()<deadline:
                remaining=[]
                for rec in send:
                    target=destination(rec);status=read(rec)
                    if status in ('received','sent'):
                        received.append({'event_id':rec['event_id'],'status':status,'target_profile':target})
                    elif status=='failed':held.append({'event_id':rec['event_id'],'reason':'old_failed'})
                    else:remaining.append(rec)
                send=remaining
                if send:time.sleep(.25)
            if send:raise RuntimeError(f'旧親SQLiteの受領が確認できません: {len(send)}件。移管中止')
        finally:
            client.disconnect();client.loop_stop()
    print(json.dumps({'received':received,'held':held}))

if __name__=='__main__':main()
