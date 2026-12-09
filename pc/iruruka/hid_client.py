"""Pi の hid_server.py に命令を送り、キャプチャ座標でタップ・ドラッグする。

mode = "abs" : 絶対座標ポインタで移動（最も正確）。クリックは click_via（既定 "rel"）のデバイスで送る
mode = "rel" : 相対マウス。毎回左上の角に押し当ててから、校正済みの倍率で目標まで動かす。
"""
import json
import socket
import time


class HidClient:
    def __init__(self, cfg, dry_run=False):
        self.cfg = cfg
        self.dry = dry_run
        self.mode = cfg.get("mode", "abs")
        self.rect = cfg.get("screen_rect")  # キャプチャ映像内の iPad 画面領域 [x,y,w,h]
        self.gain = cfg.get("rel_gain", [1.0, 1.0])  # 相対1カウントあたりのキャプチャpx
        self.home_counts = cfg.get("home_counts", 4000)
        self.step = cfg.get("rel_step", 6)
        self.interval = cfg.get("rel_interval", 0.006)
        self.tap_hold = cfg.get("tap_hold", 0.07)
        # ボタンを送るデバイス。iPadOS は絶対座標側のボタン解放を受け付けないので、
        # 既定は mode に関係なく相対マウス側（移動は abs、クリックは rel）。
        self.click_via = cfg.get("click_via", "rel")
        self.pos = None  # rel モードでの推定ポインタ位置（キャプチャ座標）
        self.sock = None
        self.buf = b""
        if not dry_run:
            self._connect()
            self._send({"cmd": "ping"})

    # --- 通信 ---
    def _connect(self):
        self.sock = socket.create_connection((self.cfg["host"], self.cfg.get("port", 5555)), timeout=10)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buf = b""

    def _send(self, obj):
        if self.dry:
            print("[hid dry]", obj)
            return
        data = (json.dumps(obj) + "\n").encode()
        for attempt in range(2):
            try:
                self.sock.sendall(data)
                while b"\n" not in self.buf:
                    chunk = self.sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("Pi との接続が切れました")
                    self.buf += chunk
                line, self.buf = self.buf.split(b"\n", 1)
                res = json.loads(line)
                if not res.get("ok"):
                    raise RuntimeError(f"Pi エラー: {res.get('error')}")
                return
            except (OSError, ConnectionError):
                if attempt:
                    raise
                time.sleep(1)
                self._connect()
                self.pos = None

    # --- 座標変換 ---
    def _norm(self, x, y):
        rx, ry, rw, rh = self.rect
        u = min(1.0, max(0.0, (x - rx) / rw))
        v = min(1.0, max(0.0, (y - ry) / rh))
        return u, v

    # --- 基本操作 ---
    def home(self):
        """rel: 左上の角に押し当てる（以後の位置の基準）。"""
        if self.mode != "rel":
            return
        self._send({"cmd": "rel", "dx": -self.home_counts, "dy": -self.home_counts, "step": 127, "interval": 0.002})
        time.sleep(0.05)
        self.pos = (self.rect[0], self.rect[1])

    def move_to(self, x, y):
        if self.mode == "abs":
            u, v = self._norm(x, y)
            self._send({"cmd": "abs", "x": round(u * 32767), "y": round(v * 32767)})
        else:
            if self.pos is None:
                self.home()
            dx = round((x - self.pos[0]) / self.gain[0])
            dy = round((y - self.pos[1]) / self.gain[1])
            self._send({"cmd": "rel", "dx": dx, "dy": dy, "step": self.step, "interval": self.interval})
            self.pos = (self.pos[0] + dx * self.gain[0], self.pos[1] + dy * self.gain[1])

    def _buttons(self, b):
        self._send({"cmd": "buttons", "buttons": b, "via": self.click_via})

    def tap(self, x, y, hold=None):
        if self.mode == "rel":
            self.home()  # 誤差が積もらないよう毎回リセット
        self.move_to(x, y)
        time.sleep(0.03)
        self._buttons(1)
        time.sleep(self.tap_hold if hold is None else hold)
        self._buttons(0)

    def press_at(self, x, y):
        if self.mode == "rel":
            self.home()
        self.move_to(x, y)
        time.sleep(0.03)
        self._buttons(1)

    def move_held(self, x, y):
        self.move_to(x, y)

    def release(self):
        self._buttons(0)

    def swipe(self, x0, y0, x1, y1, duration=0.3, steps=10):
        self.press_at(x0, y0)
        for i in range(1, steps + 1):
            self.move_held(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
            time.sleep(duration / steps)
        self.release()

    def release_all(self):
        try:
            self._send({"cmd": "release"})
        except Exception:
            pass
