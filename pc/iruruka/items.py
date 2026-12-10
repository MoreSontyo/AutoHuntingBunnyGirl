"""戦闘後のメッセージ「〇〇の証を手に入れた!」を読み取り、入手アイテムを数える。

文字の読み取りは Windows 標準の OCR（ocr.ps1）。追加インストール不要。
数は count_file（既定 logs/items.json）に保存するので、ボットを止めても累計が続く。
highlight に書いたアイテム（既定: ヒャドガードの証）はターミナルに色付きで表示する。

target（既定: ヒャドガードの証）の「いまの所持数」と「目標数」は pc/.env（git に入れない）に書く:
    HYADO_GUARD_OWNED=11
    HYADO_GUARD_GOAL=999
入手するたびにボットが OWNED を 1 増やして書き戻す。手で持ち数を直したいときは .env を書き換える。
"""
import difflib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata

import cv2
import numpy as np

log = logging.getLogger("items")

OCR_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr.ps1")
ITEM_RE = re.compile(r"(?:は)?([^は「」、。!！]+?の証)を?手に入?れ")
# 証以外も含めた「〇〇を手に入れた」。証以外（せかいじゅのしずく など）は学者がくれるもの
ANY_ITEM_RE = re.compile(r"(?:は)?([^は「」、。!！]+?)を?手に入?れ")
# バニーガールがくれる証（8 種）。OCR で読んだ名前は、いちばん近いものに直して数える
KNOWN_ITEMS = ["ヒャドガードの証", "ボミエガードの証", "マヌーサガードの証", "踊り封じガードの証",
               "ギラガードの証", "呪いガードの証", "メタルつぶしの証", "ゼロ封じの証"]
# 文字認識でよくある読み違い（入→人 など）。照合の前にだけ直す
_OCR_FIX = str.maketrans({"人": "入", "註": "証", "詛": "証"})

# OCR の読み違いを吸収するための正規化（小さいカナ・長音の揺れ）
_NORM = str.maketrans({"ャ": "ヤ", "ュ": "ユ", "ョ": "ヨ", "ッ": "ツ", "ァ": "ア", "ィ": "イ", "ゥ": "ウ",
                       "ェ": "エ", "ォ": "オ", "~": "ー", "〜": "ー", "‐": "ー", "-": "ー", "−": "ー", "一": "ー"})


def norm(s):
    return re.sub(r"\s+", "", s).translate(_NORM)


def loose(s):
    """照合用にさらにゆるくする: ひらがなの小さい文字・濁点／半濁点の違いも無視する（ぶ／ぷ／ふ、っ／つ）。"""
    s = norm(s).translate(str.maketrans("ゃゅょっぁぃぅぇぉ", "やゆよつあいうえお"))
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))


def canonical(name, known, cutoff=0.75):
    """OCR で読んだ名前を、known の中のいちばん近い正しい名前に直す。近いものがなければ None。"""
    k = loose(name)
    for x in known:
        if loose(x) == k:
            return x
    best = max(known, key=lambda x: difflib.SequenceMatcher(None, loose(x), k).ratio(), default=None)
    if best and difflib.SequenceMatcher(None, loose(best), k).ratio() >= cutoff:
        return best
    return None


def read_env(path):
    vals = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    vals[k.strip()] = v.strip()
    return vals


def write_env_value(path, key, value):
    """.env の 1 項目だけ書き換える（コメントや他の行はそのまま）。"""
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("#") and line.split("=", 1)[0].strip() == key:
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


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
        self.known = cfg.get("known", KNOWN_ITEMS)
        # 以前の読み違いで記録した名前（メタルっぷしの証 など）は、正しい名前にまとめ直す
        fixed = {}
        for k, v in self.counts.items():
            key = canonical(k, self.known) or k
            fixed[key] = fixed.get(key, 0) + v
        if fixed != self.counts:
            log.info("入手記録の名前を直しました: %s → %s", self.counts, fixed)
            self.counts = fixed
            self._save_counts()
        self.session = {}
        self.others = {}  # 証以外にもらったもの（学者に話しかけたしるし）: 名前 → 回数（今回）
        self.on_event = None  # 入手したときに呼ぶ（ターミナルの表示用）。(文, 色) を受け取る
        self.last_crop = None
        # 目標アイテムの所持数・目標数（.env）
        self.target = cfg.get("target", "ヒャドガードの証")
        self.env_path = resolve(cfg.get("env_file", ".env"))
        self.owned_key = cfg.get("owned_key", "HYADO_GUARD_OWNED")
        self.goal_key = cfg.get("goal_key", "HYADO_GUARD_GOAL")
        if not os.path.exists(self.env_path):
            with open(self.env_path, "w", encoding="utf-8") as f:
                f.write(f"# {self.target} のいまの所持数と目標数（入手するたびにボットが OWNED を書き換える）\n"
                        f"{self.owned_key}=0\n{self.goal_key}=999\n")
            log.warning("%s を作りました。%s にいまの所持数を書いてください", self.env_path, self.owned_key)
        env = read_env(self.env_path)
        self.owned = int(env.get(self.owned_key, 0) or 0)
        self.goal = int(env.get(self.goal_key, 999) or 999)
        self.target_gained = 0  # 今回のセッションで増えた数
        self.tmp = os.path.join(tempfile.gettempdir(), "iruruka_msg.png")
        enable_ansi()

    def crop(self, frame):
        x, y, w, h = self.region
        return frame[y:y + h, x:x + w]

    def gray(self, frame):
        return cv2.cvtColor(self.crop(frame), cv2.COLOR_BGR2GRAY).astype(np.int16)

    def is_new(self, frame):
        """前回読んだメッセージと違う内容か。"""
        return self.last_crop is None or float(np.abs(self.gray(frame) - self.last_crop).mean()) > 6

    def settled(self, grab, timeout=1.5, poll=0.12, still=1.0):
        """メッセージは 1 文字ずつ出るので、メッセージ欄の変化が止まるまで待ってからの画面を返す。
        途中の文字を読むと「証」を取り逃がし、しかも同じメッセージを読み済み扱いにしてしまうため。"""
        f = grab()
        prev = self.gray(f)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(poll)
            f = grab()
            cur = self.gray(f)
            if float(np.abs(cur - prev).mean()) < still:
                return f
            prev = cur
        return f

    def read(self, frame):
        """メッセージ欄を読む。証を手に入れていたらアイテム名を返す。"""
        c = self.crop(frame)
        self.last_crop = self.gray(frame)
        cv2.imwrite(self.tmp, cv2.resize(c, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC))
        try:
            text = "".join(ocr_images([self.tmp]))
        except Exception as e:
            log.warning("文字の読み取りに失敗: %s", e)
            return None
        log.debug("メッセージ: %s", text)
        fixed = text.translate(_OCR_FIX)
        m = ITEM_RE.search(fixed)
        if m:
            item = m.group(1)
        elif norm(self.target)[:-2] in norm(fixed) and ("手に" in fixed or "入れ" in fixed):
            item = self.target  # 「の証」が崩れて読めても、目当てのアイテム名と「手に入れ」があれば数える
        else:
            m2 = ANY_ITEM_RE.search(fixed)
            if m2 and "証" not in m2.group(1):
                self.record_other(m2.group(1).strip(), c, text)
            elif "手に入" in fixed or "の証" in fixed:
                log.warning("証らしいメッセージを読めなかった: %s", text)
                self.save_image(c, "unread")
            return None
        self.record(item, frame, text)
        return item

    def record_other(self, item, img, text):
        """証以外をもらった = バニーではなく学者に話しかけた。証の数には入れず、回数だけ残す。"""
        self.others[item] = self.others.get(item, 0) + 1
        self.save_image(img, "other")
        log.warning("証ではない %s をもらった（学者に話しかけたらしい）  [%s]", item, text)
        if self.on_event:
            self.on_event(f"証ではない {item} をもらった（学者に話しかけたらしい）", None)

    def _save_counts(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.counts, f, ensure_ascii=False, indent=2)

    def record(self, item, frame, text):
        # OCR の揺れ（メタルっぷしの証 など）は、8 種の正しい名前に直して数える
        key = canonical(item, self.known)
        if key is None:
            log.warning("知らない証の名前を読んだ: %s（そのまま数えます）", item)
            key = next((k for k in self.counts if norm(k) == norm(item)), item)
        n = norm(key)
        hit = any(h == n or h in n for h in self.highlight)
        self.counts[key] = self.counts.get(key, 0) + 1
        self.session[key] = self.session.get(key, 0) + 1
        self._save_counts()
        self.save_image(self.crop(frame), key)
        total, now = self.counts[key], self.session[key]
        log.info("入手: %s（ボットで累計 %d 個 / 今回 %d 個）  [%s]", key, total, now, text)
        is_target = n == norm(self.target)
        if is_target:
            self.owned += 1
            self.target_gained += 1
            write_env_value(self.env_path, self.owned_key, self.owned)
        if hit:
            if is_target:
                line = (f"★ {key} を手に入れた！  所持 {self.owned}/{self.goal}"
                        f"（残り {max(0, self.goal - self.owned)}）  今回 {now} 個")
            else:
                line = f"★ {key} を手に入れた！  累計 {total} 個（今回 {now} 個）"
            log.info(line)
        if self.on_event:
            self.on_event(f"★ {key}" + (f"  所持 {self.owned}/{self.goal}" if is_target else ""),
                          self.color if hit else None)
        elif hit:
            print(f"{self.color}{line}\033[0m", file=sys.stderr, flush=True)

    def save_image(self, img, name):
        # cv2.imwrite は日本語のファイル名を保存できない（黙って失敗する）ので、エンコードしてから書く
        path = os.path.join(self.save_dir, f"{time.strftime('%Y%m%d_%H%M%S')}_{name}.png")
        ok, buf = cv2.imencode(".png", img)
        if ok:
            buf.tofile(path)

    @property
    def goal_reached(self):
        return self.owned >= self.goal

    def summary(self):
        if not self.counts:
            return "入手した証はまだありません"
        return "  ".join(f"{k}:{v}" for k, v in sorted(self.counts.items(), key=lambda kv: -kv[1]))
