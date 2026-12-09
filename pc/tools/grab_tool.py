"""キャプチャ映像から「座標の確認」「テンプレート切り出し」「フレーム保存」をする道具。

  python tools/grab_tool.py --config config.json

ウィンドウ操作:
  左クリック : その点のキャプチャ座標を表示（ルーラ等のタップ座標に使う）
  s          : 現在フレームを captures/ に保存
  c          : 範囲を選んで templates/ に保存（アンカー用 region も表示）
  f          : 映像を一時停止/再開（動くスプライトを切り出すときに便利）
  q / Esc    : 終了
"""
import argparse
import os
import sys
import time

import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from iruruka.capture import Capture  # noqa: E402
from iruruka.config import load_config, resolve  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--image", help="キャプチャの代わりに保存済み画像を開く")
    a = ap.parse_args()
    cfg = load_config(a.config)
    scale = cfg.get("display_scale", 0.5)
    cap = None if a.image else Capture(cfg["capture"])
    tdir, cdir = resolve(cfg, "templates"), resolve(cfg, "captures")
    os.makedirs(tdir, exist_ok=True)
    os.makedirs(cdir, exist_ok=True)
    frozen = cv2.imread(a.image) if a.image else None
    clicks = []

    def on_mouse(ev, x, y, *_):
        if ev == cv2.EVENT_LBUTTONDOWN:
            X, Y = int(x / scale), int(y / scale)
            clicks.append((X, Y))
            print(f"座標: [{X}, {Y}]")

    cv2.namedWindow("grab")
    cv2.setMouseCallback("grab", on_mouse)
    while True:
        frame = frozen if frozen is not None else cap.read()[1]
        view = cv2.resize(frame, None, fx=scale, fy=scale)
        for (X, Y) in clicks[-5:]:
            cv2.drawMarker(view, (int(X * scale), int(Y * scale)), (0, 0, 255), cv2.MARKER_CROSS, 20, 2)
        cv2.putText(view, "PAUSED" if frozen is not None and not a.image else "", (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
        cv2.imshow("grab", view)
        k = cv2.waitKey(30) & 0xFF
        if k in (ord("q"), 27):
            break
        if k == ord("f") and not a.image:
            frozen = None if frozen is not None else frame.copy()
        if k == ord("s"):
            p = os.path.join(cdir, time.strftime("%Y%m%d_%H%M%S") + ".png")
            cv2.imwrite(p, frame)
            print("保存:", p)
        if k == ord("c"):
            snap = frame.copy()
            x, y, w, h = cv2.selectROI("grab", cv2.resize(snap, None, fx=scale, fy=scale), False)
            cv2.setMouseCallback("grab", on_mouse)
            if w and h:
                X, Y, W, H = (int(v / scale) for v in (x, y, w, h))
                name = input("テンプレート名（例: anchor_field / bunny_01）: ").strip() or time.strftime("tpl_%H%M%S")
                p = os.path.join(tdir, name + ".png")
                cv2.imwrite(p, snap[Y:Y + H, X:X + W])
                print(f"保存: {p}\n  アンカーにするなら region: [{X}, {Y}, {W}, {H}]")
    if cap:
        cap.close()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
