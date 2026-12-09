"""戦闘後のメッセージ「〇〇の証を手に入れた!」を読み取り、入手アイテムを数える。

文字の読み取りは Windows 標準の OCR（ocr.ps1）。追加インストール不要。
数は count_file（既定 logs/items.json）に保存するので、ボットを止めても累計が続く。
highlight に書いたアイテム（既定: ヒャドガードの証）はターミナルに色付きで表示する。
"""
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np

log = logging.getLogger("items")

OCR_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr.ps1")
ITEM_RE = re.compile(r"(?:は)?([^は「」、。!！]+?の証)を手に入れた")

# OCR の読み違いを吸収するための正規化（小さいカナ・長音の揺れ）
_NORM = str.maketrans({"ャ": "ヤ", "ュ": "ユ", "ョ": "ヨ", "ッ": "ツ", "ァ": "ア", "ィ": "イ", "ゥ": "ウ",
                       "ェ": "エ", "ォ": "オ", "~": "ー", "〜": "ー", "‐": "ー", "-": "ー", "−": "ー", "一": "ー"})


def norm(s):
    return re.sub(r"\s+", "", s).translate(_NORM)


def enable_ansi():
    """Windows のコンソールで色（ANSI エスケープ）を使えるようにする。"""
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)
        except Exception:
            pass


def ocr_images(paths, timeout=20):
    out = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", OCR_SCRIPT, *paths],
        capture_output=True, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.stdout.decode("utf-8", "replace").splitlines()


class ItemWatcher:
    def __init__(self, cfg, resolve):
        self.region = cfg.get("ocr_region", [720, 599, 490, 115])
        self.highlight = [norm(h) for h in cfg.get("highlight", ["ヒャドガードの証"])]
        self.color = cfg.get("color", "\033[1;30;43m")  # 黒文字・黄色背景
        self.path = resolve(cfg.get("count_file", "logs/items.json"))
        self.save_dir = resolve(cfg.get("image_dir", "logs/items"))
        os.makedirs(self.save_dir, exist_ok=True)
        self.counts = {}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.counts = json.load(f)
        self.session = {}
        self.last_crop = None
        self.tmp = os.path.join(tempfile.gettempdir(), "iruruka_msg.png")
        enable_ansi()

    def crop(self, frame):
        x, y, w, h = self.region
        return frame[y:y + h, x:x + w]

    def is_new(self, frame):
        """前回読んだメッセージと違う内容か。"""
        c = cv2.cvtColor(self.crop(frame), cv2.COLOR_BGR2GRAY)
        return self.last_crop is None or float(np.abs(c.astype(np.int16) - self.last_crop).mean()) > 6

    def read(self, frame):
        """メッセージ欄を読む。証を手に入れていたらアイテム名を返す。"""
        c = self.crop(frame)
        self.last_crop = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY).astype(np.int16)
        cv2.imwrite(self.tmp, cv2.resize(c, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC))
        try:
            text = "".join(ocr_images([self.tmp]))
        except Exception as e:
            log.warning("文字の読み取りに失敗: %s", e)
            return None
        log.debug("メッセージ: %s", text)
        m = ITEM_RE.search(text)
        if not m:
            return None
        item = m.group(1)
        self.record(item, frame, text)
        return item

    def record(self, item, frame, text):
        n = norm(item)
        hit = any(h == n or h in n for h in self.highlight)
        # 正規化して同じ名前なら同じアイテムとして数える（OCR の揺れ対策）
        key = next((k for k in self.counts if norm(k) == n), item)
        self.counts[key] = self.counts.get(key, 0) + 1
        self.session[key] = self.session.get(key, 0) + 1
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.counts, f, ensure_ascii=False, indent=2)
        tag = time.strftime("%Y%m%d_%H%M%S")
        cv2.imwrite(os.path.join(self.save_dir, f"{tag}_{key}.png"), self.crop(frame))
        total, now = self.counts[key], self.session[key]
        log.info("入手: %s（累計 %d 個 / 今回 %d 個）  [%s]", key, total, now, text)
        if hit:
            line = f"★ {key} を手に入れた！  累計 {total} 個（今回 {now} 個）"
            print(f"{self.color}{line}\033[0m", file=sys.stderr, flush=True)

    def summary(self):
        if not self.counts:
            return "入手した証はまだありません"
        return "  ".join(f"{k}:{v}" for k, v in sorted(self.counts.items(), key=lambda kv: -kv[1]))
