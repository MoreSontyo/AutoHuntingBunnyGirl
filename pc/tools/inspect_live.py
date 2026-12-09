"""判定の確認用。各アンカーのスコアとバニー検出結果をリアルタイム表示する（操作は一切しない）。

  python tools/inspect_live.py --config config.json
  python tools/inspect_live.py --config config.json --images "captures/*.png"   # 保存画像でまとめて確認

閾値は「本物のときのスコア」と「違う画面のときのスコア」の間に置く。
"""
import argparse
import glob
import os
import sys

import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from iruruka.capture import Capture  # noqa: E402
from iruruka.config import load_config, resolve  # noqa: E402
from iruruka.vision import Anchor, SpriteDetector, draw_detections  # noqa: E402


def analyze(frame, anchors, dets_by_key):
    lines = []
    for k, a in anchors.items():
        s = a.score(frame)
        lines.append(f"{k:16s} {s:.3f} / {a.tpl.threshold:.2f} {'OK' if s >= a.tpl.threshold else '--'}")
    found = []
    for key, det in dets_by_key.items():
        dets, best = det.detect(frame)
        lines.append(f"bunny[{key}] best={best:.3f} hits={len(dets)}")
        for d in dets[:3]:
            lines.append(f"  {d.name} {d.score:.3f} at ({d.x:.0f},{d.y:.0f})")
        found += dets
    return lines, found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--images")
    a = ap.parse_args()
    cfg = load_config(a.config)
    R = lambda p: resolve(cfg, p)
    anchors = {k: Anchor(k, v, R) for k, v in cfg["anchors"].items() if not k.startswith("_")}
    anchors.update({"view:" + k: Anchor(k, v, R) for k, v in cfg.get("views", {}).items() if not k.startswith("_")})
    det = {k: SpriteDetector(v, R) for k, v in cfg["searches"].items() if not k.startswith("_")}
    scale = cfg.get("display_scale", 0.5)

    if a.images:
        for p in sorted(glob.glob(R(a.images))):
            f = cv2.imread(p)
            lines, _ = analyze(f, anchors, det)
            print(f"== {os.path.basename(p)}")
            print("\n".join("  " + s for s in lines))
        return

    cap = Capture(cfg["capture"])
    while True:
        f = cap.read()[1]
        lines, dets = analyze(f, anchors, det)
        view = draw_detections(f, dets)
        for d in det.values():
            x, y, w, h = d.region
            cv2.rectangle(view, (x, y), (x + w, y + h), (255, 200, 0), 2)
        for i, s in enumerate(lines):
            cv2.putText(view, s, (20, 40 + 30 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        cv2.imshow("inspect", cv2.resize(view, None, fx=scale, fy=scale))
        if cv2.waitKey(30) & 0xFF in (ord("q"), 27):
            break
    cap.close()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
