"""画像判定: 画面の目印（アンカー）とバニーガールの検出。

座標はすべて「キャプチャ映像のピクセル座標」で扱う。
"""
import glob
import os
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np


def load_image(path):
    """PNGのアルファがあればマスクとして使う（スプライトの背景を無視できる）。"""
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise FileNotFoundError(path)
    mask = None
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.shape[2] == 4:
        alpha = img[:, :, 3]
        img = np.ascontiguousarray(img[:, :, :3])
        if (alpha < 255).any():
            m = np.where(alpha > 0, 255, 0).astype(np.uint8)
            mask = cv2.merge([m, m, m])
    return img, mask


class Template:
    def __init__(self, path, threshold, scale=1.0):
        self.path = path
        self.name = os.path.splitext(os.path.basename(path))[0]
        self.threshold = float(threshold)
        img, mask = load_image(path)
        if scale != 1.0:
            size = (max(1, round(img.shape[1] * scale)), max(1, round(img.shape[0] * scale)))
            img = cv2.resize(img, size, interpolation=cv2.INTER_AREA)
            if mask is not None:
                mask = cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)
        self.img, self.mask = img, mask
        self.h, self.w = img.shape[:2]


def match(image, tpl: Template):
    if image.shape[0] < tpl.h or image.shape[1] < tpl.w:
        return None
    if tpl.mask is not None:
        res = cv2.matchTemplate(image, tpl.img, cv2.TM_CCOEFF_NORMED, mask=tpl.mask)
    else:
        res = cv2.matchTemplate(image, tpl.img, cv2.TM_CCOEFF_NORMED)
    return np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)


def crop(frame, region, margin=0):
    x, y, w, h = region
    H, W = frame.shape[:2]
    x0, y0 = max(0, x - margin), max(0, y - margin)
    x1, y1 = min(W, x + w + margin), min(H, y + h + margin)
    return frame[y0:y1, x0:x1], (x0, y0)


class Anchor:
    """「この画面にいる」と分かる固定UIの部分画像。決まった位置周辺だけを探すので速くて誤検出が少ない。"""

    def __init__(self, name, cfg, resolve):
        self.name = name
        # template は 1 枚でも、リスト／ワイルドカードで複数枚でもよい（昼・夕方・夜など）。一番合うもので判定
        pats = cfg["template"] if isinstance(cfg["template"], list) else [cfg["template"]]
        paths = [p for pat in pats for p in sorted(glob.glob(resolve(pat)))]
        if not paths:
            raise FileNotFoundError(f"テンプレートがありません: {pats}")
        self.tpls = [Template(p, cfg.get("threshold", 0.85)) for p in paths]
        self.tpl = self.tpls[0]
        self.region = cfg.get("region")  # [x,y,w,h]。None なら全画面
        self.margin = cfg.get("margin", 12)
        # gray: 明るさ・色味が変わる景色（ゲーム内の時間帯で空や光が変わる）向けにグレースケールで比べる
        self.gray = bool(cfg.get("gray", False))
        if self.gray:
            self.gtpls = [cv2.cvtColor(t.img, cv2.COLOR_BGR2GRAY) for t in self.tpls]

    def score(self, frame):
        img = crop(frame, self.region, self.margin)[0] if self.region else frame
        best = 0.0
        if self.gray:
            g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            for gt in self.gtpls:
                if g.shape[0] >= gt.shape[0] and g.shape[1] >= gt.shape[1]:
                    best = max(best, float(cv2.matchTemplate(g, gt, cv2.TM_CCOEFF_NORMED).max()))
            return best
        for t in self.tpls:
            res = match(img, t)
            if res is not None:
                best = max(best, float(res.max()))
        return best

    def check(self, frame):
        return self.score(frame) >= self.tpl.threshold


@dataclass
class Detection:
    x: float  # 中心（キャプチャ座標）
    y: float
    w: float
    h: float
    score: float
    name: str
    color_ratio: float = -1.0


class SpriteDetector:
    """フィールド上のモンスターシンボルを探す（複数テンプレート＋色チェック＋NMS）。"""

    def __init__(self, cfg, resolve):
        self.region = cfg.get("region")
        self.scale = float(cfg.get("scale", 0.5))
        self.templates = []
        for t in cfg["templates"]:
            paths = sorted(glob.glob(resolve(t["path"])))
            if not paths:
                raise FileNotFoundError(f"テンプレートがありません: {t['path']}")
            for p in paths:
                self.templates.append(Template(p, t.get("threshold", 0.8), self.scale))
        self.min_threshold = min(t.threshold for t in self.templates)
        self.nms_dist = cfg.get("nms_dist", 40)
        self.max_candidates = cfg.get("max_candidates", 30)
        cc = cfg.get("color_check")
        self.color = None
        if cc:
            self.color = (np.array(cc["hsv_lower"], np.uint8), np.array(cc["hsv_upper"], np.uint8),
                          float(cc.get("min_ratio", 0.05)))

    def detect(self, frame):
        """(detections, best_score) を返す。best_score は閾値未満も含めた最高スコア（調整用）。"""
        if self.region:
            roi, (ox, oy) = crop(frame, self.region)
        else:
            roi, ox, oy = frame, 0, 0
        small = roi if self.scale == 1.0 else cv2.resize(
            roi, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        cands, best = [], 0.0
        for t in self.templates:
            res = match(small, t)
            if res is None:
                continue
            best = max(best, float(res.max()))
            ys, xs = np.where(res >= t.threshold)
            if len(xs) == 0:
                continue
            scores = res[ys, xs]
            order = np.argsort(-scores)[: self.max_candidates]
            for i in order:
                cx = ox + (xs[i] + t.w / 2) / self.scale
                cy = oy + (ys[i] + t.h / 2) / self.scale
                cands.append(Detection(cx, cy, t.w / self.scale, t.h / self.scale, float(scores[i]), t.name))
        cands.sort(key=lambda d: -d.score)
        kept = []
        for d in cands:
            if all((d.x - k.x) ** 2 + (d.y - k.y) ** 2 > self.nms_dist ** 2 for k in kept):
                kept.append(d)
        if self.color is not None:
            lo, hi, min_ratio = self.color
            ok = []
            for d in kept:
                box = crop(frame, (int(d.x - d.w / 2), int(d.y - d.h / 2), int(d.w), int(d.h)))[0]
                if box.size == 0:
                    continue
                hsv = cv2.cvtColor(box, cv2.COLOR_BGR2HSV)
                d.color_ratio = float(cv2.inRange(hsv, lo, hi).mean() / 255.0)
                if d.color_ratio >= min_ratio:
                    ok.append(d)
            kept = ok
        return kept, best


class Tracker:
    """見つけた相手を追いかける用。直前フレームの切り抜きを近くで探し、見つかるたびに切り抜きを更新する
    （近づくと大きさ・向きが少しずつ変わるのに追従できる）。"""

    def __init__(self, margin=90, min_score=0.45):
        self.margin = margin
        self.min_score = min_score
        self.tpl = None
        self.x = self.y = 0.0

    def init(self, frame, det):
        self.w, self.h = int(det.w), int(det.h)
        self.x, self.y = float(det.x), float(det.y)
        self.tpl = crop(frame, self._box())[0].copy()

    def _box(self):
        return (int(self.x - self.w / 2), int(self.y - self.h / 2), self.w, self.h)

    def update(self, frame):
        if self.tpl is None or self.tpl.size == 0:
            return None
        roi, (ox, oy) = crop(frame, self._box(), self.margin)
        if roi.shape[0] < self.tpl.shape[0] or roi.shape[1] < self.tpl.shape[1]:
            return None
        res = cv2.matchTemplate(roi, self.tpl, cv2.TM_CCOEFF_NORMED)
        _, s, _, (mx, my) = cv2.minMaxLoc(res)
        if s < self.min_score:
            return None
        self.x, self.y = ox + mx + self.w / 2, oy + my + self.h / 2
        self.tpl = crop(frame, self._box())[0].copy()
        return self.x, self.y


class Confirmer:
    """直近 window フレーム中 need フレーム以上で検出されたら「本物」とみなす。"""

    def __init__(self, need=3, window=5):
        self.need = need
        self.hist = deque(maxlen=window)

    def push(self, found: bool):
        self.hist.append(found)
        return sum(self.hist) >= self.need

    def reset(self):
        self.hist.clear()


def draw_detections(frame, dets, region=None, color=(0, 0, 255)):
    out = frame.copy()
    if region:
        x, y, w, h = region
        cv2.rectangle(out, (x, y), (x + w, y + h), (255, 200, 0), 2)
    for d in dets:
        p0 = (int(d.x - d.w / 2), int(d.y - d.h / 2))
        p1 = (int(d.x + d.w / 2), int(d.y + d.h / 2))
        cv2.rectangle(out, p0, p1, color, 3)
        cv2.putText(out, f"{d.name} {d.score:.2f}", (p0[0], p0[1] - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
    return out
