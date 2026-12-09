"""キャプチャボードから最新フレームを取り続ける。"""
import atexit
import os
import threading
import time

import cv2

BACKENDS = {"dshow": cv2.CAP_DSHOW, "msmf": cv2.CAP_MSMF, "any": cv2.CAP_ANY}


class Capture:
    def __init__(self, cfg):
        dev = cfg.get("device", 0)
        self.static = None
        if isinstance(dev, str) and os.path.isfile(dev):
            img = cv2.imread(dev)  # テスト用: 静止画をフレームとして返す
            if img is None:
                raise RuntimeError(f"画像を読めません: {dev}")
            self.static = img
            self.seq = 1
            return
        self.cap = cv2.VideoCapture(dev, BACKENDS.get(cfg.get("backend", "dshow"), cv2.CAP_ANY))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.get("width", 1920))
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.get("height", 1080))
        if cfg.get("fps"):
            self.cap.set(cv2.CAP_PROP_FPS, cfg["fps"])
        # FOURCC は解像度・fps の後に設定する（先に設定すると DSHOW で YUY2 に戻り 1080p が 5fps になる）
        if cfg.get("fourcc"):
            self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*cfg["fourcc"]))
        if not self.cap.isOpened():
            raise RuntimeError(f"キャプチャデバイス {dev} を開けません")
        self.frame = None
        self.seq = 0
        self.cond = threading.Condition()
        self.running = True
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()
        # 閉じずに終了（Ctrl+C など）すると MiraBox のドライバ解放待ちでプロセスが終われなくなるので、必ず閉じる
        atexit.register(self.close)
        self.read(timeout=5.0)
        h, w = self.frame.shape[:2]
        print(f"[capture] {w}x{h}")

    def _loop(self):
        fails = 0
        while self.running:
            ok, f = self.cap.read()
            if not ok:
                fails += 1
                time.sleep(0.05)
                if fails > 100:
                    print("[capture] 読み取り失敗が続いています")
                    fails = 0
                continue
            fails = 0
            with self.cond:
                self.frame = f
                self.seq += 1
                self.cond.notify_all()

    def read(self, after_seq=None, timeout=3.0):
        """(seq, frame) を返す。after_seq を渡すとそれより新しいフレームを待つ。"""
        if self.static is not None:
            return self.seq, self.static.copy()
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.frame is None or (after_seq is not None and self.seq <= after_seq):
                rest = deadline - time.monotonic()
                if rest <= 0:
                    raise TimeoutError("キャプチャのフレームが来ません")
                self.cond.wait(rest)
            return self.seq, self.frame.copy()

    def close(self):
        if self.static is None and self.running:
            self.running = False
            self.t.join(timeout=1)
            self.cap.release()
