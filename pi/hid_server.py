#!/usr/bin/env python3
"""iPad向け USB HID ポインタサーバー（Raspberry Pi 4B / USB Gadget）

PC から TCP で「JSON 1行 = 1コマンド」を受け取り、/dev/hidgN に HID レポートを書き込む。
標準ライブラリのみで動作。

コマンド例:
  {"cmd":"ping"}
  {"cmd":"rel","dx":100,"dy":-40,"step":6,"interval":0.006}   相対移動（ボタン状態は維持）
  {"cmd":"abs","x":16384,"y":16384}                            絶対座標移動（0..32767）
  {"cmd":"buttons","buttons":1,"via":"rel"}                    ボタン押下(1)/解放(0)
  {"cmd":"release"}                                            全ボタン解放
返答: {"ok":true} / {"ok":false,"error":"..."}
"""
import argparse
import json
import math
import os
import socketserver
import struct
import threading
import time


class HidDev:
    def __init__(self, path, timeout=1.0):
        self.path = path
        self.timeout = timeout
        self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)

    def write(self, data: bytes):
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                os.write(self.fd, data)
                return
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{self.path}: ホストが読み取っていません（iPad未接続・スリープ中？）")
                time.sleep(0.001)
            except OSError as e:
                if e.errno == 108:  # ESHUTDOWN
                    raise ConnectionError(f"{self.path}: USBホスト未接続")
                raise


class Pointer:
    """ボタン状態はデバイスごとに持つ。

    iPadOS は絶対座標ポインタのボタン「解放」を受け付けない（押しっぱなし扱いになる）ため、
    クリックは相対マウス側で行い（via="rel"）、絶対座標側のレポートにはボタンを載せない。
    """

    def __init__(self, rel_path, abs_path):
        self.rel = HidDev(rel_path) if rel_path else None
        self.abs = HidDev(abs_path) if abs_path else None
        self.rel_buttons = 0
        self.abs_buttons = 0
        self.ax = 0
        self.ay = 0

    # --- 低レベル ---
    def _rel_report(self, dx, dy, wheel=0):
        if not self.rel:
            raise RuntimeError("相対マウスが無効です")
        self.rel.write(struct.pack("<Bbbb", self.rel_buttons & 7, dx, dy, wheel))

    def _abs_report(self):
        if not self.abs:
            raise RuntimeError("絶対座標ポインタが無効です")
        self.abs.write(struct.pack("<BHH", self.abs_buttons & 7, self.ax, self.ay))

    # --- 操作 ---
    def rel_move(self, dx, dy, step=127, interval=0.0):
        dx, dy = int(dx), int(dy)
        step = max(1, min(127, int(step)))
        if dx == 0 and dy == 0:
            return
        n = max(math.ceil(abs(dx) / step), math.ceil(abs(dy) / step))
        sx = sy = 0
        for i in range(1, n + 1):  # 直線的に均等分割（加速の影響を減らす）
            tx, ty = round(dx * i / n), round(dy * i / n)
            self._rel_report(tx - sx, ty - sy)
            sx, sy = tx, ty
            if interval > 0:
                time.sleep(interval)

    def abs_move(self, x, y):
        self.ax = max(0, min(32767, int(x)))
        self.ay = max(0, min(32767, int(y)))
        self._abs_report()

    def set_buttons(self, buttons, via="rel"):
        if via == "abs":
            self.abs_buttons = int(buttons) & 7
            self._abs_report()
        else:
            self.rel_buttons = int(buttons) & 7
            self._rel_report(0, 0)

    def release(self):
        self.rel_buttons = 0
        self.abs_buttons = 0
        for fn in (self._rel_report_safe, self._abs_report_safe):
            fn()

    def _rel_report_safe(self):
        if self.rel:
            try:
                self._rel_report(0, 0)
            except Exception:
                pass

    def _abs_report_safe(self):
        if self.abs:
            try:
                self._abs_report()
            except Exception:
                pass


POINTER: Pointer = None
LOCK = threading.Lock()


def dispatch(c):
    cmd = c.get("cmd")
    if cmd == "ping":
        return
    if cmd == "rel":
        POINTER.rel_move(c.get("dx", 0), c.get("dy", 0), c.get("step", 127), c.get("interval", 0.0))
    elif cmd == "abs":
        POINTER.abs_move(c["x"], c["y"])
    elif cmd == "buttons":
        POINTER.set_buttons(c.get("buttons", 0), c.get("via", "rel"))
    elif cmd == "release":
        POINTER.release()
    else:
        raise ValueError(f"unknown cmd: {cmd}")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        peer = self.client_address[0]
        print(f"[connect] {peer}", flush=True)
        try:
            for raw in self.rfile:
                line = raw.decode("utf-8").strip()
                if not line:
                    continue
                try:
                    c = json.loads(line)
                    with LOCK:
                        dispatch(c)
                    res = {"ok": True}
                except Exception as e:
                    res = {"ok": False, "error": str(e)}
                self.wfile.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))
        finally:
            with LOCK:
                POINTER.release()  # 切断時は押しっぱなし防止
            print(f"[disconnect] {peer}", flush=True)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    global POINTER
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5555)
    ap.add_argument("--rel", default="/dev/hidg0", help="相対マウスのデバイス（空文字で無効）")
    ap.add_argument("--abs", default="/dev/hidg1", help="絶対座標ポインタのデバイス（空文字で無効）")
    a = ap.parse_args()
    rel = a.rel if a.rel and os.path.exists(a.rel) else None
    abs_ = a.abs if a.abs and os.path.exists(a.abs) else None
    if not rel and not abs_:
        raise SystemExit("HIDデバイスがありません。setup_gadget.sh を先に実行してください。")
    POINTER = Pointer(rel, abs_)
    print(f"rel={rel} abs={abs_} listen {a.host}:{a.port}", flush=True)
    with Server((a.host, a.port), Handler) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
