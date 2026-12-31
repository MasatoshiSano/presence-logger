#!/usr/bin/env python3
"""Configure and operate the optional parent camera from its desktop."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import messagebox, ttk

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


def save_config(data):
    PeopleConfig.from_dict(data)
    require_stopped()
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, mode="w", encoding="utf-8", delete=False) as out:
        pending = Path(out.name)
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(pending, CONFIG)


class Settings:
    def __init__(self, window):
        self.window = window
        window.title("親機カメラ 人数計測設定")
        data = json.loads((CONFIG if CONFIG.exists() else EXAMPLE).read_text(encoding="utf-8"))
        self.table = tk.StringVar(value=data["table_name"])
        self.stations = [tk.StringVar(value=value) for value in data["station"]]
        self.interval = tk.StringVar(value=str(data["interval_seconds"]))
        self.roi = list(data["roi"])
        self.image = None
        self.origin = None
        self.frame_available = False
        fields = ttk.Frame(window, padding=12)
        fields.grid(row=0, column=0, sticky="nsew")
        ttk.Label(fields, text="Oracleテーブル名").grid(row=0, column=0, sticky="w")
        ttk.Entry(fields, textvariable=self.table, width=27).grid(row=0, column=1, sticky="ew")
        for i, value in enumerate(self.stations, 1):
            ttk.Label(fields, text=f"設備識別情報 {i}").grid(row=i, column=0, sticky="w")
            ttk.Entry(fields, textvariable=value).grid(row=i, column=1, sticky="ew")
        ttk.Label(fields, text="送信間隔（秒）").grid(row=4, column=0, sticky="w")
        ttk.Entry(fields, textvariable=self.interval).grid(row=4, column=1, sticky="ew")
        ttk.Label(fields, text="カメラをプレビューし、数えたい範囲をドラッグしてください。\n緑の枠に中心が入った人を数えます。", wraplength=640).grid(row=5, column=0, columnspan=2, pady=8, sticky="w")
        self.canvas = tk.Canvas(fields, width=640, height=480, bg="#22323e", highlightthickness=0)
        self.canvas.grid(row=6, column=0, columnspan=2)
        self.canvas.create_text(320, 235, text="USBカメラを接続 → プレビュー", fill="white", font=("TkDefaultFont", 15))
        self.canvas.bind("<ButtonPress-1>", self.drag_start)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.drag_end)
        self.region_text = tk.StringVar()
        ttk.Label(fields, textvariable=self.region_text).grid(row=7, column=0, columnspan=2, sticky="w", pady=4)
        self.draw_region()
        actions = ttk.Frame(fields)
        actions.grid(row=8, column=0, columnspan=2, pady=6, sticky="ew")
        for label, callback in [("プレビュー", self.preview), ("画面全体", self.full),
                                ("保存", self.save), ("計測開始", self.start), ("停止", self.stop)]:
            ttk.Button(actions, text=label, command=lambda fn=callback: self.perform(fn)).pack(side="left", padx=3)
        self.status = tk.StringVar()
        ttk.Label(fields, textvariable=self.status, wraplength=640).grid(row=9, column=0, columnspan=2, sticky="w")
        self.refresh()

    def refresh(self):
        self.status.set("人数計測: 稼働中" if running(CONTAINER) else "人数計測: 停止中")

    def perform(self, action):
        self.window.config(cursor="watch")
        self.window.update_idletasks()
        try:
            action()
            self.refresh()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            detail = getattr(exc, "stderr", None) or str(exc)
            messagebox.showerror("人数計測", detail[-1500:], parent=self.window)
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

    def save(self):
        data = {"table_name": self.table.get().strip().upper(),
                "station": [value.get().strip() for value in self.stations],
                "interval_seconds": int(self.interval.get().strip()), "roi": self.roi}
        save_config(data)

    def start(self):
        require_stopped()
        self.check_camera()
        if not running("presence-bridge") or not running("presence-mosquitto"):
            raise RuntimeError("親機のBridgeとMosquittoを起動してください")
        if not Path("/var/lib/presence-logger/presence-hub-public.key").is_file():
            raise RuntimeError("親機署名公開鍵がありません。Bridgeの起動を確認してください")
        self.save()
        # Inspect the Bridge's read-only profile from its own container; do not copy credentials.
        check = ("import sys,yaml; from services.bridge.src.record import PINNED_TABLE_SUFFIX; "
                 "assert PINNED_TABLE_SUFFIX=='/table/pinned'; p=yaml.safe_load(open('/etc/presence-logger/profiles.yaml'))['profiles']; "
                 "assert len(p)==1, '人数計測はOracle接続プロファイルが1つの親機で使用してください'; "
                 "o=next(iter(p.values()))['oracle']; "
                 "assert sys.argv[1] in [o.get('table_name'),*o.get('record_tables',[])], '書き込み先のテーブルが許可されていません'")
        command("docker", "exec", "presence-bridge", "python", "-c", check, PeopleConfig.load(CONFIG).table_name)
        if not messagebox.askyesno("人数計測開始", "設定したテーブルへの人数送信を開始しますか？", parent=self.window):
            return
        command(*COMPOSE, "up", "-d", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", "people-counter", timeout=80)

    def stop(self):
        if running(CONTAINER):
            command(*COMPOSE, "stop", "people-counter")


def main():
    window = tk.Tk()
    Settings(window)
    window.mainloop()

if __name__ == "__main__":
    main()
