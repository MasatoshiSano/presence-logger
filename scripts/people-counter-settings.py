#!/usr/bin/env python3
"""Configure and operate the optional parent camera from its desktop."""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from services.detector.src.people_config import PeopleConfig  # noqa: E402

CONFIG = REPO / ".kit/people-counter.json"
EXAMPLE = REPO / "config/people-counter.json.example"
IMAGE = "presence-logger-people-counter:latest"
CONTAINER = "presence-people-counter"
CAMERA = "/dev/video0"
COMPOSE = ["sudo", "-n", "docker", "compose", "--project-directory", str(REPO), "-f", str(REPO / "docker-compose.yml"),
           "--profile", "people-counter"]
PREVIEW = '''import base64, cv2
from services.detector.src.camera import Camera
camera=Camera(device="/dev/video0",width=640,height=480,warmup_frames=5)
try:
    camera.open()
    frame=camera.read()
    if frame is None: raise RuntimeError("camera read failed")
    ok,png=cv2.imencode(".png",cv2.resize(frame,(640,480)))
    if not ok: raise RuntimeError("preview encoding failed")
    print(base64.b64encode(png).decode())
finally:
    camera.close()
'''


def command(*args, timeout=40):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def running(name):
    result = subprocess.run(["docker", "container", "inspect", "--format", "{{.State.Running}}", name],
                            capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and result.stdout.strip() == "true"


def require_stopped():
    if running(CONTAINER):
        raise RuntimeError("先に人数計測を停止してください。未送信記録は保管されます。")


@contextmanager
def settings_lock():
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with (CONFIG.parent/'people-counter-settings.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def save_config(data):
    PeopleConfig.from_dict(data)
    with settings_lock():
        require_stopped()
        with tempfile.NamedTemporaryFile(dir=CONFIG.parent, mode="w", encoding="utf-8", delete=False) as out:
            pending = Path(out.name)
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(pending, CONFIG)


PARENT_CHOICES = r"""
import json, os, yaml
from services.bridge.src.record import PINNED_TABLE_SUFFIX, record_tables
from services.bridge.src.config import station_for_profile
assert PINNED_TABLE_SUFFIX == '/table/pinned'
profiles = yaml.safe_load(open(os.environ.get('PROFILES_YAML', '/etc/presence-logger/profiles.yaml')))['profiles']
assert len(profiles) == 1
profile = next(iter(profiles.values()))
device = yaml.safe_load(open(os.environ.get('DEVICE_YAML', '/etc/presence-logger/device.yaml')))
station = station_for_profile(profile, device)
print(json.dumps({'tables': record_tables(profile), 'station': [station.get(k) for k in ('sta_no1','sta_no2','sta_no3')]}, ensure_ascii=False))
"""

INTERVALS = {"10秒ごと": 10, "30秒ごと": 30, "1分ごと（標準）": 60,
             "5分ごと": 300, "10分ごと": 600, "30分ごと": 1800, "1時間ごと": 3600}


def selection_options(raw, saved):
    """Only present destinations and equipment IDs confirmed by the current parent."""
    import re
    if not isinstance(raw, dict) or not isinstance(raw.get('tables'), list):
        raise ValueError('親機の登録済み記録先を確認できません')
    tables = list(dict.fromkeys(raw['tables'])) if all(isinstance(x,str) for x in raw['tables']) else []
    if not tables or any(not re.fullmatch(r'[A-Z][A-Z0-9_$#]{0,63}', table) for table in tables):
        raise ValueError('親機に有効な記録先が登録されていません')
    destinations = {('標準の記録先' if i == 0 else f'追加の記録先 {i}') + f'（{table}）': table
                    for i,table in enumerate(tables)}
    stations = {}
    def station_option(label, values):
        if not isinstance(values,(list,tuple)) or len(values)!=3:
            return
        if any(not isinstance(v,(str,int)) or isinstance(v,bool) or '${' in str(v) for v in values):
            return
        normalized=[str(v).strip() for v in values]
        if any(not v or len(v.encode())>128 for v in normalized):
            return
        if normalized not in stations.values():
            stations[label+'（'+' / '.join(normalized)+'）']=normalized
    station_option('親機に登録済みの設備', raw.get('station'))
    if not stations:
        raise ValueError('親機に設備情報が登録されていません。管理者に登録を依頼してください')
    intervals=dict(INTERVALS)
    saved_interval=saved.get('interval_seconds')
    if type(saved_interval) is int and 1<=saved_interval<=86400 and saved_interval not in intervals.values():
        intervals[f'前回の設定（{saved_interval}秒）']=saved_interval
    return destinations,stations,intervals


def read_parent_choices():
    try:
        return json.loads(command('docker','exec','presence-bridge','python','-c',PARENT_CHOICES))
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        raise RuntimeError('親機の登録済み記録先と設備情報を読み取れません。親機の起動と接続設定を管理者に確認してください。') from exc


def selected_label(options, value, *, first=False):
    for label, candidate in options.items():
        if candidate == value:
            return label
    empty = value is None or value == "" or (isinstance(value,(list,tuple)) and not any(value))
    return next(iter(options)) if first and empty and len(options)==1 else ''


def build_selection(destinations, stations, intervals, table, station, interval, roi, score_threshold):
    if table not in destinations or station not in stations or interval not in intervals:
        raise ValueError('記録先、設備、記録間隔を選択してください')
    data={'table_name':destinations[table], 'station':list(stations[station]),
          'interval_seconds':intervals[interval], 'roi':list(roi), 'score_threshold':score_threshold}
    PeopleConfig.from_dict(data)
    return data


class Settings:
    def __init__(self, window):
        self.window = window
        window.title("親機カメラ 人数計測")
        data = json.loads((CONFIG if CONFIG.exists() else EXAMPLE).read_text(encoding="utf-8"))
        self.saved = data
        self.table = tk.StringVar()
        self.station = tk.StringVar()
        self.interval = tk.StringVar()
        self.roi = list(data["roi"])
        self.threshold = tk.StringVar(value=format(data.get("score_threshold", .5)*100, ".9g"))
        self.image = None
        self.origin = None
        self.frame_available = False
        self.destinations, self.stations, self.intervals = {}, {}, dict(INTERVALS)
        self.step=0
        self.fields=ttk.Frame(window,padding=16)
        self.fields.pack(fill="both",expand=True)
        self.heading=ttk.Label(self.fields,font=("TkDefaultFont",16,"bold"))
        self.heading.pack(anchor="w",pady=(0,10))
        self.pages=[ttk.Frame(self.fields) for _ in range(3)]
        first,second,third=self.pages
        ttk.Label(first,text="親機に登録されている記録先と設備を選びます。\n管理者が設定した接続情報を利用するため、接続先やパスワードの入力は不要です。",wraplength=640).pack(anchor="w",pady=(0,14))
        ttk.Label(first,text="記録先").pack(anchor="w")
        self.table_menu=ttk.Combobox(first,textvariable=self.table,state="readonly",width=58)
        self.table_menu.pack(fill="x",pady=(3,14))
        ttk.Label(first,text="計測する設備").pack(anchor="w")
        self.station_menu=ttk.Combobox(first,textvariable=self.station,state="readonly",width=58)
        self.station_menu.pack(fill="x",pady=(3,14))
        self.choice_status=tk.StringVar()
        ttk.Label(first,textvariable=self.choice_status,wraplength=640).pack(anchor="w",pady=8)
        ttk.Button(first,text="登録情報を読み直す",command=lambda:self.perform(self.load_choices)).pack(anchor="w")
        ttk.Label(second,text="記録間隔").pack(anchor="w")
        self.interval_menu=ttk.Combobox(second,textvariable=self.interval,state="readonly",width=34)
        self.interval_menu.pack(anchor="w",pady=(3,8))
        sensitivity=ttk.Frame(second)
        sensitivity.pack(fill="x",pady=(0,4))
        ttk.Label(sensitivity,text="検出感度（判定基準）").pack(side="left")
        ttk.Spinbox(sensitivity,from_=10,to=90,increment=5,textvariable=self.threshold,width=6).pack(side="left",padx=8)
        ttk.Label(sensitivity,text="%  数値が低いほど高感度").pack(side="left")
        ttk.Label(second,text="カメラをプレビューし、数えたい範囲をドラッグしてください。\n緑の枠に中心が入った人を数えます。画面全体でも保存できます。",wraplength=640).pack(anchor="w",pady=4)
        self.canvas=tk.Canvas(second,width=640,height=480,bg="#22323e",highlightthickness=0)
        self.canvas.pack()
        self.canvas.create_text(320,235,text="USBカメラを接続 → プレビュー",fill="white",font=("TkDefaultFont",15))
        self.canvas.bind("<ButtonPress-1>",self.drag_start)
        self.canvas.bind("<B1-Motion>",self.drag)
        self.canvas.bind("<ButtonRelease-1>",self.drag_end)
        self.region_text=tk.StringVar()
        ttk.Label(second,textvariable=self.region_text).pack(anchor="w",pady=4)
        buttons=ttk.Frame(second);buttons.pack(anchor="w")
        ttk.Button(buttons,text="プレビュー",command=lambda:self.perform(self.preview)).pack(side="left",padx=3)
        ttk.Button(buttons,text="画面全体",command=lambda:self.perform(self.full)).pack(side="left",padx=3)
        self.draw_region()
        ttk.Label(third,text="設定内容を確認して保存します。保存だけでは計測を開始しません。",wraplength=640).pack(anchor="w",pady=8)
        self.summary=tk.StringVar()
        ttk.Label(third,textvariable=self.summary,wraplength=640,justify="left").pack(anchor="w",pady=12)
        ttk.Label(third,text="人数（0人を含む）と計測時刻を、選んだ記録先へ送ります。\n記録先の用途が不明な場合は、開始前に管理者に確認してください。",wraplength=640).pack(anchor="w",pady=8)
        final=ttk.Frame(third);final.pack(anchor="w",pady=12)
        ttk.Button(final,text="設定を保存",command=lambda:self.perform(self.save)).pack(side="left",padx=3)
        ttk.Button(final,text="計測開始",command=lambda:self.perform(self.start)).pack(side="left",padx=3)
        nav=ttk.Frame(self.fields);nav.pack(fill="x",pady=(12,4),side="bottom")
        self.back_button=ttk.Button(nav,text="戻る",command=lambda:self.show_step(self.step-1));self.back_button.pack(side="left")
        self.next_button=ttk.Button(nav,text="次へ",command=lambda:self.perform(self.next_step));self.next_button.pack(side="right")
        ttk.Button(nav,text="計測停止",command=lambda:self.perform(self.stop)).pack(side="right",padx=8)
        self.status=tk.StringVar()
        ttk.Label(self.fields,textvariable=self.status,wraplength=640).pack(side="bottom",anchor="w")
        self.load_choices()
        self.refresh()
        self.show_step(0)

    def load_choices(self):
        prior_table=self.destinations.get(self.table.get(),self.saved.get('table_name'))
        prior_station=self.stations.get(self.station.get(),self.saved.get('station'))
        prior_interval=self.intervals.get(self.interval.get(),self.saved.get('interval_seconds',60))
        try:
            self.destinations,self.stations,self.intervals=selection_options(read_parent_choices(),self.saved)
            self.choice_status.set('一覧から選択して「次へ」を押してください。')
        except (RuntimeError,ValueError) as exc:
            self.destinations,self.stations={},{}
            self.choice_status.set(str(exc))
        self.table_menu['values']=list(self.destinations)
        self.station_menu['values']=list(self.stations)
        self.interval_menu['values']=list(self.intervals)
        self.table.set(selected_label(self.destinations,prior_table,first=True))
        self.station.set(selected_label(self.stations,prior_station,first=True))
        self.interval.set(selected_label(self.intervals,prior_interval) or selected_label(self.intervals,60))
        if self.destinations and self.stations and ((prior_table and not self.table.get()) or
                (isinstance(prior_station,(list,tuple)) and any(prior_station) and not self.station.get())):
            self.choice_status.set('前回設定の記録先または設備が現在の登録と一致しません。保存済み設定は保持されています。使用する項目を選び直してください。')

    def selected_data(self):
        try:
            threshold = float(self.threshold.get()) / 100
        except ValueError as exc:
            raise ValueError("検出感度を10～90の数値で指定してください") from exc
        return build_selection(self.destinations,self.stations,self.intervals,self.table.get(),self.station.get(),self.interval.get(),self.roi,threshold)

    def next_step(self):
        if self.step==0 and (self.table.get() not in self.destinations or self.station.get() not in self.stations):
            raise ValueError('記録先と設備を選択してください。選択肢がない場合は登録情報を読み直してください。')
        if self.step==1:
            data=self.selected_data()
            self.summary.set('記録先  '+self.table.get()+'\n\n設備  '+self.station.get()+'\n\n記録間隔  '+self.interval.get()+'\n\n検出感度  '+format(data['score_threshold']*100,'.9g')+'%'+'\n\n'+self.region_text.get())
        self.show_step(self.step+1)

    def show_step(self, step):
        self.step=max(0,min(2,step))
        for page in self.pages:page.pack_forget()
        self.pages[self.step].pack(fill="both",expand=True)
        self.heading.config(text=("1 / 3  記録先・設備を選ぶ","2 / 3  計測範囲・間隔・感度を選ぶ","3 / 3  確認・保存する")[self.step])
        self.back_button.config(state="normal" if self.step else "disabled")
        self.next_button.config(state="normal" if self.step<2 else "disabled")

    def refresh(self):
        self.status.set("人数計測: 稼働中" if running(CONTAINER) else "人数計測: 停止中")

    def perform(self, action):
        self.window.config(cursor="watch")
        self.window.update_idletasks()
        try:
            action()
            self.refresh()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            detail = ("操作に失敗しました。親機・カメラの稼働状態を管理者に確認してください。"
                      if isinstance(exc, subprocess.SubprocessError) else str(exc))
            messagebox.showerror("人数計測", detail, parent=self.window)
        finally:
            self.window.config(cursor="")

    def draw_region(self):
        self.canvas.delete("roi")
        self.canvas.create_rectangle(self.roi[0]*640, self.roi[1]*480, self.roi[2]*640, self.roi[3]*480,
                                     outline="#57e89a", width=3, tags="roi")
        self.region_text.set("計測範囲  左 {:.0%}  上 {:.0%}  右 {:.0%}  下 {:.0%}".format(*self.roi))

    def full(self):
        self.roi = [0., 0., 1., 1.]
        self.draw_region()

    def drag_start(self, event):
        if self.frame_available:
            self.origin = (event.x, event.y)

    def drag(self, event):
        if self.origin is None:
            return
        self.canvas.delete("roi")
        self.canvas.create_rectangle(*self.origin, event.x, event.y, outline="#57e89a", width=3, tags="roi")

    def drag_end(self, event):
        if self.origin is None:
            return
        x, y = self.origin
        self.origin = None
        left, right = sorted((max(0, min(640, x)), max(0, min(640, event.x))))
        top, bottom = sorted((max(0, min(480, y)), max(0, min(480, event.y))))
        if right-left >= 5 and bottom-top >= 5:
            self.roi = [left/640, top/480, right/640, bottom/480]
        self.draw_region()

    def preview(self):
        require_stopped()
        self.check_camera()
        encoded = command("docker", "run", "--rm", "--pull", "never", "--network", "none",
                          "--device", CAMERA+":/dev/video0", "--entrypoint", "python", IMAGE,
                          "-c", PREVIEW, timeout=35)
        base64.b64decode(encoded, validate=True)
        self.image = tk.PhotoImage(data=encoded, format="png")
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.image, anchor="nw")
        self.frame_available = True
        self.draw_region()

    def check_camera(self):
        if not Path(CAMERA).exists():
            raise RuntimeError("USBカメラ (/dev/video0) が認識されていません")
        if running("presence-detector"):
            raise RuntimeError("既存カメラ検知が動作中です。停止してから操作してください")
        command("docker", "image", "inspect", IMAGE)
        names = ("people_config.py", "people_counter.py", "people_inference.py")
        source = REPO / "services/detector/src"
        expected = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in names}
        check = """import hashlib,json,pathlib
from services.detector.src.people_inference import MODEL_PATH,MODEL_SHA256
assert hashlib.sha256(pathlib.Path(MODEL_PATH).read_bytes()).hexdigest()==MODEL_SHA256
root=pathlib.Path('/app/services/detector/src')
print(json.dumps({name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in ('people_config.py','people_counter.py','people_inference.py')}))
"""
        try:
            actual = json.loads(command("docker", "run", "--rm", "--pull", "never", "--network", "none",
                                        "--entrypoint", "python", IMAGE, "-c", check))
        except (ValueError, subprocess.SubprocessError) as exc:
            raise RuntimeError("人数計測イメージの更新が必要です。管理者に確認してください。") from exc
        if actual != expected:
            raise RuntimeError("人数計測イメージと設定画面の版が一致しません。管理者に確認してください。")

    def validated_data(self):
        data=self.selected_data()
        destinations,stations,_=selection_options(read_parent_choices(),self.saved)
        if data['table_name'] not in destinations.values() or data['station'] not in stations.values():
            raise ValueError('親機の登録情報が変更されました。「戻る」から登録情報を読み直してください。')
        return data

    def save(self):
        data=self.validated_data()
        save_config(data)
        self.saved=data
        messagebox.showinfo("人数計測","設定を保存しました。計測はまだ開始していません。",parent=self.window)

    def start(self):
        require_stopped()
        self.check_camera()
        if not running("presence-bridge") or not running("presence-mosquitto"):
            raise RuntimeError("親機のBridgeとMosquittoを起動してください")
        if not Path("/var/lib/presence-logger/presence-hub-public.key").is_file():
            raise RuntimeError("親機署名公開鍵がありません。Bridgeの起動を確認してください")
        data=self.validated_data()
        if not CONFIG.is_file() or PeopleConfig.load(CONFIG) != PeopleConfig.from_dict(data):
            raise ValueError("先に『設定を保存』を押してください。")
        if not messagebox.askyesno("人数計測開始", "確認した記録先へ人数送信を開始しますか？", parent=self.window):
            return
        with settings_lock():
            require_stopped()
            if self.validated_data()!=data or not CONFIG.is_file() or PeopleConfig.load(CONFIG)!=PeopleConfig.from_dict(data):
                raise ValueError("確認中に設定が変更されました。内容を確認してから開始してください。")
            command(*COMPOSE, "up", "-d", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", "people-counter", timeout=80)

    def stop(self):
        if running(CONTAINER):
            command(*COMPOSE, "stop", "people-counter")


def main():
    global tk, messagebox, ttk
    import tkinter as tk
    from tkinter import messagebox, ttk
    window = tk.Tk()
    try:
        Settings(window)
    except (OSError, ValueError, TypeError, KeyError):
        messagebox.showerror("人数計測", "保存された設定を読み取れません。管理者に確認してください。", parent=window)
        window.destroy()
        return
    window.mainloop()

if __name__ == "__main__":
    main()
