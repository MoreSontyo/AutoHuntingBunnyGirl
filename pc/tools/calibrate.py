"""キャリブレーション。

  python tools/calibrate.py screen    # キャプチャ映像内の iPad 画面領域を選ぶ → hid.screen_rect
  python tools/calibrate.py rel       # 相対マウスの倍率を測る → hid.rel_gain（mode=rel のとき）
  python tools/calibrate.py taptest   # 映像をクリックした場所を iPad でタップ（座標が合っているか確認）
"""
import argparse
import os
import sys
import time

import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from iruruka.capture import Capture  # noqa: E402
from iruruka.config import load_config, save_config  # noqa: E402
from iruruka.hid_client import HidClient  # noqa: E402


def click_point(frame, scale, title):
    pt = []

    def cb(ev, x, y, *_):
        if ev == cv2.EVENT_LBUTTONDOWN:
            pt.append((x / scale, y / scale))

    cv2.imshow(title, cv2.resize(frame, None, fx=scale, fy=scale))
    cv2.setMouseCallback(title, cb)
    while not pt:
        if cv2.waitKey(30) & 0xFF == 27:
            return None
    cv2.destroyWindow(title)
    return pt[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["screen", "rel", "taptest"])
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--counts", type=int, default=300)
    a = ap.parse_args()
    cfg = load_config(a.config)
    scale = cfg.get("display_scale", 0.5)
    cap = Capture(cfg["capture"])

    if a.step == "screen":
        f = cap.read()[1]
        print("iPad の画面が映っている範囲（黒帯を除く）をドラッグで選んで Enter")
        x, y, w, h = cv2.selectROI("screen", cv2.resize(f, None, fx=scale, fy=scale), False)
        rect = [int(v / scale) for v in (x, y, w, h)]
        cfg["hid"]["screen_rect"] = rect
        save_config(cfg)
        print("screen_rect =", rect, "を保存しました")

    elif a.step == "rel":
        cfg["hid"]["mode"] = "rel"
        hid = HidClient(cfg["hid"])
        gains = []
        for n in (a.counts, a.counts * 2):
            hid.home()
            hid._send({"cmd": "rel", "dx": n, "dy": n, "step": hid.step, "interval": hid.interval})
            time.sleep(0.6)
            f = cap.read()[1]
            print(f"{n} カウント移動しました。ポインタ（丸）の中心をクリック（Esc で中止）")
            p = click_point(f, scale, "pointer")
            if p is None:
                return
            rx, ry = cfg["hid"]["screen_rect"][:2]
            g = ((p[0] - rx) / n, (p[1] - ry) / n)
            gains.append(g)
            print(f"  gain = {g[0]:.3f}, {g[1]:.3f}")
        gx = sum(g[0] for g in gains) / len(gains)
        gy = sum(g[1] for g in gains) / len(gains)
        diff = abs(gains[0][0] - gains[1][0]) / max(gx, 1e-6)
        print(f"平均 gain = {gx:.3f}, {gy:.3f}（2回の差 {diff * 100:.1f}%）")
        if diff > 0.1:
            print("差が10%を超えています。加速の影響が大きいので hid.rel_step を小さく / rel_interval を大きくして再測定を推奨")
        cfg["hid"]["rel_gain"] = [round(gx, 4), round(gy, 4)]
        save_config(cfg)
        print("rel_gain を保存しました")

    elif a.step == "taptest":
        hid = HidClient(cfg["hid"])
        print("映像の中をクリック → iPad の同じ場所をタップします。Esc で終了")
        while True:
            f = cap.read()[1]
            p = click_point(f, scale, "taptest")
            if p is None:
                break
            print(f"tap {p[0]:.0f},{p[1]:.0f}")
            hid.tap(*p)
            time.sleep(0.5)
    cap.close()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
